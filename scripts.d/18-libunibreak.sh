#!/usr/bin/env bash
set -euo pipefail

(
    cd "$SRC_DIR"
    env -u CC -u CXX -u CFLAGS -u CXXFLAGS -u LDFLAGS autoreconf -fi
)

cd "$BUILD_DIR"
CONF=1 \
    CC="${TARGET_ARCH}-clang" \
    AR="${TARGET_ARCH}-ar" \
    RANLIB="${TARGET_ARCH}-ranlib" \
    NM="${TARGET_ARCH}-nm" \
    STRIP="${TARGET_ARCH}-strip" \
    "$SRC_DIR/configure" \
    --host="$TARGET_ARCH" \
    --prefix="$PREFIX" \
    --disable-shared \
    --enable-static

make -j "$JOBS"
make install
rm -f "$PREFIX"/lib/libunibreak.la
