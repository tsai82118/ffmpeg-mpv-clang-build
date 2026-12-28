#!/usr/bin/env bash
set -euo pipefail

meson setup "$BUILD_DIR" "$SRC_DIR" \
    --cross-file "$MESON_CROSS_FILE" \
    --prefix="$PREFIX" \
    --buildtype=release \
    --default-library=static \
    --prefer-static \
    -Ddocs=false \
    -Dbin=false \
    -Dtests=false

ninja -C "$BUILD_DIR" -j "$JOBS"
ninja -C "$BUILD_DIR" install

python3 - "$PREFIX/lib/pkgconfig/fribidi.pc" <<'PY_PC'
from pathlib import Path
import sys

pc = Path(sys.argv[1])
txt = pc.read_text(encoding="utf-8", errors="replace")
if "-DFRIBIDI_LIB_STATIC" not in txt:
    lines = []
    for ln in txt.splitlines():
        if ln.startswith("Cflags:"):
            ln = ln.rstrip() + " -DFRIBIDI_LIB_STATIC"
        lines.append(ln)
    pc.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
PY_PC
