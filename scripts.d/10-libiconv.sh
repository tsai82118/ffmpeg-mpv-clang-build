#!/usr/bin/env bash
set -euo pipefail

cd "$BUILD_DIR"
CONF=1 \
    CC="${TARGET_ARCH}-clang" \
    AR="${TARGET_ARCH}-ar" \
    RANLIB="${TARGET_ARCH}-ranlib" \
    NM="${TARGET_ARCH}-nm" \
    STRIP="${TARGET_ARCH}-strip" \
    WINDRES="${TARGET_ARCH}-windres" \
    "$SRC_DIR/configure" \
    --host="$TARGET_ARCH" \
    --prefix="$PREFIX" \
    --disable-shared \
    --enable-static \
    --enable-extra-encodings \
    --disable-nls

make -j "$JOBS"
make install
rm -f "$PREFIX"/lib/libiconv.la "$PREFIX"/lib/libcharset.la
rm -f "$PREFIX"/bin/iconv.exe
