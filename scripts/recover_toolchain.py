#!/usr/bin/env python3
"""Verify and resume a published, pinned M0 build without compiling or repackaging."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

import publish_toolchain as pub
from publish_toolchain import require
from update_toolchain_lock import DIGEST_RE, SHA_RE, build_updated_lock
from verify_toolchain_release import verify_manifest


def image_check(image, pin, date):
    require(DIGEST_RE.fullmatch(pin) and re.fullmatch(r"[0-9]{8}", date), "Invalid image pin or date")
    for suffix in ("@" + pin, ":" + date, ":latest"):
        report = pub.command("docker", "buildx", "imagetools", "inspect", image + suffix)
        match = re.search(r"^Digest:\s+(sha256:[a-f0-9]{64})\s*$", report, re.MULTILINE)
        require(match and match[1] == pin and "linux/amd64" in report, f"Unexpected image for {suffix}")
        print(f"[recovery] {image}{suffix} verified")


def check_bundle(args, repo):
    dist = args.dist
    require({p.name for p in dist.iterdir()} == pub.ASSETS, "Unexpected distribution contents")
    meta_file = dist / "toolchain-metadata.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    require(meta["repository"] == repo and meta["builder_commit"] == args.builder
            and meta["image_digest"] == args.image_digest and meta["host_pgo"] is True,
            "Candidate does not match the specified build")
    result = verify_manifest(argparse.Namespace(
        sums_file=dist / "SHA256SUMS-toolchain.txt", metadata_file=meta_file,
        expected_sums_sha256=args.expected_sums_sha256, repo=repo, expected_clang_ver=None,
        require_archive=[n for n in pub.ASSETS if n.endswith(".tar.zst")], check_glibc=False))
    for name, item in result["archives"].items():
        path = dist / name
        require(path.stat().st_size == item["size_bytes"] and pub.sha(path) == "sha256:" + item["sha256"],
                f"Archive differs from pinned manifest: {name}")
    image = f"ghcr.io/{repo.lower()}/toolchain"
    require(meta["ghcr_image"] == f"{image}:{meta['date_tag']}" and meta["ghcr_latest"] == f"{image}:latest",
            "Wrong GHCR repository")
    image_check(image, args.image_digest, meta["date_tag"])
    # Read the original input lock as data. Never execute scripts from a release.
    base = json.loads(subprocess.check_output(["git", "show", f"{args.builder}:toolchain.lock.json"]))
    fields = ("clang_version", "clang_full_version", "llvm_commit", "mingw_commit", "rust_toolchain",
              "toolchain_builder", "host_pgo", "sccache_version", "image_digest")
    return build_updated_lock(base, pinned=True, repo_root=Path.cwd(), builder_commit=args.builder,
                              sums_sha256=args.expected_sums_sha256, image_repo=image,
                              **{k: meta[k] for k in fields})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, required=True, help="directory with the original nine files")
    parser.add_argument("--tag", required=True)
    parser.add_argument("--release-id", type=int, required=True)
    parser.add_argument("--builder", required=True)
    parser.add_argument("--image-digest", required=True)
    parser.add_argument("--expected-sums-sha256", required=True)
    parser.add_argument("--previous-id", type=int, required=True)
    parser.add_argument("--previous-commit", required=True)
    parser.add_argument("--action", choices=("verify", "promote", "retire"), default="verify")
    args = parser.parse_args()
    require(SHA_RE.fullmatch(args.builder) and SHA_RE.fullmatch(args.previous_commit)
            and re.fullmatch(r"toolchain-build-\d+-\d+", args.tag)
            and args.previous_id > 0 and args.release_id > 0 and args.previous_id != args.release_id,
            "Expected two distinct toolchain releases and full commit IDs")
    repo = os.environ["GITHUB_REPOSITORY"]
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo), "Invalid repository")
    remote = pub.command("git", "remote", "get-url", "origin").removesuffix(".git")
    require(remote in (f"https://github.com/{repo}", f"git@github.com:{repo}"), "Unexpected origin")
    pub.DIST = args.dist
    state = dict(tag=args.tag, id=args.release_id, previous=args.previous_commit, old=args.previous_id)
    require(pub.revision(args.tag) == args.builder, "Original build tag changed")
    candidate = pub.api(args.release_id)
    current = candidate["tag_name"]
    require(current in (args.tag, pub.CHANNEL) and pub.revision(current) == args.builder,
            "Candidate release or ref changed")
    require(pub.revision(pub.CHANNEL) in (args.previous_commit, args.builder), "Channel changed")
    lock = check_bundle(args, repo)
    pub.verify(candidate, current, args.release_id, public=True)
    preview = args.dist.parent / "verified-toolchain.lock.json"
    serialized = (json.dumps(lock, indent=2, ensure_ascii=False) + "\n").encode()
    if args.action == "verify":
        preview.write_bytes(serialized)
        print(f"[recovery] verified lock preview: {preview}")
        return
    require(preview.read_bytes() == serialized, "Verify this exact candidate first")
    if args.action == "promote":
        pub.promote(args.tag, args.builder, state)
    else:
        require(current == pub.CHANNEL and Path("toolchain.lock.json").read_bytes() == serialized,
                "Rolling release and repository lock must both match before retirement")
        branch = pub.command("git", "symbolic-ref", "--short", "HEAD")
        pub.retire(state, args.builder, pub.published_lock(preview, branch))


if __name__ == "__main__":
    main()
