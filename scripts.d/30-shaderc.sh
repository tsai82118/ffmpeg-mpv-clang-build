#!/usr/bin/env bash
set -euo pipefail

(
    cd "$SRC_DIR"
    synced=0
    for attempt in 1 2 3; do
        if python3 ./utils/git-sync-deps; then
            synced=1
            break
        fi
        echo "WARNING: shaderc git-sync-deps attempt ${attempt}/3 failed; retrying..." >&2
        sleep $((attempt * 3))
    done
    if [[ "$synced" -ne 1 ]]; then
        echo "ERROR: shaderc utils/git-sync-deps failed after 3 attempts." >&2
        exit 1
    fi
)

# Build a Linux shader compiler from shaderc's pinned DEPS. The Windows
# shaderc libraries cannot serve as executables during cross-compilation.
if [[ "$PROFILE" == full ]]; then
    host="$BUILD_DIR/glslang-host"
    # CMake reads the exported MinGW toolchain even with explicit host compilers.
    env -u CMAKE_TOOLCHAIN_FILE -u PKG_CONFIG_LIBDIR cmake -S "$SRC_DIR/third_party/glslang" -B "$host" -G Ninja \
        -DCMAKE_C_COMPILER="$HOST_CC" -DCMAKE_CXX_COMPILER="$HOST_CXX" \
        -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_FLAGS_RELEASE="-O1 -DNDEBUG" \
        -DENABLE_OPT=OFF -DENABLE_GLSLANG_BINARIES=ON -DGLSLANG_TESTS=OFF
    env -u CMAKE_TOOLCHAIN_FILE cmake --build "$host" --target glslang-standalone --parallel "$((JOBS < 2 ? JOBS : 2))"
    "$host/StandAlone/glslang" --version
    install -Dm755 "$host/StandAlone/glslang" "$WORK_DIR/bin/glslang"
    cp -a "$SRC_DIR/third_party/spirv-headers/include/spirv" "$PREFIX/include/"
fi

cmake -S "$SRC_DIR" -B "$BUILD_DIR" -G Ninja \
    -DCMAKE_TOOLCHAIN_FILE="$CMAKE_TOOLCHAIN_FILE" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DBUILD_SHARED_LIBS=OFF \
    -DSHADERC_SKIP_TESTS=ON \
    -DSHADERC_SKIP_EXAMPLES=ON \
    -DSHADERC_SKIP_COPYRIGHT_CHECK=ON \
    -DENABLE_EXCEPTIONS=ON \
    -DENABLE_GLSLANG_BINARIES=OFF \
    -DSPIRV_SKIP_EXECUTABLES=ON \
    -DSPIRV_TOOLS_BUILD_STATIC=ON \
    -DSPIRV_WERROR=OFF

ninja -C "$BUILD_DIR" -j "$JOBS"

STAGE_DIR="$BUILD_DIR/stage"
rm -rf "$STAGE_DIR"
DESTDIR="$STAGE_DIR" ninja -C "$BUILD_DIR" install

rm -rf "${STAGE_DIR}${PREFIX}/bin"
rm -f "${STAGE_DIR}${PREFIX}"/lib/*.dll.a
rm -f "${STAGE_DIR}${PREFIX}/lib/pkgconfig/SPIRV-Tools-shared.pc"
cp -a "${STAGE_DIR}${PREFIX}/." "$PREFIX/"
rm -rf "$STAGE_DIR"

if [[ -f "$BUILD_DIR/libshaderc_util/libshaderc_util.a" ]]; then
    cp -f "$BUILD_DIR/libshaderc_util/libshaderc_util.a" "$PREFIX/lib/libshaderc_util.a"
fi

python3 - "$PREFIX/lib/pkgconfig" <<'PY_PC'
from pathlib import Path
import sys

pc_dir = Path(sys.argv[1])
for name in ("shaderc_combined.pc", "shaderc_static.pc"):
    pc = pc_dir / name
    if not pc.is_file():
        continue
    txt = pc.read_text(encoding="utf-8", errors="replace")
    txt = txt.replace("-lstdc++", "-lc++ -lc++abi")
    if "-lc++" not in txt:
        txt = txt.rstrip() + "\nLibs.private: -lc++ -lc++abi\n"
    pc.write_text(txt, encoding="utf-8", newline="\n")
PY_PC

if [[ -f "$PREFIX/lib/pkgconfig/shaderc_combined.pc" ]]; then
    cp -f "$PREFIX/lib/pkgconfig/shaderc_combined.pc" "$PREFIX/lib/pkgconfig/shaderc.pc"
fi
