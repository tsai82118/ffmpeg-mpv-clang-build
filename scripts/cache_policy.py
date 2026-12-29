#!/usr/bin/env python3
"""Bound combined build caches and retire only superseded entries on this ref."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

KEY = re.compile(r"^full-(nightly|stable)-(x86-64-v3|x86-64)-[a-f0-9]{64}-(\d+)-(\d+)$")


def stale_ids(rows, ref, run_id, attempt):
    current = set()
    prior = []
    for row in rows:
        match = KEY.fullmatch(row["key"])
        if not match or row.get("ref") != ref:
            continue
        channel, arch, run, number = match.groups()
        if (int(run), int(number)) == (run_id, attempt) and row["size_in_bytes"] > 0:
            current.add((channel, arch))
        if (int(run), int(number)) < (run_id, attempt):
            prior.append(((channel, arch), row["id"]))
    return [cache_id for key, cache_id in prior if key in current]


def budget_mib(used):
    # Reserve 1 GB for other workflows and archive overhead. Four builders
    # may finish simultaneously. Existing generations still count until cleanup.
    if type(used) is not int or used < 0:
        return 0
    return min(900, max(0, 9_000_000_000 - used) // (4 * 1024**2))


def plan_budget():
    endpoint = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/cache/usage"
    try:
        usage = json.loads(subprocess.check_output(["gh", "api", endpoint]))
        limit = budget_mib(usage["active_caches_size_in_bytes"])
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError):
        print("[cache] Unable to determine repository usage. Skip saving this generation.")
        limit = 0
    print(f"[cache] per-builder limit={limit} MiB")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print(f"cache_mib={limit}", file=out)


def bound(root):
    limit = min(900, int(os.environ.get("CACHE_MIB") or 0)) * 1024**2
    # Re-download extracted crates. Retain registry archives and git databases.
    cargo = root / "cargo"
    for folder in (cargo / "registry/src", cargo / "git/checkouts"):
        if folder.is_dir():
            shutil.rmtree(folder)
    for folder in (None, cargo / "registry", cargo / "git", root / "sccache"):
        if folder is not None and folder.is_dir():
            shutil.rmtree(folder)
        size = sum(p.stat().st_size for p in root.rglob("*") if not p.is_symlink() and p.is_file())
        if size <= limit:
            break
    print(f"[cache] bytes={size}")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print(f"save={str(0 < size <= limit).lower()}", file=out)


def prune():
    api = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/caches"
    pages = json.loads(subprocess.check_output(["gh", "api", "--paginate", "--slurp", api + "?per_page=100"]))
    rows = [item for page in pages for item in page["actions_caches"]]
    for cache_id in stale_ids(rows, os.environ["GITHUB_REF"], int(os.environ["GITHUB_RUN_ID"]),
                              int(os.environ["GITHUB_RUN_ATTEMPT"])):
        subprocess.run(["gh", "api", "-X", "DELETE", f"{api}/{int(cache_id)}"], check=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["budget"]:
        plan_budget()
    elif sys.argv[1:] == ["prune"]:
        prune()
    elif sys.argv[1:] == ["bound", "/tmp/full-cache"]:
        bound(Path(sys.argv[2]))
    else:
        raise SystemExit("Expected budget, prune or bound /tmp/full-cache")
