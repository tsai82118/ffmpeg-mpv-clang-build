#!/usr/bin/env python3
"""Share one verified profile pair per build. Only trusted main jobs can publish."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil

import pgo_release as pgo
from full_build import ARCHES, require
from manifest_tool import sha256_file
from profile_store import policy, version, sources, restore, validate, promote, authorize


def verify(root, lock, repo):
    return pgo.verify_pgo_manifest(
        stage_dir=root, sums_file=root / "SHA256SUMS-pgo.txt", metadata_file=root / "pgo-metadata.json",
        repo=repo, expected_clang_ver=lock["clang_version"], expected_toolchain_digest=lock["image_digest"],
    )


def assemble(dist, out, lock, repo, builder, channel):
    now = datetime.now(timezone.utc)
    digest = sha256_file(Path("packages/manifest.json"))
    pin = json.loads((dist / "pinned-manifest" / f"{channel}.json").read_bytes())
    require(pin["channel"] == channel and pin["license"] == "gpl" and pin["profile"] == "full"
            and pin["manifest_sha256"] == digest, "unexpected training pin")
    evidence = {}
    for arch in ARCHES:
        folder = dist / f"build-{channel}-{arch}"
        rev = json.loads((folder / "revisions.json").read_bytes())
        require(rev["channel"] == channel and rev["license"] == "gpl" and rev["profile"] == "full",
                "unexpected training profile")
        require(all(rev["upstream_commits"][name] == item["commit"] for name, item in pin["packages"].items()),
                "incorrect training sources")
        require((folder / f"pgo-arch-{arch}.json").is_file(), "missing architecture")
        evidence[arch] = json.loads((folder / f"pgo-arch-{arch}.json").read_bytes())["coverage"]
    rc, summary = pgo.assemble_pgo_release(
        pin=pin, stamp=os.environ["STAMP"], in_dir=dist, out_dir=out, repository=repo, clang_version=lock["clang_version"],
        toolchain_digest=lock["image_digest"], manifest_sha256=digest, builder_commit=builder,
        date_tag=now.strftime("%Y%m%d"), built_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    require(rc == 0, f"incomplete profile pair: {summary}")
    path = out / "pgo-metadata.json"
    meta = json.loads(path.read_bytes())
    meta.update(coverage=evidence, channel=channel, version=version(channel), policy=policy(),
                sources=sources(pin["packages"]), generation=os.environ["STAMP"])
    path.write_text(json.dumps(meta, sort_keys=True) + "\n")
    verify(out, lock, repo)
    print("Both synthetic profiles verified", meta["archives"])


def publish(stage, builder):
    authorize(os.environ, builder)
    promote(stage, builder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("restore", "assemble", "check", "publish"))
    action = parser.parse_args().action
    lock = json.loads(Path("toolchain.lock.json").read_bytes())
    repo, channel = os.environ["GITHUB_REPOSITORY"], os.environ["CHANNEL"]
    pins = Path("/tmp/pins")
    stage = pins / "profiles"
    pin = json.loads((pins / f"{channel}.json").read_bytes())
    builder = os.environ["GITHUB_SHA"]
    if action == "restore":
        if os.environ["PGO_MODE"] == "off":
            decision = "off"
        elif os.environ["FORCE"] == "true":
            decision = "train"
        else:
            decision = "reuse" if restore(stage, lock, repo, channel, pin["packages"]) else "train"
        print("PGO decision", channel, decision)
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            print("decision=" + decision, file=out)
        return
    if action == "assemble":
        dist = Path("/tmp/train")
        (dist / "pinned-manifest").mkdir()
        shutil.copy2(pins / f"{channel}.json", dist / "pinned-manifest")
        for arch in ARCHES:
            (dist / f"train-{channel}-{arch}").rename(dist / f"build-{channel}-{arch}")
        assemble(dist, stage, lock, repo, builder, channel)
    meta = validate(stage, lock, repo, channel, pin["packages"], fresh=True)
    require(meta["builder_commit"] == builder and meta["generation"] == os.environ["STAMP"],
            "untrusted candidate provenance")
    rev = json.loads((stage / "revisions-pgo.json").read_bytes())
    require(rev["resolution_id"] == pin["resolution_id"] and pin["channel"] == channel
            and pin["license"] == "gpl" and pin["profile"] == "full", "wrong training resolution")
    if action == "publish":
        for arch in ARCHES:
            handoff = Path("/tmp/dist") / f"build-{channel}-{arch}"
            names = ["pgo-metadata.json", f"pgo-clang-{arch}.profdata"]
            require((handoff / "profile-use.txt").read_text().splitlines() ==
                    [f"{sha256_file(stage / name)}  {name}" for name in names]
                    and json.loads((handoff / "summary.json").read_bytes())["optimization"] == "pgo",
                    f"{arch}: candidate did not produce the accepted products")
        publish(stage, builder)


if __name__ == "__main__":
    main()
