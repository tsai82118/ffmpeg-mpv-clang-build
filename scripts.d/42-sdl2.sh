#!/usr/bin/env bash
set -euo pipefail

cmake -S "$SRC_DIR" -B "$BUILD_DIR" -G Ninja \
    -DCMAKE_TOOLCHAIN_FILE="$CMAKE_TOOLCHAIN_FILE" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DSDL_SHARED=OFF \
    -DSDL_STATIC=ON \
    -DSDL_STATIC_PIC=ON \
    -DSDL_TEST=OFF \
    -DSDL_CCACHE=OFF

ninja -C "$BUILD_DIR" -j "$JOBS"
ninja -C "$BUILD_DIR" install

python3 - "$PREFIX/lib/pkgconfig/sdl2.pc" <<'PY_PC'
from pathlib import Path
import re, sys

pc = Path(sys.argv[1])
txt = pc.read_text(encoding="utf-8", errors="replace")
out = []
for ln in txt.splitlines():
    ln = re.sub(r"-Wl,--no-undefined.*", "", ln)
    ln = re.sub(r"\s+-mwindows\b", "", ln)
    ln = re.sub(r"\s+-lSDL2main\b", "", ln)
    ln = re.sub(r"\s+-Dmain=SDL_main\b", "", ln)
    if ln.startswith("Libs:"):
        ln = re.sub(r"\s+-lSDL2\b", "", ln)
        ln = re.sub(r"\s+-L\$\{libdir\}\b", "", ln)
        ln = re.sub(r"^Libs:\s*", "Libs: -L${libdir} -lSDL2 ", ln)
    out.append(ln.rstrip())
pc.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
PY_PC
