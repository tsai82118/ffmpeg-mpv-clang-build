#!/usr/bin/env bash
set -euo pipefail

meson setup "$BUILD_DIR" "$SRC_DIR" \
    --cross-file "$MESON_CROSS_FILE" \
    --prefix="$PREFIX" \
    --buildtype=release \
    --default-library=static \
    --prefer-static \
    -Dzlib=system \
    -Dbzip2=disabled \
    -Dpng=disabled \
    -Dbrotli=disabled \
    -Dharfbuzz=disabled \
    -Dtests=disabled

ninja -C "$BUILD_DIR" -j "$JOBS"
ninja -C "$BUILD_DIR" install
