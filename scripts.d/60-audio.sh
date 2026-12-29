#!/usr/bin/env bash
set -euo pipefail
source "$SCRIPT_DIR/cross-build.sh"

case "$PKG_NAME" in
    liblc3) cross_meson -Dtools=false -Dpython=false ;;
    twolame) MAKE_SUBDIRS=libtwolame cross_autotools --disable-sndfile ;;
    shine) cross_autotools ;;
    speex) cross_autotools --disable-binaries --disable-examples ;;
    codec2)
        # The upstream project cross-builds generate_codebook with a native compiler.
        export -n CMAKE_TOOLCHAIN_FILE
        cross_configure
        cmake --build "$BUILD_DIR" --target codec2 -j "$JOBS"
        cmake --install "$BUILD_DIR/src"
        ;;
    ilbc) cross_cmake ;;
    opus) cross_cmake -DOPUS_BUILD_PROGRAMS=OFF -DOPUS_BUILD_TESTING=OFF ;;
    libogg|vorbis) cross_cmake ;;
    lame) cross_autotools --disable-frontend --disable-decoder --disable-gtktest ;;
    *) echo "Unexpected package: $PKG_NAME" >&2; exit 2 ;;
esac
