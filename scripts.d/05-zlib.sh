#!/usr/bin/env bash
set -euo pipefail

# zlib-ng disables IPO for runtime dispatch. The cross wrapper must agree.
export LTO=0 CCACHE_DISABLE=1
python3 -B "$SCRIPT_DIR/zlib_provider.py" clean "$PREFIX" "$BUILD_DIR"
cmake -S "$SRC_DIR" -B "$BUILD_DIR" -G Ninja \
    -DCMAKE_TOOLCHAIN_FILE="$CMAKE_TOOLCHAIN_FILE" \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" -DCMAKE_INSTALL_LIBDIR=lib \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
    -DBUILD_SHARED_LIBS:BOOL=OFF -DZLIB_COMPAT=ON \
    -DWITH_NATIVE_INSTRUCTIONS=OFF -DWITH_RUNTIME_CPU_DETECTION=ON \
    -DWITH_CRC32_CHORBA=ON -DBUILD_TESTING=OFF -DWITH_GTEST=OFF
ninja -C "$BUILD_DIR" -j "$JOBS" install

for f in lib/libz.a include/zlib.h include/zconf.h lib/pkgconfig/zlib.pc; do
    test -s "$PREFIX/$f"
done
python3 -B "$SCRIPT_DIR/zlib_provider.py" installed "$PREFIX" "$BUILD_DIR" \
    "$TARGET_ARCH-pkg-config" "$SRC_DIR" "$SOURCE_EVIDENCE/zlib.base"
