"""One read contract for public synthetic pairs and local WSL builds."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from urllib.request import urlopen
from http.client import HTTPException

import pgo_release as pgo
import pgo_coverage
from full_build import require
from publish_release import gh, pages, validate_upload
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
             ("pgo_train.py", "pgo_coverage.py", "pgo_diagnostics.py", "target_policy.py", "build-engine.sh", "build-options.sh")),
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
    require(set(m["coverage"]) == set(pgo.VALID_ARCHES), "missing architecture coverage")
    for arch, proof in m["coverage"].items():
        pgo_coverage.verify(proof["counters"])
        require(proof["sha256"] == m["archives"][f"pgo-clang-{arch}.profdata"]["sha256"]
                and len(proof["seconds"]) == 22
                and all(type(t) in (float, int) and 0 <= t < 86400 for t in proof["seconds"]),
                "unbound workload evidence")
    age = (datetime.now(timezone.utc) - pgo._parse_utc(m["built_utc"])).total_seconds()
    require(age >= 0 and (channel == "stable" or age < 7 * 86400), "expired or future profile")
    rev = json.loads((stage / "revisions-pgo.json").read_bytes())
    require(rev["source_stamp"] == m["generation"]
            and rev["toolchain_digest"] == lock["image_digest"]
            and rev["manifest_sha256"] == m["policy"]["inputs"]["manifest.json"]
            and set(rev["source_receipts_by_arch"]) == set(pgo.VALID_ARCHES)
            and rev["verification_complete"] is True, "missing source provenance")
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
    meta = json.loads((stage / FILES[0]).read_bytes())
    require(meta["generation"] == descriptor["stamp"] and meta["builder_commit"] == descriptor["builder"]
            and meta["version"] == descriptor["version"],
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
            IndexError, OverflowError, RecursionError) as exc:
        print(f"[PGO] unavailable ({type(exc).__name__}): {str(exc)[:160]!r}")
        return False


def authorize(env, builder):
    require(env.get("GITHUB_EVENT_NAME") in ("schedule", "workflow_dispatch")
            and env.get("GITHUB_REPOSITORY") == REPO and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("DEFAULT_BRANCH") == "main" and env.get("PUBLISH") == "true"
            and env.get("GITHUB_SHA") == builder and env.get("VERIFIED") == "success"
            and env.get("GITHUB_WORKFLOW_REF") == f"{REPO}/.github/workflows/build.yml@refs/heads/main",
            "denied PGO publisher")


def rotate(old, candidate, channel):
    """Select the two slots, never consuming a stable slot for a rebuild."""
    active = old.get("current")
    prior = old.get("previous")
    if active:
        require(candidate["run"] > active["run"], "stale or replayed generation")
        if channel == "nightly" or active["version"] != candidate["version"]:
            if channel == "stable":
                def number(item):
                    ref = item["version"].split("-")[0]
                    require(re.fullmatch(r"n\d+\.\d+(?:\.\d+)?", ref), "invalid stable version")
                    return tuple(map(int, ref[1:].split(".")))
                require(number(candidate) >= number(active), "stable rollback")
                if number(candidate) == number(active):
                    return {"current": candidate, "previous": prior}
            prior = active
    return {"current": candidate, "previous": prior}


def switch(store, item, channel):
    before = store.read()
    after = rotate(before, item, channel)
    for name in FILES:
        store.upload(item, name)
    store.verify(item)
    require(before == store.read(), "concurrent PGO promotion")
    store.replace(after)
    require(after == store.read(), "unconfirmed PGO cutover")
    store.verify(item)
    # Never retire a generation on an ambiguous upload or unconfirmed switch.
    for obsolete in before.values():
        if obsolete and obsolete not in after.values():
            store.retire(obsolete)


class RollingRelease:
    """One serialized main publisher. Only a single Release body update changes the active set."""

    def __init__(self, channel, stage, builder, temp):
        self.channel, self.stage, self.temp = channel, stage, temp
        self.tag = TAGS[channel]
        self.api = f"repos/{REPO}/releases"
        if not any(r["tag_name"] == self.tag for r in pages(self.api)):
            gh("release", "create", self.tag, "--latest=false", "--target", builder,
               "--title", self.tag, "--notes", "{}")
        self.endpoint = self.api + "/tags/" + self.tag

    def read(self):
        release = json.loads(gh("api", self.endpoint))
        require(not release["draft"] and release["tag_name"] == self.tag, "unexpected profile release")
        self.url = self.api + "/" + str(int(release["id"]))
        index = json.loads(release["body"])
        require(isinstance(index, dict) and (not index or set(index) == {"current", "previous"}),
                "unknown generation index")
        return index

    def upload(self, item, name):
        path = self.temp / (item["prefix"] + "--" + name)
        shutil.copyfile(self.stage / name, path)
        gh("release", "upload", self.tag, path)

    def verify(self, item):
        remote = {a["name"]: a for a in pages(self.url + "/assets")}
        validate_upload(list(self.temp.iterdir()), remote)
        with tempfile.TemporaryDirectory() as tmp:
            download(Path(tmp), self.channel, item)

    def replace(self, index):
        gh("api", "-X", "PATCH", self.url, "-f", "make_latest=false",
           "-f", "body=" + json.dumps(index, sort_keys=True))

    def retire(self, item):
        names = {item["prefix"] + "--" + name: item["files"][name] for name in FILES}
        for asset in pages(self.url + "/assets"):
            if asset["name"] in names and asset.get("digest") == "sha256:" + names[asset["name"]]:
                gh("api", "-X", "DELETE", self.api + "/assets/" + str(int(asset["id"])))


def promote(stage, builder):
    env = os.environ
    authorize(env, builder)
    channel = env["CHANNEL"]
    run_id = int(env["GITHUB_RUN_ID"])
    run = json.loads(gh("api", f"repos/{REPO}/actions/runs/{run_id}"))
    require(run["head_sha"] == builder and run["head_branch"] == "main"
            and run["event"] == env["GITHUB_EVENT_NAME"] and run["head_repository"]["full_name"] == REPO
            and run["path"] == ".github/workflows/build.yml" and run["run_attempt"] == int(env["GITHUB_RUN_ATTEMPT"])
            and json.loads(gh("api", f"repos/{REPO}/commits/main"))["sha"] == builder, "untrusted run")
    stamp = env["STAMP"]
    require(re.fullmatch(r"\d{8}-\d{6}-" + str(run_id) + "-" + str(run["run_attempt"]), stamp), "wrong run")
    candidate = dict(run=run_id, builder=builder, stamp=stamp, version=version(channel),
                     prefix=version(channel) + "-" + stamp,
                     files={name: pgo.sha256_file(stage / name) for name in FILES})
    with tempfile.TemporaryDirectory() as tmp:
        switch(RollingRelease(channel, stage, builder, Path(tmp)), candidate, channel)
