#!/usr/bin/env bash
set -euo pipefail
source "$SCRIPT_DIR/cross-build.sh"

case "$PKG_NAME" in
    openssl)
        cd "$BUILD_DIR"
        CC="$TARGET_ARCH-clang" AR="$TARGET_ARCH-ar" RANLIB="$TARGET_ARCH-ranlib" \
            RC="$TARGET_ARCH-windres" perl "$SRC_DIR/Configure" mingw64 \
            --prefix="$PREFIX" --libdir=lib no-shared no-tests no-apps no-module \
            no-docs no-engine no-dso
        make -j "$JOBS" build_libs
        make install_dev
        ;;
    libzimg) CXXFLAGS="-include exception" cross_autotools ;;
    libsoxr) cross_cmake -DWITH_OPENMP=OFF -DBUILD_EXAMPLES=OFF -DBUILD_TESTS=OFF ;;
    brotli) cross_cmake -DBROTLI_DISABLE_TESTS=ON ;;
    highway) cross_cmake -DHWY_ENABLE_TESTS=OFF -DHWY_ENABLE_EXAMPLES=OFF -DHWY_ENABLE_CONTRIB=OFF ;;
    libjxl)
        cross_cmake -DJPEGXL_ENABLE_TOOLS=OFF -DJPEGXL_ENABLE_JNI=OFF \
            -DJPEGXL_ENABLE_SJPEG=OFF -DJPEGXL_ENABLE_SKCMS=OFF -DJPEGXL_ENABLE_EXAMPLES=OFF \
            -DJPEGXL_ENABLE_BENCHMARK=OFF -DJPEGXL_ENABLE_DOXYGEN=OFF -DJPEGXL_ENABLE_MANPAGES=OFF \
            -DJPEGXL_ENABLE_OPENEXR=OFF -DJPEGXL_FORCE_SYSTEM_LCMS2=ON \
            -DJPEGXL_FORCE_SYSTEM_BROTLI=ON -DJPEGXL_FORCE_SYSTEM_HWY=ON
        ;;
    libpng) cross_cmake -DPNG_SHARED=OFF -DPNG_STATIC=ON -DPNG_TESTS=OFF -DPNG_TOOLS=OFF ;;
    libopenjpeg)
        cross_cmake -DBUILD_CODEC=OFF -DBUILD_TESTING=OFF
        sed -i 's/-l-lpthread/-lpthread/g' "$PREFIX/lib/pkgconfig/libopenjp2.pc"
        ;;
    libaribcaption) cross_cmake -DARIBCC_USE_DIRECTWRITE=ON ;;
    libaribb24) cross_autotools ;;
    *) echo "Unexpected package: $PKG_NAME" >&2; exit 2 ;;
esac
