"""Per-run evidence outside disposable package and build trees."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

if __package__:
    from .source_git import ManifestError, SHA, git, routes, submodules
else:
    from source_git import ManifestError, SHA, git, routes, submodules


def require(ok, message):
    if not ok:
        raise ManifestError(message)


def write_once(path, data):
    with path.open("xb") as stream:
        stream.write((json.dumps(data, sort_keys=True) + "\n").encode())


def read(path):
    if not path.is_file() or path.is_symlink():
        raise ManifestError(f"Missing evidence stamp={path.name}")
    return json.loads(path.read_bytes())


def identity(args, pin):
    return dict(resolution=pin["resolution_id"], manifest=pin["manifest_sha256"],
                channel=pin["channel"], arch=args.arch, stamp=args.stamp, session=args.evidence_dir.name)


def entries(package):
    return [package, *package.get("extra_repos", [])]


def check_receipt(entry, receipt):
    name = entry["name"]
    sources = routes(entry) if "repo" in entry else [entry["url"], *entry["mirrors"]]
    require(isinstance(receipt, dict) and set(receipt) == {"head", "source", "attempts", "submodules"},
            f"{name}: incomplete checkout evidence")
    require(receipt["source"] in sources, f"{name}: unapproved transport")
    require(receipt["head"] == entry["commit"],
            f"{name}: base expected={entry['commit']} observed={receipt['head']}")
    require(type(receipt["attempts"]) is int and 1 <= receipt["attempts"] <= 3,
            f"{name}: invalid attempt count")
    require(isinstance(receipt["submodules"], dict) and
            bool(receipt["submodules"]) == bool(entry.get("submodules")) and
            all(isinstance(v, str) and SHA.fullmatch(v) for v in receipt["submodules"].values()), f"{name}: invalid gitlinks")


def checkout(path, receipt, name):
    require((path / ".git").exists(), f"{name}: checkout missing base={receipt['head']}")
    require(git(["config", "--get", "remote.origin.url"], cwd=path).strip() == receipt["source"],
            f"{name}: checkout origin changed expected={receipt['source']} observed=unapproved base={receipt['head']}")
    return git(["rev-parse", "HEAD"], cwd=path).strip()


def record(args, pin, receipts):
    package = pin["packages"][args.package]
    for entry in entries(package):
        name = entry["name"]
        receipt = receipts[name]
        check_receipt(entry, receipt)
        if "repo" in entry:
            path = args.dest / entry.get("subdir", "")
            actual = checkout(path, receipt, name)
            require(actual == receipt["head"], f"{name}: pre-patch HEAD expected={receipt['head']} observed={actual}")
            git(["diff", "--quiet", "--ignore-submodules=all", "HEAD"], cwd=path)
    write_once(args.evidence_dir / (args.package + ".base"), dict(
        identity=identity(args, pin), receipts=receipts, package=package))


def patch_state(path, name, receipt, paths=None):
    head = checkout(path, receipt, name)
    base = receipt["head"]
    if head != base:
        git(["merge-base", "--is-ancestor", base, head], cwd=path)
    # Capture tracked edits after recipe patching and before compilation.
    # Restrict the final recheck to these paths to exclude generated files.
    if paths is None:
        files = git(["diff", "--name-only", "-z", "--no-renames", "--ignore-submodules=all", base], cwd=path)
        paths = [s for s in files.split("\0") if s]
    change = ""
    if paths:
        diff = subprocess.run(["git", "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv",
                               "--binary", "--full-index", "--no-renames", "--ignore-submodules=all",
                               base, "--", *paths], cwd=path, capture_output=True)
        require(not diff.returncode, f"{name}: cannot read patch exit={diff.returncode}")
        change = hashlib.sha256(diff.stdout).hexdigest()
    return dict(head=head, paths=paths, digest=change)


def checkpoint(directory, package, root, phase):
    source = directory / (package + ".base")
    base = read(source)
    entry = base["package"]
    file = directory / (package + ".patch")
    patch = {}
    if phase == "finish" and (entry.get("source_patch") or file.exists()):
        patch = read(file)
        require(set(patch) == {e["name"] for e in entries(entry) if "repo" in e},
                f"{package}: incomplete patch evidence")
    for item in entries(entry):
        name = item["name"]
        row = base["receipts"][name]
        check_receipt(item, row)
        if "repo" not in item:
            continue
        path = root / item.get("subdir", "")
        if phase == "patch":
            patch[name] = patch_state(path, name, row)
            continue
        expected = patch.get(name, dict(head=row["head"], paths=[], digest=""))
        actual = patch_state(path, name, row, expected["paths"])
        require(expected == actual, f"{name}: patch mismatch base={row['head']} "
                f"expected={expected['head']}/{expected['digest']} observed={actual['head']}/{actual['digest']}")
        if item.get("submodules"):
            require(submodules(path, git, update=False) == row["submodules"], f"{name}: gitlink mismatch")
    if phase == "patch":
        write_once(file, patch)
    else:
        write_once(directory / (package + ".done"), dict(
            receipt_sha256=hashlib.sha256(source.read_bytes()).hexdigest(), patch=patch))


def collect(args, pin):
    receipts, heads, changes = {}, {}, {}
    for package in pin["order"]:
        path = args.evidence_dir / (package + ".base")
        base = read(path)
        done = read(args.evidence_dir / (package + ".done"))
        require(done["receipt_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest(),
                f"{package}: checkout evidence changed after verification")
        require(base["identity"] == identity(args, pin) and base["package"] == pin["packages"][package],
                f"{package}: wrong run, architecture or source pin")
        if base["package"].get("source_patch"):
            require(done["patch"] == read(args.evidence_dir / (package + ".patch"))
                    and package in done["patch"], f"{package}: missing or changed patch checkpoint")
        for entry in entries(base["package"]):
            name = entry["name"]
            row = base["receipts"][name]
            check_receipt(entry, row)
            receipts[name] = row
            patch = done["patch"].get(name)
            if patch and (patch["digest"] or patch["head"] != row["head"]):
                require(patch["digest"] and SHA.fullmatch(patch["head"]), f"{name}: missing patch proof")
                heads[name] = patch["head"]
                changes[name] = patch["digest"]
    return dict(source_receipts=receipts, source_arch=args.arch, source_stamp=args.stamp,
                resolution_id=pin["resolution_id"], patched_heads=heads, committed_patch_sha256=changes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("patch", "finish"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("package")
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    try:
        checkpoint(args.directory, args.package, args.root, args.phase)
    except (ManifestError, OSError, ValueError, KeyError) as exc:
        print(f"ERROR: {args.package} {args.phase} {exc}", file=sys.stderr)
        sys.exit(getattr(exc, "code", 1))
