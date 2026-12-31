#!/usr/bin/env python3
"""Share one verified profile pair per build. Publishing requires an explicit main dispatch."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import tempfile

import pgo_release as pgo
from full_build import ARCHES, require
from manifest_tool import sha256_file
from publish_release import gh, pages, validate_upload

TAG = "pgo-latest"
API = "repos/{owner}/{repo}/releases"


def verify(root, lock, repo):
    return pgo.verify_pgo_manifest(
        stage_dir=root, sums_file=root / "SHA256SUMS-pgo.txt", metadata_file=root / "pgo-metadata.json",
        repo=repo, expected_clang_ver=lock["clang_version"], expected_toolchain_digest=lock["image_digest"],
    )


def restore(dest, lock, repo):
    if not any(row["tag_name"] == TAG and not row["draft"] for row in pages(API)):
        print("[pgo] No public profile pair. Building without PGO.")
        return
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        gh("release", "download", TAG, "--dir", tmp, "--pattern", "pgo-metadata.json")
        decision = pgo.decide_pgo(mode="auto", prev_metadata=stage / "pgo-metadata.json",
                                  clang_version=lock["clang_version"], toolchain_digest=lock["image_digest"])
        print("[pgo]", decision["reason"])
        if decision["should_pgo"]:
            print("[pgo] Skipping incompatible or expired profiles. Training requires an explicit request.")
            return
        gh("release", "download", TAG, "--dir", tmp, "--pattern", "pgo-clang-*.profdata",
           "--pattern", "SHA256SUMS-pgo.txt")
        verify(stage, lock, repo)
        shutil.copytree(stage, dest)


def assemble(dist, out, lock, repo, builder, channel):
    now = datetime.now(timezone.utc)
    digest = sha256_file(Path("packages/manifest.json"))
    pin = json.loads((dist / "pinned-manifest" / f"{channel}.json").read_bytes())
    require(pin["channel"] == channel and pin["license"] == "gpl" and pin["profile"] == "full"
            and pin["manifest_sha256"] == digest, "unexpected training pin")
    for arch in ARCHES:
        folder = dist / f"build-{channel}-{arch}"
        rev = json.loads((folder / "revisions.json").read_bytes())
        require(rev["channel"] == channel and rev["license"] == "gpl" and rev["profile"] == "full",
                "unexpected training profile")
        require(all(rev["upstream_commits"][name] == item["commit"] for name, item in pin["packages"].items()),
                "incorrect training sources")
        require((folder / f"pgo-arch-{arch}.json").is_file(), "missing architecture")
    rc, summary = pgo.assemble_pgo_release(
        pin=pin, stamp=os.environ["STAMP"], in_dir=dist, out_dir=out, repository=repo, clang_version=lock["clang_version"],
        toolchain_digest=lock["image_digest"], manifest_sha256=digest, builder_commit=builder,
        date_tag=now.strftime("%Y%m%d"), built_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    require(rc == 0, f"incomplete profile pair: {summary}")
    print(verify(out, lock, repo))


def publish(stage, builder):
    require(os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
            and os.environ["GITHUB_REF"] == "refs/heads/main" and os.environ["PUBLISH"] == "true"
            and os.environ["TRAIN"] == "true", "PGO release requires manual training on main")
    release = next((r for r in pages(API) if r["tag_name"] == TAG), None)
    if release is None:
        gh("release", "create", TAG, "--draft", "--target", builder, "--title", "Windows PGO",
           "--notes", pgo.PGO_LICENSE)
        release = next(r for r in pages(API) if r["tag_name"] == TAG)
    files = sorted(stage.iterdir())
    metadata = stage / "pgo-metadata.json"
    gh("release", "upload", TAG, "--clobber", *(f for f in files if f != metadata))
    gh("release", "upload", TAG, "--clobber", metadata)
    assets = pages(f"{API}/{int(release['id'])}/assets")
    validate_upload(files, {a["name"]: a for a in assets})
    gh("release", "edit", TAG, "--draft=false", "--latest=false")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("restore", "verify", "publish"))
    args = parser.parse_args()
    lock = json.loads(Path("toolchain.lock.json").read_bytes())
    repo = os.environ["GITHUB_REPOSITORY"]
    if args.action == "restore":
        restore(Path("/tmp/pins/profiles"), lock, repo)
        return
    channels = json.loads(os.environ["CHANNELS"])
    require(channels in (["nightly"], ["stable"]), "train a single channel at a time")
    builder = os.environ["GITHUB_SHA"]
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        assemble(Path("/tmp/dist"), stage, lock, repo, builder, channels[0])
        if args.action == "publish":
            publish(stage, builder)


if __name__ == "__main__":
    main()
