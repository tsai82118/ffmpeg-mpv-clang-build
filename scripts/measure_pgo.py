#!/usr/bin/env python3
"""Measure isolated full builds on hosted runners. All metrics go to stdout."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import zipfile

from ci_pgo import assemble
from full_build import ARCHES, compare, inspect_build, require
from manifest_tool import sha256_file

ROOT = Path("/tmp/out")
PINS = Path("/tmp/pins")
HANDOFF = ROOT / "handoff"


def reference(source, dest):
    """Keep the one measured binary, its provenance and all license files."""
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(dest, "x", zipfile.ZIP_DEFLATED) as out:
        for name in src.namelist():
            if name in {"ffprobe.exe", "ffplay.exe", "SHA256SUMS.txt"}:
                continue
            with src.open(name) as inp, out.open(name, "w") as target:
                shutil.copyfileobj(inp, target)
        digest = json.loads(src.read("build-report.json"))["SHA256"]["ffmpeg.exe"]
        out.writestr("SHA256SUMS.txt", f"{digest.lower()}  ffmpeg.exe\n")
    require(dest.stat().st_size <= 75_000_000, "oversize reference handoff")


def record(arch, stamp, use_pgo, lock):
    pin = json.loads((PINS / "stable.json").read_bytes())
    rev = json.loads((ROOT / "revisions.json").read_bytes())
    sources = {}
    for key, entry in pin["packages"].items():
        sources[key] = entry["commit"]
        sources.update({item["name"]: item["commit"] for item in entry["extra_repos"]})
    require(rev["repo_sha"] == os.environ["GITHUB_SHA"] and rev["channel"] == "stable"
            and rev["toolchain_digest"] == lock["image_digest"] and rev["upstream_commits"] == sources
            and rev["manifest_sha256"] == pin["manifest_sha256"] == sha256_file(Path("packages/manifest.json")),
            "build differs from stable inputs")
    results = inspect_build(ROOT, arch, stamp)
    sizes = {}
    for name in ("ffmpeg", "mpv"):
        sizes[name + ".zip"] = results[name]["size"]
        with zipfile.ZipFile(ROOT / results[name]["filename"]) as src:
            report = json.loads(src.read("build-report.json"))
            require(report["OptimizationProfile"] == ("pgo" if use_pgo else "default"),
                    "unexpected optimization mode")
            for binary in report["SHA256"]:
                sizes[binary] = src.getinfo(binary).file_size
    print("[lto-size]", json.dumps(sizes))
    HANDOFF.mkdir()
    shutil.copyfile(ROOT / "revisions.json", HANDOFF / "revisions.json")
    (HANDOFF / "summary.json").write_text(json.dumps(results))
    if not use_pgo:
        reference(ROOT / results["ffmpeg"]["filename"], HANDOFF / "reference.zip")


def build(lock):
    env = os.environ
    arch = env["ARCH"]
    training = env["TRAIN"] == "true"
    use_pgo = env["USE_PGO"] == "true"
    require(use_pgo == (PINS / "profiles/pgo-metadata.json").is_file(), "wrong PGO input")
    require(not any(Path("/tmp/full-cache").glob("*")), "need a fresh runner for the cold build")
    subprocess.run(["docker", "pull", lock["image_repo"] + "@" + lock["image_digest"]], check=True)
    start = time.monotonic()
    subprocess.run(["bash", "scripts/ci-full.sh"], check=True)
    print("[lto-wall]", arch, "train" if training else "pgo" if use_pgo else "default",
          round(time.monotonic() - start, 2), flush=True)
    if training:
        HANDOFF.mkdir()
        for filename in (f"pgo-clang-{arch}.profdata", f"pgo-arch-{arch}.json", "revisions.json"):
            shutil.copyfile(ROOT / filename, HANDOFF / filename)
    else:
        record(arch, env["STAMP"], use_pgo, lock)


if __name__ == "__main__":
    toolchain = json.loads(Path("toolchain.lock.json").read_bytes())
    if sys.argv[1:] == ["pair"]:
        assemble(Path("/tmp/dist"), Path("/tmp/pair"), toolchain, os.environ["GITHUB_REPOSITORY"],
                 os.environ["GITHUB_SHA"], "stable")
    elif sys.argv[1:] == ["verify"]:
        dist = Path("/tmp/dist")
        pin = json.loads((dist / "pinned-manifest/stable.json").read_bytes())
        for role in ("ref", "measured"):
            root = dist / role
            root.mkdir()
            for arch in ARCHES:
                (dist / f"{role}-{arch}").rename(root / arch)
            compare(root, pin, os.environ["GITHUB_SHA"], os.environ["STAMP"], False)
    elif sys.argv[1:] == ["build"]:
        build(toolchain)
    else:
        raise SystemExit("usage: measure_pgo.py build|pair|verify")
