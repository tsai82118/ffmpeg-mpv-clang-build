#!/usr/bin/env bash
set -euo pipefail

cmake -S "$SRC_DIR" -B "$BUILD_DIR" -G Ninja \
    -DCMAKE_TOOLCHAIN_FILE="$CMAKE_TOOLCHAIN_FILE" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DBUILD_SHARED_LIBS=OFF \
    -DZLIB_BUILD_SHARED=OFF \
    -DZLIB_BUILD_STATIC=ON \
    -DZLIB_BUILD_TESTING=OFF \
    -DZLIB_BUILD_EXAMPLES=OFF

ninja -C "$BUILD_DIR" -j "$JOBS"
ninja -C "$BUILD_DIR" install

rm -f "$PREFIX"/lib/libz.dll.a "$PREFIX"/lib/libzlib*.dll.a "$PREFIX"/bin/*zlib*.dll "$PREFIX"/bin/libz*.dll
if [[ ! -f "$PREFIX/lib/libz.a" ]]; then
    for cand in "$PREFIX/lib/libzs.a" "$PREFIX/lib/libzlibstatic.a"; do
        if [[ -f "$cand" ]]; then
            mv -f "$cand" "$PREFIX/lib/libz.a"
            break
        fi
    done
fi
if [[ ! -f "$PREFIX/lib/libz.a" ]]; then
    echo "ERROR: libz.a was not installed into $PREFIX/lib" >&2
    exit 1
fi

python3 - "$PREFIX/lib/pkgconfig/zlib.pc" "$PREFIX" <<'PY_PC'
from pathlib import Path
import re, sys

pc = Path(sys.argv[1])
prefix = sys.argv[2]
if pc.is_file():
    txt = pc.read_text(encoding="utf-8", errors="replace")
    txt = re.sub(r"(?m)^Libs:\s*.*$", "Libs: -L${libdir} -lz", txt)
    pc.write_text(txt, encoding="utf-8", newline="\n")
else:
    pc.parent.mkdir(parents=True, exist_ok=True)
    pc.write_text(
        f"prefix={prefix}\n"
        "exec_prefix=${prefix}\n"
        "libdir=${exec_prefix}/lib\n"
        "includedir=${prefix}/include\n\n"
        "Name: zlib\n"
        "Description: zlib compression library\n"
        "Version: 1.4\n"
        "Libs: -L${libdir} -lz\n"
        "Cflags: -I${includedir}\n",
        encoding="utf-8",
        newline="\n",
    )
PY_PC
