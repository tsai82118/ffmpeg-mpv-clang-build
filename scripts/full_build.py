#!/usr/bin/env python3
"""Check full archives on the builder, then compare their small attestations across runners."""

import argparse
import hashlib
import json
import re
from pathlib import Path
import shutil
import zipfile

from manifest_tool import GIT_SHA_RE, sha256_file
from verify_build import PLAYER_FEATURES, PLAYER_SDK
from release_revisions import check_archives, merge_revisions
from target_policy import PGO_PACKAGES, THINLTO_IMPORT_FLAGS
from ffmpeg_inventory import TABLES, missing

ARCHES = ("x86-64-v3", "x86-64")
PRODUCTS = ("ffmpeg", "mpv")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def archive_name(product, arch, stamp):
    return f"{product}-gpl-win64-clang-{arch}-cfg-{stamp}.zip"


def inspect_build(root, arch, stamp):
    sidecar = root / "revisions.json"
    revisions = json.loads(sidecar.read_bytes())
    check_archives({arch: sidecar})
    result = {}
    checksums = []
    decoders = {}
    for product in PRODUCTS:
        name = archive_name(product, arch, stamp)
        path = root / name
        digest = sha256_file(path)
        checksums.append(f"{digest}  {name}")
        with zipfile.ZipFile(path) as archive:
            report = json.loads(archive.read("build-report.json"))
            for key, expected in {
                "Package": product, "Profile": "full", "License": "gpl",
                "GccArch": f"clang-{arch}", "RuntimeVerified": True,
                "FFmpegCommit": revisions["ffmpeg_commit"],
                "ManifestSha256": revisions["manifest_sha256"],
                "ToolchainDigest": revisions["toolchain_digest"],
                "LtoMode": "thin", "ThinLtoImportFlags": list(THINLTO_IMPORT_FLAGS),
            }.items():
                require(report.get(key) == expected, f"{name}: mismatched {key}")
            for kind in "VA":
                names = report["WineSmoke"]["Decoders"][kind]
                require(isinstance(names, list) and names and names == sorted(set(names)),
                        f"{name}: invalid decoder inventory")
                expected = decoders.setdefault(kind, names)
                require(names == expected, f"{name}: {kind} decoder differences {sorted(set(names) ^ set(expected))}")
            binaries = ("ffmpeg.exe", "ffprobe.exe", "ffplay.exe") if product == "ffmpeg" else ("mpv.exe", "mpv.com")
            if product == "mpv":
                suite = report.get("PlayerSuite") or {}
                dll = suite.get("DLL", "")
                require(re.fullmatch(r"libmpv-[0-9]+\.dll", dll) and
                        PLAYER_FEATURES <= set(suite.get("Features", [])), "missing player suite")
                runtime = report["WineSmoke"]["Mpv"]
                require(all(runtime.get(k) is True for k in ("MuJSPlayback", "LuaAutoProfile", "ClientInitialized")),
                        "missing JavaScript, Lua or libmpv runtime evidence")
                binaries += (dll,)
                require(set(suite["SDK"]) == set(PLAYER_SDK), "incomplete libmpv SDK")
                for rel in PLAYER_SDK:
                    require(hashlib.sha256(archive.read(rel)).hexdigest() == suite["SDK"][rel].lower(),
                            f"altered SDK file: {rel}")
            require(set(report["SHA256"]) == set(binaries), f"{name}: unexpected binary inventory")
            profile = report["OptimizationProfile"]
            require(profile in ("default", "pgo"), f"{name}: training build")
            require(report.get("PgoPackages") == (list(PGO_PACKAGES) if profile == "pgo" else []),
                    f"{name}: incorrect PGO package list")
            require(result.setdefault("optimization", profile) == profile, "cross-product PGO mismatch")
            for binary in binaries:
                with archive.open(binary) as stream:
                    digest_exe = hashlib.file_digest(stream, "sha256").hexdigest()
                require(digest_exe == report["SHA256"][binary].lower(), f"{name}: {binary} changed")
            if product == "ffmpeg":
                require(report["WineSmoke"].get("SmokeTests", {}).get("teletext") == "7 exact DVB Teletext cues",
                        f"{name}: missing Teletext decode proof")
                registry = report["WineSmoke"].get("Registry") or {}
                require(all(registry.get(t) for t in TABLES) and not missing(registry),
                        f"{name}: incomplete FFmpeg registry")
                result["registry"] = {t: registry[t] for t in TABLES}
                for key in ("HasWave3Parity", "HasLibvmaf", "X264BitDepthMultilib"):
                    require(report.get(key) is True, f"{name}: {key} missing")
            else:
                require(report["CuratedShaders"]["GlslCount"] == 25, "incomplete curated pack")
                shaders = sorted(p for p in archive.namelist() if p.endswith(".glsl"))
                require(len(shaders) == 25, "wrong shader count")
                result["shaders"] = {p: hashlib.sha256(archive.read(p)).hexdigest() for p in shaders}
            require(archive.read("LICENSE.txt") == Path("licenses/GPL-3.0.txt").read_bytes(),
                    "archive GPL text differs from canonical copy")
            result[product] = {"filename": name, "sha256": digest, "size": path.stat().st_size}
    require(checksums == (root / "SHA256SUMS.txt").read_text().splitlines(), "inconsistent SHA256SUMS")
    return result


