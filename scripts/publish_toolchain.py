#!/usr/bin/env python3
"""Publish and read back a complete M0 candidate before changing the rolling channel."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


CHANNEL = "toolchain-latest"
DIST = Path("/tmp/toolchain-dist")
STATE = Path("/tmp/toolchain-release-state.json")
ASSETS = {"SHA256SUMS-toolchain.txt", "TOOLCHAIN_LICENSES.md", "toolchain-metadata.json"} | {
    f"toolchain-{name}.tar.zst"
    for name in ("host", "host-pgo", "licenses", "rustup", "sysroot-x86-64-v3", "sysroot-x86-64")
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(*args, payload=None):
    return subprocess.check_output(args, text=True, input=payload).strip()


def api(path, method="GET", **data):
    url = f"repos/{os.environ['GITHUB_REPOSITORY']}/releases/{path}".rstrip("/")
    options = ["--input", "-"] if data else []
    result = command("gh", "api", "-X", method, url, *options, payload=json.dumps(data) if data else None)
    return json.loads(result) if result else None


def revision(tag):
    out = command("git", "ls-remote", "--refs", "origin", f"refs/tags/{tag}")
    return out.split()[0] if out else ""


def move_tag(tag, previous, new):
    # Compare-and-swap only the exact release ref observed earlier.
    ref = f"refs/tags/{tag}"
    command("git", "push", f"--force-with-lease={ref}:{previous}", "origin", f"{new}:{ref}")
    require(revision(tag) == new, f"Tag move failed for {tag}")


def sha(path):
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def verify(release, tag, rid, *, public):
    require(release["tag_name"] == tag and release["id"] == rid, "Unexpected release identity")
    require(release["draft"] != public and not release["prerelease"], "Wrong release visibility")
    assets = release["assets"]
    require(len(assets) == len(ASSETS) and {a["name"] for a in assets} == ASSETS, "Incomplete asset set")
    with tempfile.TemporaryDirectory() as tmp:
        for asset in assets:
            name = asset["name"]
            path = DIST / name
            digest = sha(path)
            require(asset["state"] == "uploaded" and asset["size"] == path.stat().st_size > 0
                    and asset["digest"] == digest, f"Bad asset {name}")
            if public:
                # The public distribution must be usable without GITHUB_TOKEN.
                dest = Path(tmp) / name
                subprocess.run(["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                                "--retry", "5", "--retry-all-errors", "--max-time", "300",
                                "-o", dest, asset["browser_download_url"]], check=True)
                require(sha(dest) == digest, f"Public download mismatch for {name}")
                dest.unlink()
            print(f"[toolchain-release] {tag} {name} {digest}", flush=True)


def stage(tag, head):
    require({p.name for p in DIST.iterdir()} == ASSETS, "Unrecognized distribution contents")
    previous = revision(CHANNEL)
    old = api(f"tags/{CHANNEL}") if previous else None
    if old:
        require(not old["draft"] and not old["immutable"] and old["tag_name"] == CHANNEL,
                "Cannot safely move previous toolchain")
    require(not revision(tag), "Candidate tag already exists")
    move_tag(tag, "", head)
    candidate = api("", "POST", tag_name=tag, target_commitish=head, draft=True, make_latest="false",
                    name=f"Prebuilt LLVM/Clang Dual-Sysroot Toolchain ({os.environ['DATE_TAG']})",
                    body=Path("/tmp/toolchain-release-notes.md").read_text(encoding="utf-8"))
    rid = candidate["id"]
    command("gh", "release", "upload", tag, *[str(DIST / name) for name in sorted(ASSETS)])
    verify(api(rid), tag, rid, public=False)
    api(rid, "PATCH", draft=False, make_latest="false")
    verify(api(f"tags/{tag}"), tag, rid, public=True)
    STATE.write_text(json.dumps({"tag": tag, "id": rid, "previous": previous, "old": old and old["id"]}))


def promote(tag, head):
    state = json.loads(STATE.read_text())
    rid, previous, old = state["id"], state["previous"], state["old"]
    require(state["tag"] == tag and revision(tag) == head, "Candidate changed")
    require(revision(CHANNEL) == previous, "Rolling ref changed")
    require(api(f"tags/{tag}")["id"] == rid, "Candidate release changed")
    backup = f"toolchain-previous-{old}"
    if old:
        require(old != rid and api(f"tags/{CHANNEL}")["id"] == old and not revision(backup),
                "Previous release changed")
        command("git", "fetch", "--depth=1", "origin", f"refs/tags/{CHANNEL}")
        require(command("git", "rev-parse", "FETCH_HEAD") == previous, "Previous ref changed")
        # A temporary name keeps the old public assets intact until both
        # download paths and the pinned image have been checked.
        api(old, "PATCH", tag_name=backup, target_commitish=previous, make_latest="false")
    try:
        if previous != head:
            move_tag(CHANNEL, previous, head)
        api(rid, "PATCH", tag_name=CHANNEL, target_commitish=head, make_latest="false")
        verify(api(f"tags/{CHANNEL}"), CHANNEL, rid, public=True)
        require(revision(CHANNEL) == head, "Rolling release points to the wrong commit")
    except Exception:
        if api(rid)["tag_name"] == CHANNEL:
            api(rid, "PATCH", tag_name=tag, target_commitish=head, make_latest="false")
        if old:
            if previous != head and revision(CHANNEL) == head:
                move_tag(CHANNEL, head, previous)
            api(old, "PATCH", tag_name=CHANNEL, target_commitish=previous, make_latest="false")
        raise
    print(f"[toolchain-release] verified {CHANNEL} id={rid} commit={head}", flush=True)
    if old:
        require(api(old)["tag_name"] == backup and api(f"tags/{CHANNEL}")["id"] == rid,
                "Refusing to delete a release outside this promotion")
        api(old, "DELETE")
        if revision(backup) == previous:
            move_tag(backup, previous, "")
    if revision(tag) == head:
        move_tag(tag, head, "")


if __name__ == "__main__":
    commit = os.environ["GITHUB_SHA"]
    require(re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", commit)
            and command("git", "rev-parse", "HEAD") == commit, "Unexpected checkout")
    build = f"toolchain-build-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    {"stage": stage, "promote": promote}[sys.argv[1]](build, commit)
