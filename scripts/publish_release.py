#!/usr/bin/env python3
"""Stage and upload fully verified, independently versioned GPL release assets."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from full_build import ARCHES, PRODUCTS, archive_name, compare, require
from manifest_tool import sha256_file

STAMP = r"\d{8}-\d{6}-\d+-\d+"
DAILY = re.compile(rf"daily-({STAMP})")
STABLE = {"ffmpeg": r"n\d+\.\d+(?:\.\d+)?", "mpv": r"v\d+\.\d+\.\d+"}


def product_names(product, generation):
    return [archive_name(product, arch, generation) for arch in ARCHES] + [
        f"{label}-{product}-{generation}.{ext}" for label, ext in (
            ("revisions", "json"), ("GPL-3.0", "txt"), ("THIRD_PARTY_LICENSES", "md"), ("SHA256SUMS", "txt")
        )
    ]


def prepare(root, pin, builder, stamp, dest):
    require(re.fullmatch(STAMP, stamp), "unexpected stamp")
    revisions = compare(root, pin, builder, stamp, publish=True)
    require(pin["license"] == "gpl", "only GPL releases are supported")
    stable = pin["channel"] == "stable"
    for product in PRODUCTS:
        version = pin[product + "_ref"]
        if stable:
            require(re.fullmatch(STABLE[product], version), f"unexpected {product} version")
        generation = f"{version}-{stamp}" if stable else stamp
        names = product_names(product, generation)
        notices = []
        for arch, name in zip(ARCHES, names):
            archive = root / arch / archive_name(product, arch, stamp)
            shutil.copyfile(archive, dest / name)
            with zipfile.ZipFile(archive) as zf:
                # Each architecture records its own snapshot timestamp.
                notices.append(f"# {arch}\n\n".encode() + zf.read("THIRD_PARTY_LICENSES.md"))
        (dest / names[2]).write_text(json.dumps(revisions, indent=2, sort_keys=True) + "\n")
        shutil.copyfile("licenses/GPL-3.0.txt", dest / names[3])
        (dest / names[4]).write_bytes(b"\n".join(notices))
        sums = "".join(f"{sha256_file(dest / name)}  {name}\n" for name in names[:-1])
        (dest / names[-1]).write_text(sums)


def stable_prune(assets):
    """Only recognize intact sets. Keep the latest rebuild of each of the last two versions."""
    expired = []
    for product, pattern in STABLE.items():
        complete = []
        for name in assets:
            match = re.fullmatch(rf"SHA256SUMS-{product}-({pattern})-({STAMP})\.txt", name)
            if match:
                version, stamp = match.groups()
                group = product_names(product, f"{version}-{stamp}")
                if all(assets.get(n, {}).get("state") == "uploaded"
                       and assets[n].get("size", 0) > 0 for n in group):
                    complete.append((stamp, version, group))
        versions = set()
        for _, version, group in sorted(complete, reverse=True):
            if version in versions or len(versions) >= 2:
                expired.extend(group)
            versions.add(version)
    return expired


def daily_prune(releases):
    tags = {r["tag_name"] for r in releases if not r["draft"] and DAILY.fullmatch(r["tag_name"])}
    return sorted(tags, reverse=True)[14:]


def gh(*args):
    return subprocess.check_output(["gh", *map(str, args)], text=True)


def pages(endpoint):
    data = json.loads(gh("api", "--paginate", "--slurp", endpoint + "?per_page=100"))
    return [row for page in data for row in page]


def validate_upload(files, assets):
    for path in files:
        row = assets.get(path.name, {})
        require(row.get("state") == "uploaded" and row.get("size") == path.stat().st_size
                and row.get("digest") == "sha256:" + sha256_file(path), f"upload mismatch: {path.name}")


def publish(folder, channel, stamp, builder):
    api = "repos/{owner}/{repo}/releases"
    stable = channel == "stable"
    tag = "stable" if stable else f"daily-{stamp}"
    latest = "--latest=false" if stable else "--latest=true"
    release = next((r for r in pages(api) if r["tag_name"] == tag), None)
    if release is None:
        gh("release", "create", tag, "--target", builder, "--draft", "--title",
           "Stable" if stable else f"Daily {stamp}", "--notes", "Verified Windows GPLv3 builds.")
        release = next(r for r in pages(api) if r["tag_name"] == tag)

    def fetch_assets():
        return {r["name"]: r for r in pages(f"{api}/{int(release['id'])}/assets")}

    files = sorted(folder.iterdir())
    sums = [f for f in files if f.name.startswith("SHA256SUMS-")]
    payload = [f for f in files if f not in sums]
    require(len(sums) == len(PRODUCTS) and len(payload) == 10, "incomplete release")
    # Never overwrite good files. The checksums mark a completed generation.
    gh("release", "upload", tag, *payload)
    validate_upload(payload, fetch_assets())
    gh("release", "upload", tag, *sums)
    assets = fetch_assets()
    validate_upload(files, assets)
    gh("release", "edit", tag, "--draft=false", latest)
    live = pages(api)
    require(any(r["tag_name"] == tag and not r["draft"] for r in live), "release is not public")
    if stable:
        for name in stable_prune(assets):
            gh("api", "-X", "DELETE", f"{api}/assets/{int(assets[name]['id'])}")
    else:
        for expired in daily_prune(live):
            gh("release", "delete", expired, "--cleanup-tag", "--yes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--pin", type=Path, required=True)
    parser.add_argument("--stamp", required=True)
    args = parser.parse_args()
    require(os.environ["GITHUB_EVENT_NAME"] in ("schedule", "workflow_dispatch")
            and os.environ["GITHUB_REF"] == "refs/heads/main" and os.environ["PUBLISH"] == "true",
            "publishing requires authorized main run")
    pin = json.loads(args.pin.read_bytes())
    require(pin["channel"] in ("nightly", "stable"), "unknown channel")
    builder = os.environ["GITHUB_SHA"]
    with tempfile.TemporaryDirectory() as tmp:
        prepare(args.root, pin, builder, args.stamp, Path(tmp))
        publish(Path(tmp), pin["channel"], args.stamp, builder)


if __name__ == "__main__":
    main()
