#!/usr/bin/env bash
set -euo pipefail

meson setup "$BUILD_DIR" "$SRC_DIR" \
    --cross-file "$MESON_CROSS_FILE" \
    --prefix="$PREFIX" \
    --buildtype=release \
    --default-library=static \
    --prefer-static \
    -Dfreetype=enabled \
    -Dgdi=enabled \
    -Ddirectwrite=enabled \
    -Dglib=disabled \
    -Dgobject=disabled \
    -Dcairo=disabled \
    -Dicu=disabled \
    -Dgraphite2=disabled \
    -Dtests=disabled \
    -Ddocs=disabled \
    -Dbenchmark=disabled \
    -Dutilities=disabled

ninja -C "$BUILD_DIR" -j "$JOBS"
ninja -C "$BUILD_DIR" install

python3 - "$PREFIX/lib/pkgconfig/harfbuzz.pc" <<'PY_PC'
from pathlib import Path
import sys

pc = Path(sys.argv[1])
txt = pc.read_text(encoding="utf-8", errors="replace")
if "-lc++" not in txt:
    lines = []
    saw = False
    for ln in txt.splitlines():
        if ln.startswith("Libs.private:"):
            ln = ln.rstrip() + " -lc++ -lc++abi"
            saw = True
        lines.append(ln)
    if not saw:
        lines.append("Libs.private: -lc++ -lc++abi")
    pc.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
PY_PC
