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
    return subprocess.check_output(args, text=True, encoding="utf-8", input=payload).strip()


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


def backup_tag(old, previous, tag):
    # Keep the original build tag after promotion. On later updates it already
    # points at the previous binary's source, even if workflows have changed.
    tags = command("git", "ls-remote", "--refs", "origin", "refs/tags/toolchain-build-*")
    for row in tags.splitlines():
        sha, ref = row.split()
        name = ref.removeprefix("refs/tags/")
        if sha == previous and name != tag and re.fullmatch(r"toolchain-build-\d+-\d+", name):
            return name
    return f"toolchain-previous-{old}"


def bind_release(rid, tag, commit):
    # Never ask the Releases API to create a tag at another workflow revision.
    require(revision(tag) == commit, f"Unexpected target for {tag}")
    result = api(rid, "PATCH", tag_name=tag, make_latest="false")
    require(result["id"] == rid and result["tag_name"] == tag, "Release binding failed")


def advance_channel(previous, head):
    require(revision(CHANNEL) == previous, "Channel changed during promotion")
    if not previous:
        move_tag(CHANNEL, "", head)
    elif previous != head:
        # Only fast-forward this single ref. Never force a history change.
        url = f"repos/{os.environ['GITHUB_REPOSITORY']}/git/refs/tags/{CHANNEL}"
        command("gh", "api", "-X", "PATCH", url, "--input", "-",
                payload=json.dumps({"sha": head, "force": False}))
    require(revision(CHANNEL) == head, "Rolling ref did not advance")


def promote(tag, head, state=None):
    state = state or json.loads(STATE.read_text())
    rid, previous, old = state["id"], state["previous"], state["old"]
    require(state["tag"] == tag and revision(tag) == head, "Candidate changed")
    current = revision(CHANNEL)
    require(current in (previous, head), "Unexpected rolling ref")
    candidate = api(rid)
    require(candidate["tag_name"] in (tag, CHANNEL) and not candidate["draft"]
            and not candidate["prerelease"], "Candidate release changed")
    if candidate["tag_name"] == tag:
        require(api(f"tags/{tag}")["id"] == rid, "Candidate ID changed")
        if old:
            backup = backup_tag(old, previous, tag)
            predecessor = api(old)
            require(old != rid and not predecessor["immutable"] and not predecessor["draft"]
                    and predecessor["tag_name"] in (CHANNEL, backup), "Previous release changed")
            if predecessor["tag_name"] == CHANNEL:
                require(current == previous and api(f"tags/{CHANNEL}")["id"] == old,
                        "Previous ref or release changed")
                if not revision(backup):
                    # Bootstrap for legacy releases without a retained build tag.
                    # If the actor lacks permission, stop before altering either release.
                    if command("git", "rev-parse", "--is-shallow-repository") == "true":
                        command("git", "fetch", "--depth=1", "origin", f"refs/tags/{CHANNEL}")
                    require(revision(CHANNEL) == previous, "Previous ref changed")
                    command("git", "push", "origin", f"{previous}:refs/tags/{backup}")
                bind_release(old, backup, previous)
            require(revision(backup) == previous and api(f"tags/{backup}")["id"] == old,
                    "Previous release is not safely backed up")
        try:
            if current != head:
                advance_channel(previous, head)
            bind_release(rid, CHANNEL, head)
        except Exception:
            # Restore the old URL if the ref was not advanced. Otherwise both
            # releases remain available and a retry resumes at the new ref.
            if old and revision(CHANNEL) == previous and api(rid)["tag_name"] == tag:
                bind_release(old, CHANNEL, previous)
            raise
    require(revision(CHANNEL) == head, "Wrong rolling commit")
    verify(api(f"tags/{CHANNEL}"), CHANNEL, rid, public=True)
    print(f"[toolchain-release] verified {CHANNEL} id={rid} commit={head}", flush=True)


def published_lock(path, branch):
    """Keep the previous release if the lock was not committed and pushed."""
    ref = f"refs/heads/{branch}"
    command("git", "check-ref-format", ref)
    tip = command("git", "rev-parse", "HEAD")
    require(command("git", "ls-remote", "--refs", "origin", ref).split() == [tip, ref],
            "The release branch moved or the lock was not pushed")
    raw = path.read_bytes()
    require(raw == subprocess.check_output(["git", "show", "HEAD:toolchain.lock.json"]),
            "The committed lock does not match the verified lock")
    return json.loads(raw)


def retire(state, head, lock):
    """Only retire the known predecessor after verifying the new lock and public URL."""
    old, rid, previous = state["old"], state["id"], state["previous"]
    if not old:
        return
    meta = json.loads((DIST / "toolchain-metadata.json").read_text(encoding="utf-8"))
    require(lock["builder_commit"] == head == meta["builder_commit"]
            and lock["image_digest"] == meta["image_digest"]
            and "sha256:" + lock["sums_sha256"] == sha(DIST / "SHA256SUMS-toolchain.txt"),
            "Release, lock and builder disagree")
    require(revision(CHANNEL) == head and old != rid, "Refusing to retire the active release")
    verify(api(f"tags/{CHANNEL}"), CHANNEL, rid, public=True)
    backup = backup_tag(old, previous, state["tag"])
    require(api(old)["tag_name"] == backup and revision(backup) == previous
            and api(f"tags/{CHANNEL}")["id"] == rid and revision(CHANNEL) == head,
            "Unexpected previous release or channel changed during verification")
    api(old, "DELETE")
    if backup == f"toolchain-previous-{old}" and revision(backup) == previous:
        move_tag(backup, previous, "")


if __name__ == "__main__":
    commit = os.environ["GITHUB_SHA"]
    require(re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", commit), "Invalid builder commit")
    tip = command("git", "rev-parse", "HEAD")
    build = f"toolchain-build-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    if sys.argv[1] == "retire":
        require(tip == commit or (command("git", "rev-parse", "HEAD^") == commit
                and command("git", "diff", "--name-only", commit, tip) == "toolchain.lock.json"),
                "Only a lock update may follow the builder checkout")
        lock = published_lock(Path(sys.argv[2]), os.environ["GITHUB_REF_NAME"])
        retire(json.loads(STATE.read_text()), commit, lock)
    else:
        require(tip == commit, "Unexpected checkout")
        {"stage": stage, "promote": promote}[sys.argv[1]](build, commit)
