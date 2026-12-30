#!/usr/bin/env python3
"""Create a complete lockfile for a just-pushed toolchain image."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import check_toolchain_updates


IMAGE_RE = re.compile(r"^ghcr\.io/[a-z0-9._/-]{1,200}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
CLANG_MAJOR_RE = re.compile(r"^[0-9]{1,3}$")
CLANG_FULL_RE = re.compile(r"^([0-9]{1,3})\.[0-9]+\.[0-9]+$")
SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
RUST_TOOLCHAIN_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
SCCACHE_VER_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")


def build_updated_lock(
    base: dict[str, Any],
    *,
    image_repo: str,
    image_digest: str,
    clang_version: str,
    clang_full_version: str,
    llvm_commit: str,
    rust_toolchain: str,
    mingw_commit: str,
    toolchain_builder: str = "standalone-mit",
    host_pgo: bool = False,
    sccache_version: str = "",
    repo_root: Path,
    builder_commit: str = "",
    pinned: bool = False,
    sums_sha256: str = "",
    timeout: int = 60,
) -> dict[str, Any]:
    if not IMAGE_RE.fullmatch(image_repo):
        raise ValueError("image_repo is invalid")
    if not DIGEST_RE.fullmatch(image_digest):
        raise ValueError("image_digest must be sha256:<64 lowercase hex characters>")
    if not CLANG_MAJOR_RE.fullmatch(clang_version):
        raise ValueError("clang_version must be 1-3 decimal digits")
    full_match = CLANG_FULL_RE.fullmatch(clang_full_version)
    if not full_match or full_match.group(1) != clang_version:
        raise ValueError("clang_full_version must be major.minor.patch and match clang_version")
    if not SHA_RE.fullmatch(llvm_commit):
        raise ValueError("llvm_commit must be a full lowercase 40- or 64-character hex SHA")
    if not SHA_RE.fullmatch(mingw_commit):
        raise ValueError("mingw_commit must be a full lowercase 40- or 64-character hex SHA")
    if not RUST_TOOLCHAIN_RE.fullmatch(rust_toolchain):
        raise ValueError("rust_toolchain contains unsupported characters")
    if sccache_version and not SCCACHE_VER_RE.fullmatch(sccache_version):
        raise ValueError("sccache_version must match v<major>.<minor>.<patch>")

    if builder_commit and not SHA_RE.fullmatch(builder_commit):
        raise ValueError("builder_commit must be a full Git commit")
    if sums_sha256 and not re.fullmatch(r"[a-f0-9]{64}", sums_sha256):
        raise ValueError("invalid sums_sha256")
    if pinned:
        # A pinned rebuild uses the input lock from the builder revision.
        # Do not silently substitute later upstream tags during recovery.
        for key, actual in (("image_repo", image_repo), ("clang_version", clang_version),
                            ("clang_full_version", clang_full_version), ("llvm_commit", llvm_commit),
                            ("mingw_commit", mingw_commit), ("rust_toolchain", rust_toolchain),
                            ("sccache_version", sccache_version)):
            if not actual or base.get(key) != actual:
                raise ValueError(f"release differs from pinned input {key}")
        if not all(base.get(k) for k in ("cargo_c_version", "mingw_version", "rust_release_version")):
            raise ValueError("incomplete pinned tool versions")
        tracking = {}
    else:
        tracking = check_toolchain_updates.latest_tracking_versions(timeout=timeout)
    if sccache_version:
        tracking["sccache_version"] = sccache_version
    updated = dict(base)
    updated.pop("recipe_commit", None)
    for key, value in (("builder_commit", builder_commit), ("sums_sha256", sums_sha256)):
        updated.pop(key, None)
        if value:
            updated[key] = value
    updated.update({
        "toolchain_builder": toolchain_builder or "standalone-mit",
        "image_repo": image_repo,
        "image_digest": image_digest,
        "clang_version": clang_version,
        "clang_full_version": clang_full_version,
        "llvm_commit": llvm_commit,
        "mingw_commit": mingw_commit,
        "rust_toolchain": rust_toolchain,
        "host_pgo": bool(host_pgo),
        **tracking,
        "definition_sha256": check_toolchain_updates.definition_sha256(repo_root, builder_commit),
    })
    return updated


def _parse_bool(raw: str) -> bool:
    norm = raw.strip().lower()
    if norm == "true":
        return True
    if norm == "false":
        return False
    raise ValueError(f"expected 'true' or 'false' for --host-pgo, got {raw!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", required=True, type=Path, help="base toolchain.lock.json (optional on bootstrap)")
    parser.add_argument("--out", required=True, type=Path, help="write the complete updated lockfile here")
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--image-repo", required=True)
    parser.add_argument("--image-digest", required=True)
    parser.add_argument("--clang-version", required=True)
    parser.add_argument("--clang-full-version", required=True)
    parser.add_argument("--llvm-commit", required=True)
    parser.add_argument("--mingw-commit", required=True)
    parser.add_argument("--rust-toolchain", required=True)
    parser.add_argument("--toolchain-builder", default="standalone-mit")
    parser.add_argument("--host-pgo", default="false", help="true or false")
    parser.add_argument("--sccache-version", default="", help="resolved sccache version (vX.Y.Z)")
    parser.add_argument("--builder-commit", default="")
    parser.add_argument("--sums-sha256", default="")
    parser.add_argument("--pinned", action="store_true", help="use only the verified build input versions")
    parser.add_argument("--summary", type=Path, help="append the exact JSON to this GitHub step summary")
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args(argv)

    try:
        if args.lock.is_file():
            base = json.loads(args.lock.read_text(encoding="utf-8"))
            if not isinstance(base, dict):
                raise ValueError("base lockfile root must be a JSON object")
        else:
            base = {}
        updated = build_updated_lock(
            base,
            image_repo=args.image_repo,
            image_digest=args.image_digest,
            clang_version=args.clang_version,
            clang_full_version=args.clang_full_version,
            llvm_commit=args.llvm_commit,
            mingw_commit=args.mingw_commit,
            rust_toolchain=args.rust_toolchain,
            toolchain_builder=args.toolchain_builder,
            host_pgo=_parse_bool(args.host_pgo),
            sccache_version=args.sccache_version,
            repo_root=args.repo_root.resolve(),
            builder_commit=args.builder_commit,
            sums_sha256=args.sums_sha256,
            pinned=args.pinned,
            timeout=args.timeout,
        )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(updated, indent=2, ensure_ascii=False) + "\n"
        with args.out.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(serialized)
        if args.summary:
            with args.summary.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write("## Updated toolchain.lock.json\n\nCopy this complete JSON into the repository lockfile after review.\n\n```json\n")
                fh.write(serialized)
                fh.write("```\n")
        print(f"Wrote complete toolchain lockfile: {args.out}")
        return 0
    except (OSError, json.JSONDecodeError, ValueError, check_toolchain_updates.VerificationError) as exc:
        print(f"ERROR: could not generate updated toolchain.lock.json: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
