#!/usr/bin/env python3
"""Pair two verified Windows FFmpeg builds on the same machine and synthetic input."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import tempfile
import zipfile

# Keep I/O, pixel format and input frames fixed. Every decoder reads the reference encode.
CODECS = {
    "h264": ("libx264", "h264", "-preset medium -crf 23"),
    "hevc": ("libx265", "hevc", "-preset fast -crf 26 -x265-params pools=2:frame-threads=2:log-level=error"),
    "av1": ("libsvtav1", "libdav1d", "-preset 10 -crf 32"),
    "vp9": ("libvpx-vp9", "vp9", "-deadline realtime -cpu-used 6 -b:v 0 -crf 32"),
}
SOURCE = "testsrc2=size=1280x720:rate=30,noise=alls=6:allf=t+u:all_seed=137"
RAW = "-f rawvideo -video_size 1280x720 -pixel_format yuv420p -framerate 30 -i input.yuv".split()


def extract(archive, directory):
    directory.mkdir()
    with zipfile.ZipFile(archive) as src:
        report = json.loads(src.read("build-report.json"))
        rev = json.loads(src.read("revisions.json"))
        if not (report["RuntimeVerified"] and report["Package"] == "ffmpeg"
                and report["License"] == "gpl" and report["Profile"] == "full"):
            raise ValueError("Expected verified GPL full FFmpeg")
        binary = directory / "ffmpeg.exe"
        with src.open("ffmpeg.exe") as infile, binary.open("wb") as outfile:
            shutil.copyfileobj(infile, outfile)
        with binary.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != report["SHA256"]["ffmpeg.exe"].lower():
                raise ValueError("Executable does not match verification report")
    return binary, report, rev


def parse_run(stdout, stderr, frames):
    counts = re.findall(r"^frame=(\d+)\s*$", stdout, re.M)
    times = re.findall(r"\brtime=([\d.]+)s", stderr)
    if not (counts and int(counts[-1]) == frames and "progress=end" in stdout
            and len(times) == 1 and float(times[0]) > 0):
        raise ValueError(f"Incomplete benchmark, expected {frames} frames\n{stdout[-350:]}\n{stderr[-500:]}")
    return float(times[0])


def run(binary, cwd, args, frames):
    command = ([] if os.name == "nt" else ["wine"]) + [
        str(binary), "-hide_banner", "-nostdin", "-nostats", "-y", "-xerror", "-benchmark",
        "-progress", "pipe:1", "-filter_threads", "1", *args,
    ]
    proc = subprocess.run(command, cwd=cwd, capture_output=True, timeout=300, text=True, errors="replace")
    if proc.returncode:
        raise RuntimeError(f"{command} exited {proc.returncode}\n{proc.stderr[-1600:]}")
    return parse_run(proc.stdout, proc.stderr, frames), proc.stdout


def compare(binaries, cwd, name, args, frames, pairs):
    # Alternate reference-first and candidate-first. Report all paired measurements.
    samples = []
    for i in range(pairs):
        row = [0.0, 0.0]
        for j in ((0, 1) if i % 2 == 0 else (1, 0)):
            row[j], _ = run(binaries[j], cwd, args, frames)
        samples.append(row)
    result = {"case": name, "frames": frames, "seconds": samples,
              "fps": [round(frames / statistics.median(col), 2) for col in zip(*samples)],
              "speedup_pct": round(100 * (statistics.median(a / b for a, b in samples) - 1), 2)}
    print("[lto-bench]", json.dumps(result), flush=True)


def benchmark(binaries, cwd, frames, pairs, loops):
    run(binaries[0], cwd, ["-f", "lavfi", "-i", SOURCE, "-frames:v", str(frames), "-threads:v", "1",
                           "-c:v", "rawvideo", "-pix_fmt", "yuv420p", "-f", "rawvideo", "input.yuv"], frames)
    for codec, (encoder, decoder, options) in CODECS.items():
        encode = [*RAW, "-c:v", encoder, "-threads:v", "2", *options.split()]
        decode = ["-threads:v", "2", "-c:v", decoder, "-i", "ref.mkv", "-map", "0:v:0"]
        # Warm up both encoders and check both decoders on the same reference bitstream.
        hashes, sizes = [], []
        for j, binary in enumerate(binaries):
            _, progress = run(binary, cwd, [*encode, ("ref.mkv", "test.mkv")[j]], frames)
            sizes.append(int(re.findall(r"^total_size=(\d+)", progress, re.M)[-1]))
            _, output = run(binary, cwd, [*decode, "-f", "hash", "-hash", "sha256", "pipe:1"], frames)
            hashes.append(re.search(r"SHA256=([0-9a-f]{64})", output).group(1))
        if hashes[0] != hashes[1]:
            raise ValueError(f"{codec} reference decode mismatch")
        run(binaries[0], cwd, ["-threads:v", "2", "-c:v", decoder, "-i", "test.mkv", "-f", "null", "-"], frames)
        print("[lto-check]", codec, hashes[0], "bytes", *sizes, flush=True)
        compare(binaries, cwd, codec + "-encode", [*encode, "-f", "null", "-"], frames, pairs)
        read = ["-stream_loop", str(loops - 1), *decode, "-fps_mode", "passthrough", "-f", "null", "-"]
        compare(binaries, cwd, codec + "-decode", read, frames * loops, pairs)


def lto_mode(report):
    """Read current reports and archived runs from the selective LTO experiment."""
    if "LtoMode" in report:
        return report["LtoMode"]
    tier = report["FullLtoTier"]
    return "thin" if tier == "off" else f"tier-{tier}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--frames", type=int, default=120)
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--loops", type=int, default=6)
    args = parser.parse_args()
    if min(args.frames, args.pairs, args.loops) < 1:
        parser.error("frames, pairs and loops must be positive")
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        a, ref, pin = extract(args.reference, cwd / "a")
        b, test, other = extract(args.candidate, cwd / "b")
        if (lto_mode(ref), ref["OptimizationProfile"]) != ("thin", "default"):
            raise ValueError("Expected plain ThinLTO reference")
        if ref["GccArch"] != test["GccArch"] or any(pin[k] != other[k] for k in (
                "upstream_commits", "repo_sha", "manifest_sha256", "channel", "toolchain_digest")):
            raise ValueError("Reference and candidate inputs differ")
        print("[lto-input]", test["GccArch"], lto_mode(test), test["OptimizationProfile"],
              ref["SHA256"]["ffmpeg.exe"], test["SHA256"]["ffmpeg.exe"], flush=True)
        if os.name != "nt":
            (cwd / "wine").mkdir()
            os.environ.update(WINEPREFIX=str(cwd / "wine"), WINEARCH="win64", WINEDEBUG="-all",
                              WINEDLLOVERRIDES="mscoree,mshtml=;winemenubuilder.exe=d")
            subprocess.run(["wineserver", "-p"], check=True)
            subprocess.run(["wineboot", "-i"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=True, timeout=120)
        try:
            benchmark((a, b), cwd, args.frames, args.pairs, args.loops)
        finally:
            if os.name != "nt":
                subprocess.run(["wineserver", "-k"], check=False)
                subprocess.run(["wineserver", "-w"], check=False)


if __name__ == "__main__":
    main()