def compare(root, pin, builder, stamp, publish):
    lock = json.loads(Path("toolchain.lock.json").read_bytes())
    require(GIT_SHA_RE.fullmatch(builder), "invalid repository commit")
    require(pin["manifest_sha256"] == sha256_file(Path("packages/manifest.json")), "wrong manifest")
    paths = {arch: root / arch / "revisions.json" for arch in ARCHES}
    merged = merge_revisions(paths, builder=builder, ffmpeg=pin["ffmpeg_commit"], pin=pin, stamp=stamp,
                             digest=lock["image_digest"], manifest_sha256=pin["manifest_sha256"])
    require(merged["profile"] == "full" and merged["channel"] == pin["channel"], "wrong profile or channel")
    require(merged.get("license") == pin["license"] == "gpl", "wrong license")
    for product in PRODUCTS:
        require(merged[product + "_ref"] == pin[product + "_ref"]
                and merged[product + "_commit"] == pin[product + "_commit"], "product metadata mismatch")
    sources = {}
    for key, value in pin["packages"].items():
        sources[key] = value["commit"]
        sources.update({extra["name"]: extra["commit"] for extra in value["extra_repos"]})
    require(sources == merged["upstream_commits"], "build differs from resolved inputs")
    previous = None
    registry = None
    optimization = None
    if publish:
        check_archives(paths)
    for arch, path in paths.items():
        summary = json.loads((path.parent / "summary.json").read_bytes())
        if publish:
            require(summary == inspect_build(path.parent, arch, stamp), "handoff changed")
        require(summary["optimization"] in ("default", "pgo"), "invalid optimization profile")
        require(optimization is None or summary["optimization"] == optimization, "cross-arch PGO mismatch")
        optimization = summary["optimization"]
        require(previous is None or summary["shaders"] == previous, "cross-arch shader mismatch")
        previous = summary["shaders"]
        require(summary.get("registry") and not missing(summary["registry"]), "missing FFmpeg features")
        require(registry is None or registry == summary["registry"], "cross-arch registry mismatch")
        registry = summary["registry"]
        for product in PRODUCTS:
            info = summary[product]
            require(info["filename"] == archive_name(product, arch, stamp) and info["size"] > 0, "wrong archive")
            print(f"{info['sha256']}  {info['filename']}")
    return merged


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--stamp", required=True)
    parser.add_argument("--publish", "--stage-native", action="store_true")
    parser.add_argument("--arch", choices=ARCHES)
    parser.add_argument("--pin", type=Path)
    parser.add_argument("--builder")
    args = parser.parse_args()
    if args.arch:
        result = inspect_build(args.root, args.arch, args.stamp)
        out = args.root / "handoff"
        out.mkdir()
        (out / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
        shutil.copy2(args.root / "revisions.json", out)
        if args.publish:
            for path in [args.root / "SHA256SUMS.txt", *args.root.glob("*.zip")]:
                shutil.copy2(path, out)
    else:
        merged = compare(args.root, json.loads(args.pin.read_bytes()), args.builder, args.stamp, args.publish)
        (args.root / "revisions.json").write_text(json.dumps(merged, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
