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
    libpng)
        cross_cmake -DPNG_SHARED=OFF -DPNG_STATIC=ON -DPNG_TESTS=OFF -DPNG_TOOLS=OFF \
            -DZLIB_ROOT="$PREFIX" -DZLIB_INCLUDE_DIR:PATH="$PREFIX/include" \
            -DZLIB_LIBRARY_RELEASE:FILEPATH="$PREFIX/lib/libz.a"
        grep -Fxq "ZLIB_INCLUDE_DIR:PATH=$PREFIX/include" "$BUILD_DIR/CMakeCache.txt"
        grep -Fxq "ZLIB_LIBRARY_RELEASE:FILEPATH=$PREFIX/lib/libz.a" "$BUILD_DIR/CMakeCache.txt"
        "$TARGET_ARCH-clang" -I"$PREFIX/include" -fsyntax-only -x c - <<'C'
#include <zlib.h>
#include <png.h>
#if !defined(ZLIBNG_VERSION) || !PNG_ZLIB_VERNUM || PNG_ZLIB_VERNUM != ZLIB_VERNUM
#error libpng must use the target zlib-ng compatibility header
#endif
C
        ;;
    libopenjpeg)
        cross_cmake -DBUILD_CODEC=OFF -DBUILD_TESTING=OFF
        sed -i 's/-l-lpthread/-lpthread/g' "$PREFIX/lib/pkgconfig/libopenjp2.pc"
        ;;
    libaribcaption)
        # Its private C implementation and C++ decoder share names with
        # libcrypto, but use a different context layout. Rename both sides.
        private="-DMD5_Init=aribcc_MD5_Init -DMD5_Update=aribcc_MD5_Update -DMD5_Final=aribcc_MD5_Final"
        cross_cmake -DARIBCC_USE_DIRECTWRITE=ON \
            "-DCMAKE_C_FLAGS=$private" "-DCMAKE_CXX_FLAGS=$private"
        "$TARGET_ARCH-nm" -g "$PREFIX/lib/libaribcaption.a" > "$BUILD_DIR/symbols.txt"
        if grep -Eq '[[:space:]]MD5_(Init|Update|Final)$' "$BUILD_DIR/symbols.txt"; then
            echo "libaribcaption still refers to unprefixed MD5 symbols" >&2
            exit 1
        fi
        ;;
    libaribb24) cross_autotools ;;
    *) echo "Unexpected package: $PKG_NAME" >&2; exit 2 ;;
esac
