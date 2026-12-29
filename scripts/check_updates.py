#!/usr/bin/env python3
"""Read-only manifest watch. Check exact refs, stable release families and source archives."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import subprocess
import urllib.request

from manifest_tool import (GIT_SHA_RE, ManifestError, _run_git, load_manifest,
                           parse_ls_remote_commit, validate_https_url, validate_manifest)


def newest(name, ref, tags):
    """Only compare the same upstream tag convention. Never suggest release candidates."""
    if name == "ffmpeg":
        pattern = r"n(\d+\.\d+(?:\.\d+)?)"
    elif name in ("mpv", "libplacebo"):
        pattern = r"v(\d+\.\d+\.\d+)"
    else:
        match = re.fullmatch(r"([^\d]*)(\d+(?:[._-]\d+)*)", ref)
        if not match:
            return ref
        sep = re.search(r"[._-]", match[2])
        suffix = rf"(?:{re.escape(sep[0])}\d+)*" if sep else ""
        pattern = re.escape(match[1]) + rf"(\d+{suffix})"
    versions = {}
    for tag in [ref, *tags]:
        match = re.fullmatch(pattern, tag)
        if match:
            key = tuple(map(int, re.split("[._-]", match[1])))
            # SDL3 belongs to a different API. GLib odd minor numbers are development builds.
            if name == "sdl2" and key[0] != 2:
                continue
            if name == "libvpl" and key[0] >= 1000:
                continue  # Historical calendar releases predate the API tags.
            if name in ("pango", "gdk-pixbuf") and (len(key) != 3 or key[1] >= 90):
                continue
            if name in ("glib", "pango", "gdk-pixbuf") and len(key) >= 2 and key[1] % 2:
                continue
            versions.setdefault(key, tag)
    return versions[max(versions)] if versions else ref


def archive_digest(entry):
    errors = []
    for url in [entry["url"], *entry.get("mirrors", [])]:
        validate_https_url(url, "archive")
        try:
            with urllib.request.urlopen(url, timeout=90) as response:
                validate_https_url(response.geturl(), "redirect")
                digest = hashlib.sha256()
                for block in iter(lambda: response.read(1024 * 1024), b""):
                    digest.update(block)
            return digest.hexdigest()
        except OSError as exc:
            errors.append(str(exc))
    raise ManifestError(", ".join(errors))


def check(item):
    channel, entry = item
    name = entry["name"]
    row = dict(channel=channel, package=name, current=entry.get("ref", entry.get("sha256")))
    try:
        if entry.get("source_type") == "tarball":
            actual = archive_digest(entry)
            return dict(row, resolved=actual, status="verified" if actual == entry["sha256"] else "mismatch")
        ref = entry["ref"]
        if GIT_SHA_RE.fullmatch(ref):
            return dict(row, resolved=ref, status="pinned")
        listing = _run_git(["ls-remote", "--tags", "--heads", entry["repo"]])
        commit = parse_ls_remote_commit(listing, ref)
        tags = [s.split("refs/tags/", 1)[1] for s in listing.splitlines() if "\trefs/tags/" in s]
        if ref not in tags:
            return dict(row, resolved=commit, status="tracking")
        candidate = newest(name, ref, tags)
        return dict(row, resolved=commit, candidate=candidate, status="update" if candidate != ref else "current")
    except (OSError, ManifestError, subprocess.TimeoutExpired) as exc:
        return dict(row, status="error", error=str(exc))


def inventory(path):
    manifest, _ = load_manifest(path)
    seen = set()
    for channel in ("nightly", "stable"):
        packages, _, order = validate_manifest(path, profile="full", license_mode="gpl", channel=channel)
        for name in order:
            pkg = packages[name]
            for entry in [pkg, *pkg["extra_repos"]]:
                scope = channel if entry["name"] in manifest["channels"][channel] else "shared"
                key = (scope, entry["name"], entry.get("repo"), entry.get("ref"))
                if key not in seen:
                    seen.add(key)
                    yield scope, entry


def markdown(rows):
    lines = ["# Upstream checks", "", "| Scope | Package | Current | Candidate or resolved ID | Status |",
             "|---|---|---|---|---|"]
    for row in rows:
        value = row.get("candidate") or row.get("resolved", "see JSON")
        lines.append(f"| {row['channel']} | {row['package']} | {row['current']} | {value} | {row['status']} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path("packages/manifest.json"))
    parser.add_argument("--json", type=Path, required=True)
    parser.add_argument("--markdown", type=Path, required=True)
    args = parser.parse_args()
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(check, inventory(args.manifest)))
    args.json.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8", newline="\n")
    args.markdown.write_text(markdown(rows), encoding="utf-8", newline="\n")
    return int(any(r["status"] in ("error", "mismatch") for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
