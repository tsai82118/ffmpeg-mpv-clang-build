#!/usr/bin/env bash
set -euo pipefail

VER_FULL="$(python3 - "$SRC_DIR/CMakeLists.txt" <<'PY_VER'
from pathlib import Path
import re, sys

txt = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")
parts = {}
for key in ("major", "minor", "patch"):
    m = re.search(rf"set\(spirv-cross-abi-{key}\s+(\d+)\)", txt)
    parts[key] = m.group(1) if m else "0"
print(f"{parts['major']}.{parts['minor']}.{parts['patch']}")
PY_VER
)"

cmake -S "$SRC_DIR" -B "$BUILD_DIR" -G Ninja \
    -DCMAKE_TOOLCHAIN_FILE="$CMAKE_TOOLCHAIN_FILE" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DSPIRV_CROSS_SHARED=OFF \
    -DSPIRV_CROSS_STATIC=ON \
    -DSPIRV_CROSS_CLI=OFF \
    -DSPIRV_CROSS_ENABLE_TESTS=OFF \
    -DSPIRV_CROSS_FORCE_PIC=ON \
    -DSPIRV_CROSS_ENABLE_CPP=OFF

ninja -C "$BUILD_DIR" -j "$JOBS"
ninja -C "$BUILD_DIR" install

mkdir -p "$PREFIX/lib/pkgconfig"
cat > "$PREFIX/lib/pkgconfig/spirv-cross-c-shared.pc" <<PC_EOF
prefix=${PREFIX}
exec_prefix=\${prefix}
libdir=\${prefix}/lib
sharedlibdir=\${prefix}/lib
includedir=\${prefix}/include/spirv_cross

Name: spirv-cross-c-shared
Description: C API for SPIRV-Cross (static archive wrapper)
Version: ${VER_FULL}

Requires:
Libs: -L\${libdir} -lspirv-cross-c -lspirv-cross-glsl -lspirv-cross-hlsl -lspirv-cross-reflect -lspirv-cross-msl -lspirv-cross-util -lspirv-cross-core -lc++ -lc++abi
Cflags: -I\${includedir}
PC_EOF
