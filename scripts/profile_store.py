"""One read contract for public synthetic pairs and local WSL builds."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from urllib.request import urlopen
from http.client import HTTPException

import pgo_release as pgo
from full_build import require
from target_policy import THINLTO_IMPORT_FLAGS

ROOT = Path(__file__).resolve().parents[1]
REPO = "tsai82118/ffmpeg-mpv-clang-build"
FILES = ["pgo-metadata.json", "SHA256SUMS-pgo.txt", "revisions-pgo.json",
         *(f"pgo-clang-{a}.profdata" for a in pgo.VALID_ARCHES)]
TAGS = {"stable": "pgo-stable", "nightly": "pgo-latest"}


def version(channel):
    refs = json.loads((ROOT / "packages/manifest.json").read_bytes())["channels"][channel]
    return refs["ffmpeg"]["ref"] + "-" + refs["mpv"]["ref"]


def policy():
    paths = [ROOT / "packages/manifest.json", *(ROOT / "scripts" / name for name in
             ("pgo_train.py", "target_policy.py", "build-engine.sh", "build-options.sh")),
             *sorted((ROOT / "scripts.d").glob("*.sh"))]
    return dict(imports=list(THINLTO_IMPORT_FLAGS), training="full-gpl-synthetic",
                inputs={p.name: pgo.sha256_file(p) for p in paths})


def sources(pins):
    return {entry["name"]: entry["commit"] for name, pkg in pins.items()
            for entry in [dict(name=name, commit=pkg["commit"]), *pkg.get("extra_repos", [])]}


def fetch(url, limit=4 << 20):
    for delay in (1, 2, None):
        try:
            with urlopen(url, timeout=30) as response:
                data = response.read(limit + 1)
                require(len(data) <= limit, "oversized PGO response")
                if response.headers.get("Content-Length"):
                    require(len(data) == int(response.headers["Content-Length"]), "short response")
                return data
        except (OSError, HTTPException) as exc:
            if delay is None or getattr(exc, "code", None) == 404:
                raise
            time.sleep(delay)


def ahead(name, old, new):
    project = {"ffmpeg": "FFmpeg/FFmpeg", "mpv": "mpv-player/mpv"}[name]
    require(all(re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", x) for x in (old, new)), "invalid revision")
    info = json.loads(fetch(f"https://api.github.com/repos/{project}/compare/{old}...{new}?per_page=1"))
    require(info["status"] == "ahead" and info["merge_base_commit"]["sha"] == old
            and 0 < info["ahead_by"] <= 32, "unproven or excessive nightly drift")
    print(f"[PGO] {name} {old} -> {new} (+{info['ahead_by']})")


def validate(stage, lock, repo, channel, pins, fresh=False, local=False):
    path = stage / "pgo-metadata.json"
    pgo.verify_pgo_manifest(stage_dir=stage, sums_file=stage / "SHA256SUMS-pgo.txt",
                            metadata_file=path, repo=repo, expected_clang_ver=lock["clang_version"],
                            expected_toolchain_digest=lock["image_digest"])
    m = json.loads(path.read_bytes())
    require(m["channel"] == channel and m["version"] == version(channel)
            and m["policy"] == policy() and m["hot_targets"] == list(pgo.REQUIRED_HOT_TARGETS),
            "different PGO channel, source policy or workload")
    age = (datetime.now(timezone.utc) - pgo._parse_utc(m["built_utc"])).total_seconds()
    require(age >= 0 and (channel == "stable" or age < 7 * 86400), "expired or future profile")
    rev = json.loads((stage / "revisions-pgo.json").read_bytes())
    require(rev["upstream_commits"] == m["sources"] and rev["license"] == "gpl"
            and rev["channel"] == channel and rev["profile"] == "full"
            and rev["repo_sha"] == m["builder_commit"], "invalid GPL training receipt")
    current = sources(pins)
    if local:
        for name in json.loads((ROOT / "packages/nonfree.json").read_bytes()):
            current.pop(name, None)
        require(set(pgo.REQUIRED_UPSTREAM_KEYS) - {"mpv"} <= current.keys(), "missing common inputs")
    else:
        require(current.keys() == m["sources"].keys(), "different source set")
    for key in pgo.REQUIRED_UPSTREAM_KEYS:
        require(m["upstream_commits"][key] == m["sources"][key], "conflicting profile source")
    for key, new in current.items():
        old = m["sources"][key]
        if old != new:
            require(not fresh and channel == "nightly" and key in ("ffmpeg", "mpv"), f"changed {key}")
            ahead(key, old, new)
    return m


def download(stage, channel, descriptor=None):
    tag = TAGS[channel]
    if descriptor is None:
        release = json.loads(fetch(f"https://api.github.com/repos/{REPO}/releases/tags/{tag}"))
        require(not release["draft"] and release["tag_name"] == tag, "unexpected profile release")
        index = json.loads(release["body"])
        descriptor = next(d for d in (index["current"], index.get("previous"))
                          if d and d["version"] == version(channel))
    prefix = descriptor["prefix"]
    require(re.fullmatch(r"[a-zA-Z0-9.-]+", prefix) and set(descriptor["files"]) == set(FILES),
            "invalid generation")
    for name in FILES:
        data = fetch(f"https://github.com/{REPO}/releases/download/{tag}/{prefix}--{name}",
                     (512 if name.endswith(".profdata") else 8) << 20)
        require(hashlib.sha256(data).hexdigest() == descriptor["files"][name], f"bad SHA-256 {name}")
        (stage / name).write_bytes(data)
    require(json.loads((stage / FILES[0]).read_bytes())["generation"] == descriptor["stamp"],
            "mixed profile generations")


def restore(dest, lock, repo, channel, pins, local=False):
    try:
        require(repo == REPO, "untrusted upstream")
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            stage = Path(tmp)
            download(stage, channel)
            m = validate(stage, lock, repo, channel, pins, local=local)
            stage.rename(dest)
            print("[PGO] verified", m["generation"], m["archives"])
            return True
    except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError, StopIteration,
            IndexError, OverflowError) as exc:
        print(f"[PGO] unavailable ({type(exc).__name__}): {str(exc)[:160]!r}")
        return False


def authorize(env, builder):
    require(env.get("GITHUB_EVENT_NAME") in ("schedule", "workflow_dispatch")
            and env.get("GITHUB_REPOSITORY") == REPO and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("DEFAULT_BRANCH") == "main" and env.get("PUBLISH") == "true"
            and env.get("GITHUB_SHA") == builder and env.get("VERIFIED") == "success"
            and env.get("GITHUB_WORKFLOW_REF") == f"{REPO}/.github/workflows/build.yml@refs/heads/main",
            "denied PGO publisher")


def promote(stage, builder):
    raise ValueError("publication disabled during qualification")
