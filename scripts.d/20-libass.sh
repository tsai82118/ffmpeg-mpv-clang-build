#!/usr/bin/env bash
set -euo pipefail

meson setup "$BUILD_DIR" "$SRC_DIR" \
    --cross-file "$MESON_CROSS_FILE" \
    --prefix="$PREFIX" \
    --buildtype=release \
    --default-library=static \
    --prefer-static \
    -Ddirectwrite=enabled \
    -Dfontconfig=disabled \
    -Dlibunibreak=enabled \
    -Dasm=enabled \
    -Dtest=disabled \
    -Dcompare=disabled \
    -Dprofile=disabled \
    -Dfuzz=disabled \
    -Dcheckasm=disabled

ninja -C "$BUILD_DIR" -j "$JOBS"
ninja -C "$BUILD_DIR" install
