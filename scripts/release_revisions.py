#!/usr/bin/env python3
"""Verify that each architecture was built from the same upstream sources."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from typing import Any
import zipfile

if __package__:
    from .source_evidence import entries, check_receipt
else:
    from source_evidence import entries, check_receipt


GIT_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def merge_revisions(paths: dict[str, Path], *, builder: str, ffmpeg: str, digest: str,
                    pin: dict, stamp: str, manifest_sha256: str = "") -> dict[str, Any]:
    if not paths or set(paths) - {"x86-64", "x86-64-v3"}:
        raise ValueError(f"Invalid revision matrix: {sorted(paths)}")
    expected = {"repo_sha": builder, "ffmpeg_commit": ffmpeg, "toolchain_digest": digest}
    if manifest_sha256:
        if not re.fullmatch(r"[0-9a-f]{64}", manifest_sha256):
            raise ValueError(f"Invalid manifest_sha256: {manifest_sha256!r}")
        expected["manifest_sha256"] = manifest_sha256
    common = None
    sources = {e["name"]: e for package in pin["packages"].values() for e in entries(package)}
    receipts = {}
    if not stamp or not re.fullmatch(r"[a-f0-9]{32}", pin.get("resolution_id", "")):
        raise ValueError("Missing build stamp or resolution ID")
    heads = {}
    timestamps = {}
    for arch, path in sorted(paths.items()):
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("verification_complete") is not True:
            raise ValueError(f"Invalid or incomplete revision snapshot: {path}")
        if not isinstance(data.get("saved_utc"), str) or not data["saved_utc"]:
            raise ValueError(f"{arch}: missing snapshot timestamp")
        for field, value in expected.items():
            if data.get(field) != value:
                raise ValueError(f"{arch}: {field} mismatch in {path}")
        revisions = data.get("revisions")
        upstream = data.get("upstream_commits")
        received = data.pop("source_receipts", {})
        if (data.pop("source_arch", None) != arch or data.get("source_stamp") != stamp
                or data.get("resolution_id") != pin["resolution_id"] or set(received) != set(sources)
                or upstream != {n: e["commit"] for n, e in sources.items()}
                or data.get("repo_urls") != {n: e.get("repo", e.get("url")) for n, e in sources.items()}):
            raise ValueError(f"{arch}: missing, stale or inconsistent source evidence")
        for name, item in sources.items():
            check_receipt(item, received[name])
        receipts[arch] = received
        data["source_gitlinks"] = {n: r["submodules"] for n, r in received.items() if r["submodules"]}
        if not isinstance(revisions, dict) or not isinstance(upstream, dict) or (
            revisions.keys() != upstream.keys() or upstream.get("ffmpeg") != ffmpeg
        ):
            raise ValueError(f"{arch}: missing or inconsistent upstream commits")
        for name, sha in upstream.items():
            if not isinstance(sha, str) or not GIT_SHA_RE.fullmatch(sha) or revisions.get(name) != sha[:12]:
                raise ValueError(f"{arch}: invalid upstream revision for {name}")
        # Local git am commit IDs include committer timestamps. Compare the
        # actual changes and preserve each build's local IDs separately.
        local = data.pop("patched_heads", {})
        changes = data.get("committed_patch_sha256", {})
        if not isinstance(local, dict) or not isinstance(changes, dict) or set(local) != set(changes):
            raise ValueError(f"{arch}: missing committed patch metadata")
        for name, head in local.items():
            if (name not in upstream or not isinstance(head, str) or not GIT_SHA_RE.fullmatch(head)
                    or not isinstance(changes[name], str) or not re.fullmatch(r"[0-9a-f]{64}", changes[name])):
                raise ValueError(f"{arch}: invalid committed patch metadata for {name}")
        heads[arch] = local
        timestamps[arch] = data.pop("saved_utc")
        if common is None:
            common = data
        elif common != data:
            fields = sorted(k for k in common.keys() | data.keys() if common.get(k) != data.get(k))
            packages = sorted({name for field in ("upstream_commits", "committed_patch_sha256")
                               for name in common.get(field, {}).keys() | data.get(field, {}).keys()
                               if common.get(field, {}).get(name) != data.get(field, {}).get(name)})
            raise ValueError(f"{arch}: cross-arch revision mismatch in {fields}, packages={packages}")
    assert common is not None
    return {**common, "saved_utc": max(timestamps.values()), "saved_utc_by_arch": timestamps,
            "patched_heads_by_arch": heads, "source_receipts_by_arch": receipts}


def check_archives(paths: dict[str, Path]) -> None:
    """Require the two packaged snapshots to match their architecture's sidecar."""
    for arch, path in paths.items():
        expected = path.read_bytes()
        for package in ("ffmpeg", "mpv"):
            archives = list(path.parent.glob(f"{package}-gpl-win64-clang-{arch}-cfg-*.zip"))
            if len(archives) != 1:
                raise ValueError(f"{arch}: expected one {package} archive, found {len(archives)}")
            with zipfile.ZipFile(archives[0]) as zf:
                members = [info for info in zf.infolist() if Path(info.filename).name == "revisions.json"]
                if len(members) != 1 or members[0].file_size != len(expected) or zf.read(members[0]) != expected:
                    raise ValueError(f"Bundled revisions.json mismatch in {archives[0]}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--matrix", type=json.loads, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--builder", required=True)
    parser.add_argument("--pin", type=Path, required=True)
    parser.add_argument("--stamp", required=True)
    parser.add_argument("--manifest-sha256", default="")
    parser.add_argument("--ffmpeg", required=True)
    parser.add_argument("--digest", required=True)
    args = parser.parse_args()
    if not isinstance(args.matrix, list) or not all(isinstance(a, str) for a in args.matrix) or (
        len(args.matrix) != len(set(args.matrix))
    ):
        parser.error("--matrix must be a JSON list of unique architectures")
    paths = {arch: args.dist / f"build-{arch}" / "revisions.json" for arch in args.matrix}
    result = merge_revisions(
        paths,
        builder=args.builder,
        pin=json.loads(args.pin.read_bytes()), stamp=args.stamp,
        ffmpeg=args.ffmpeg,
        digest=args.digest,
        manifest_sha256=args.manifest_sha256,
    )
    check_archives(paths)
    args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
