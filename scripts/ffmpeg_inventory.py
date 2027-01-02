"""Capture actual FFmpeg registries and compare matching Windows GPL builds."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile


TABLES = "encoders decoders filters protocols demuxers muxers devices hwaccels bsfs formats".split()
REQUIRED = {
    "encoders": "libwebp libwebp_anim libtheora libxvid libxavs2 libastcenc libopencore_amrnb libvo_amrwbenc libgsm libgsm_ms h264_mf h264_vaapi hap "
                "apv_vulkan ffv1_vulkan prores_ks_vulkan",
    "decoders": "libdavs2 libuavs3d libastcenc libopencore_amrnb libopencore_amrwb libgsm libgsm_ms h264_cuvid libzvbi_teletextdec",
    "demuxers": "dvdvideo dash imf libopenmpt libmodplug libgme",
    "muxers": "webp",
    "devices": "openal",
    "filters": "rubberband drawtext bs2b sofalizer scale_vaapi iccdetect iccgen "
               "avgblur_vulkan blackdetect_vulkan blend_vulkan bwdif_vulkan chromaber_vulkan color_vulkan "
               "flip_vulkan fruc_vulkan gblur_vulkan hflip_vulkan interlace_vulkan nlmeans_vulkan overlay_vulkan "
               "scale_vulkan scdet_vulkan transpose_vulkan v360_vulkan vflip_vulkan xfade_vulkan",
    "protocols": "bluray sftp srt http https libcurl",
    "hwaccels": "vaapi",
}


def names(table, text):
    result = set()
    for line in text.splitlines():
        fields = line.split()
        if table in ("protocols", "hwaccels", "bsfs"):
            if len(fields) == 1 and re.fullmatch(r"[\w+-]+", fields[0]):
                result.add(fields[0])
        elif len(fields) >= 2 and fields[1] != "=":
            pattern = {"encoders": r"[VAS][A-Z.]{5}", "decoders": r"[VAS][A-Z.]{5}",
                       "filters": r"[A-Z.]{2,4}"}.get(table, r"[DE.]{1,2}")
            if re.fullmatch(pattern, fields[0]):
                result.update(fields[1].split(","))
    if not result:
        raise ValueError(f"No {table} parsed")
    return sorted(result)


def capture(run):
    result = {}
    for table in [*TABLES, "buildconf", "version"]:
        proc = run("ffmpeg.exe", ["-hide_banner", "-" + table])
        if proc.returncode or not proc.stdout.strip():
            raise RuntimeError(f"Unable to read {table}: {proc.stderr[-400:]}")
        if table == "version":
            result[table] = proc.stdout.splitlines()[0]
        elif table == "buildconf":
            result[table] = sorted({line.strip() for line in proc.stdout.splitlines()
                                    if line.strip().startswith("--")})
        else:
            result[table] = names(table, proc.stdout)
    if "--enable-gpl" not in result["buildconf"] or "--enable-nonfree" in result["buildconf"]:
        raise ValueError("Expected a GPL build without --enable-nonfree")
    return result


def missing(registry):
    return {table: sorted(diff) for table, wanted in REQUIRED.items()
            if (diff := set(wanted.split()) - set(registry[table]))}


def compare(base, candidate):
    matched = all(base[k] == candidate[k] and base[k] for k in ("commit", "arch", "license"))
    delta = {}
    for table in [*TABLES, "buildconf"]:
        old, new = (set(doc["registry"][table]) for doc in (base, candidate))
        delta[table] = dict(added=sorted(new - old), removed=sorted(old - new))
    return dict(matched=bool(matched), delta=delta)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Trusted local Windows GPL ZIP")
    parser.add_argument("output", type=Path)
    parser.add_argument("--against", type=Path, help="Previously captured inventory JSON")
    parser.add_argument("--require-suite", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(args.archive) as z:
        report_path, = [name for name in z.namelist() if name.split("/")[-1] == "build-report.json"]
        root = report_path[:-len("build-report.json")]
        report = json.loads(z.read(report_path))
        revisions = json.loads(z.read(root + "revisions.json"))
        sha = report["FFmpegCommit"]
        if (report["License"] != "gpl" or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", sha)
                or sha != revisions["ffmpeg_commit"]):
            raise ValueError("Expected GPL metadata with matching FFmpeg revision")
        exe = Path(tmp) / "ffmpeg.exe"
        exe.write_bytes(z.read(root + exe.name))
        digest = hashlib.sha256(exe.read_bytes()).hexdigest()
        if digest != report["SHA256"][exe.name].lower():
            raise ValueError("Executable digest mismatch")

        def run(name, argv):
            return subprocess.run([str(exe), *argv], cwd=tmp, encoding="utf-8", errors="replace",
                                  capture_output=True, timeout=60, stdin=subprocess.DEVNULL)

        data = dict(commit=sha, arch=report["GccArch"].removeprefix("clang-"), license="gpl",
                    image=report["ToolchainDigest"], sha256=digest, registry=capture(run))
        data["missing"] = missing(data["registry"])
        if args.against:
            data["comparison"] = compare(json.loads(args.against.read_bytes()), data)
        args.output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(data["arch"], sha, data["missing"])
        if args.require_suite:
            if data["missing"]:
                raise SystemExit("Required registrations missing")
            if args.against:
                comp = data["comparison"]
                if not comp["matched"] or any(comp["delta"][t]["removed"] for t in TABLES):
                    raise SystemExit("Unmatched inputs or registry regression, review comparison")


if __name__ == "__main__":
    main()
