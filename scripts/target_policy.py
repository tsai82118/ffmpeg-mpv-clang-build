#!/usr/bin/env python3
"""One target optimization policy for both full GPL Windows builds."""

import argparse
from pathlib import Path


# LLD's MinGW driver passes these through to the ThinLTO importer.
THINLTO_IMPORT_FLAGS = (
    "--mllvm=-import-instr-limit=40",
    "--mllvm=-import-hot-multiplier=50",
    "--mllvm=-import-cold-multiplier=0.0",
)

# Only actual manifest stages have their own upstream revision.
PGO_PACKAGES = (
    "svt-av1", "aom", "vpx", "x265", "x264", "libjxl", "opus", "libass",
    "libzimg", "libsoxr", "vmaf", "libplacebo",
    "dav1d", "harfbuzz", "freetype", "lame", "libwebp", "ffmpeg", "mpv",
)
FFMPEG_COMPONENTS = ("libavfilter", "libavcodec", "libswscale", "libswresample")


def pgo_stages(path: Path, ffmpeg_only: bool = False) -> str:
    stages = {row.split("\t")[0] for row in path.read_text(encoding="utf-8").splitlines()}
    packages = tuple(name for name in PGO_PACKAGES if not (ffmpeg_only and name == "mpv"))
    missing = set(packages) - stages
    if missing:
        raise ValueError(f"Missing required PGO stages: {sorted(missing)}")
    return ",".join(packages)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--import-flags", action="store_true")
    mode.add_argument("--pgo-stages", type=Path)
    parser.add_argument("--ffmpeg-only", action="store_true")
    args = parser.parse_args()
    print(" ".join(THINLTO_IMPORT_FLAGS) if args.import_flags else pgo_stages(args.pgo_stages, args.ffmpeg_only))
