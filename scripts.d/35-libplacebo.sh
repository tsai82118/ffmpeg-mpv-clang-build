#!/usr/bin/env bash
set -euo pipefail

meson setup "$BUILD_DIR" "$SRC_DIR" \
    --cross-file "$MESON_CROSS_FILE" \
    --prefix="$PREFIX" \
    --buildtype=release \
    --default-library=static \
    --prefer-static \
    -Dvulkan=enabled \
    -Dvk-proc-addr=enabled \
    -Dvulkan-registry="$PREFIX/share/vulkan/registry/vk.xml" \
    -Dshaderc=enabled \
    -Dglslang=disabled \
    -Dlcms=enabled \
    -Dxxhash=disabled \
    -Dd3d11=enabled \
    -Dopengl=enabled \
    -Ddemos=false \
    -Dtests=false \
    -Dbench=false \
    -Dfuzz=false

ninja -C "$BUILD_DIR" -j "$JOBS"
ninja -C "$BUILD_DIR" install

python3 - "$PREFIX/lib/pkgconfig/libplacebo.pc" <<'PY_PC'
from pathlib import Path
import sys

pc = Path(sys.argv[1])
txt = pc.read_text(encoding="utf-8", errors="replace")
txt = txt.replace("-lstdc++", "-lc++ -lc++abi")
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
    txt = "\n".join(lines) + "\n"
pc.write_text(txt, encoding="utf-8", newline="\n")
PY_PC
