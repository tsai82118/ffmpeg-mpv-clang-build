"""Build Windows nonfree packages locally in WSL2. Never upload build outputs."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.request import urlopen

import manifest_tool
import pgo_release
from target_policy import PGO_PACKAGES

ROOT = Path(__file__).resolve().parents[1]
REPO = "tsai82118/ffmpeg-mpv-clang-build"
PRODUCTS = ("ffmpeg", "mpv", "both")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def compose(path, channel, product):
    if product not in PRODUCTS:
        raise ValueError("Invalid local product")
    data = load(ROOT / "packages/manifest.json")
    extra = load(ROOT / "packages/nonfree.json")
    pkgs = data["packages"]
    if pkgs.keys() & extra.keys() or not all(p.get("nonfree_only") is True for p in extra.values()):
        raise ValueError("Local dependencies must be isolated from the public manifest")
    pkgs.update(extra)
    order = data["profiles"]["full"]
    index = order.index("ffmpeg")
    if product == "ffmpeg":
        del order[index + 1:]
    order[index:index] = extra
    pkgs["ffmpeg"]["full_depends"].extend(extra)
    save(path, data)
    return manifest_tool.validate_manifest(path, profile="full", license_mode="nonfree",
                                           channel=channel, repo_root=ROOT)[2]


def download(path):
    url = f"https://github.com/{REPO}/releases/download/pgo-latest/{path.name}"
    remaining = (512 if path.suffix == ".profdata" else 2) * 1024**2
    with urlopen(url, timeout=90) as response, path.open("xb") as dest:
        while chunk := response.read(1024**2):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError(f"Oversize PGO asset {path.name}")
            dest.write(chunk)


def profiles(mode, directory, lock, pins):
    def unavailable(reason):
        if mode == "required":
            raise ValueError(f"PGO required: {reason}")
        print(f"ThinLTO without target PGO ({reason})", flush=True)
        return False

    if mode == "off":
        return unavailable("disabled")
    directory.mkdir()
    metadata = directory / "pgo-metadata.json"
    try:
        download(metadata)
    except HTTPError as exc:
        if exc.code != 404:
            raise
        return unavailable("pgo-latest metadata not published")
    version, digest = lock["clang_version"], lock["image_digest"]
    decision = pgo_release.decide_pgo(mode="auto", prev_metadata=metadata,
                                      clang_version=version, toolchain_digest=digest)
    if decision["should_pgo"]:
        return unavailable(decision["reason"])
    commits = load(metadata)["upstream_commits"]
    for name in PGO_PACKAGES:
        if name == "mpv" and name not in pins:
            continue
        if commits[name] != pins[name]["commit"]:
            return unavailable(f"source differs for {name}")
    sums = directory / "SHA256SUMS-pgo.txt"
    download(sums)
    for arch in pgo_release.VALID_ARCHES:
        download(directory / f"pgo-clang-{arch}.profdata")
    pgo_release.verify_pgo_manifest(stage_dir=directory, sums_file=sums, metadata_file=metadata,
                                    repo=REPO, expected_clang_ver=version,
                                    expected_toolchain_digest=digest)
    print("Verified both pgo-latest profiles", flush=True)
    return True


def inside(args, lock):
    manifest = Path("/out/local-manifest.json")
    pinned = Path("/out/pinned.json")
    compose(manifest, args.channel, args.product)
    options = ["--manifest", str(manifest), "--license", "nonfree", "--profile", "full",
               "--channel", args.channel]
    subprocess.run([sys.executable, "-B", str(ROOT / "scripts/manifest_tool.py"),
                    "resolve-commits", *options, "--repo-root", str(ROOT), "--out", str(pinned)],
                   check=True)
    profile_dir = Path("/work/profiles")
    use = profiles(args.pgo, profile_dir, lock, load(pinned)["packages"])
    save(Path("/out/plan.json"), dict(product=args.product, channel=args.channel, arch=args.arch,
                                      image=lock["image_digest"], repo_sha=args.inside,
                                      pgo_metadata=load(profile_dir / "pgo-metadata.json") if use else None))
    if args.check:
        print("Source and PGO preflight complete. No compilation requested.")
        return
    cmd = ["bash", str(ROOT / "scripts/build-engine.sh"), *options, "--arch", args.arch,
           "--local-product", args.product, "--pinned-manifest", str(pinned),
           "--toolchain-digest", lock["image_digest"], "--repo-sha", args.inside, "--require-smoke"]
    if use:
        cmd.extend(["--pgo-dir", str(profile_dir)])
    os.execvp(cmd[0], cmd)


def docker_args(args, image, total_mib, cpus, sha, out):
    # Leave memory for WSL and cap the number of workers visible to auto-tuning.
    budget = total_mib - 2048
    if budget < 6144:
        raise ValueError("Allocate at least 8 GiB to Docker/WSL before building")
    workers = min(cpus, max(1, budget // 2048), 8)
    cache = f"fm-nonfree-{args.arch}-{image.split(':')[-1][:16]}"
    cmd = ["docker", "run", "--rm", "--init", "--pull=missing", "--cpus", str(workers),
           "--memory", f"{budget}m", "--memory-swap", f"{budget + 2048}m",
           "-v", "/work", "-v", f"{out}:/out", "-v", f"{cache}:/cache",
           "-e", "CCACHE_DIR=/cache/ccache", "-e", "SCCACHE_DIR=/cache/sccache",
           "-e", "CARGO_HOME=/cache/cargo", "-e", f"HOST_UID={os.getuid()}",
           "-e", f"HOST_GID={os.getgid()}"]
    for name in ("scripts", "scripts.d", "packages", "licenses", "toolchain.lock.json"):
        cmd.extend(["-v", f"{ROOT / name}:/src/{name}:ro"])
    cmd.extend([image, "python3", "-Bu", "/src/scripts/local_nonfree.py", "--inside", sha,
                "--channel", args.channel, "--arch", args.arch, "--product", args.product,
                "--pgo", args.pgo])
    if args.check:
        cmd.append("--check")
    return cmd


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", choices=("stable", "nightly", "daily"), default="stable")
    parser.add_argument("--product", choices=PRODUCTS, default="both")
    parser.add_argument("--arch", choices=pgo_release.VALID_ARCHES, default="x86-64")
    parser.add_argument("--pgo", choices=("auto", "required", "off"), default="auto")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Validate local inputs only")
    group.add_argument("--check", action="store_true", help="Check image, upstream pins and PGO only")
    parser.add_argument("--inside", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.getenv("GITHUB_ACTIONS"):
        parser.error("nonfree is local only")
    if args.channel == "daily":
        args.channel = "nightly"
    lock = load(ROOT / "toolchain.lock.json")
    image = lock["image_repo"] + "@" + lock["image_digest"]
    if not re.fullmatch(r"ghcr\.io/" + re.escape(REPO) + r"/toolchain@sha256:[a-f0-9]{64}", image):
        parser.error("Expected the project's locked M0 image")
    if args.inside:
        if ROOT != Path("/src") or not manifest_tool.GIT_SHA_RE.fullmatch(args.inside):
            parser.error("Invalid container invocation")
        return inside(args, lock)
    with tempfile.TemporaryDirectory() as tmp:
        stages = compose(Path(tmp) / "manifest.json", args.channel, args.product)
    print(f"Local use only. Do not redistribute.\n{image}\n{args.channel} {args.arch} "
          f"{args.product} ({len(stages)} stages) PGO={args.pgo}", flush=True)
    if args.dry_run:
        return
    sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    info = subprocess.check_output(["docker", "info", "--format", "{{.MemTotal}} {{.NCPU}}"],
                                   text=True).split()
    parent = ROOT / "out/nonfree" / args.channel / args.arch
    parent.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix=args.product + "-", dir=parent))
    print(f"Local output: {out}", flush=True)
    subprocess.run(docker_args(args, image, int(info[0]) // 1024**2, int(info[1]), sha, out), check=True)
    if not args.check:
        print(f"Verified local packages in {out}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, manifest_tool.ManifestError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Nonfree build stopped: {exc}")
