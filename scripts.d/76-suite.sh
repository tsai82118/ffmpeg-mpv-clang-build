#!/usr/bin/env bash
set -euo pipefail
source "$SCRIPT_DIR/cross-build.sh"

case "$PKG_NAME" in
    bzip2)
        cd "$BUILD_DIR"
        "$TARGET_ARCH-clang" -I"$SRC_DIR" -c "$SRC_DIR"/{blocksort,huffman,crctable,randtable,compress,decompress,bzlib}.c
        "$TARGET_ARCH-ar" rcs "$PREFIX/lib/libbz2.a" ./*.o
        install -m644 "$SRC_DIR/bzlib.h" "$PREFIX/include/"
        ;;
    xz-utils)
        cross_cmake -DXZ_TOOLS=OFF -DXZ_DOC=OFF -DXZ_NLS=OFF
        ;;
    libzstd)
        SRC_DIR="$SRC_DIR/build/cmake" cross_cmake -DZSTD_BUILD_SHARED=OFF -DZSTD_BUILD_PROGRAMS=OFF
        ;;
    nghttp2|nghttp3|ngtcp2)
        cross_cmake -DENABLE_LIB_ONLY=ON -DENABLE_STATIC_LIB=ON -DBUILD_STATIC_LIBS=ON -DENABLE_SHARED_LIB=OFF \
            -DENABLE_STATIC_CRT=OFF -DENABLE_OPENSSL=ON
        ;;
    publicsuffix)
        install -Dm644 "$SRC_DIR/public_suffix_list.dat" "$PREFIX/share/public_suffix_list.dat"
        ;;
    libpsl)
        cross_meson -Druntime=no -Dtests=false -Dpsl_file="$PREFIX/share/public_suffix_list.dat"
        ;;
    libssh)
        # Keep libssh's internal sha1_init distinct from ZeroMQ's bundled implementation.
        cross_cmake -DCMAKE_C_FLAGS=-Dsha1_init=libssh_internal_sha1_init \
            -DWITH_SERVER=OFF -DWITH_EXAMPLES=OFF -DWITH_GSSAPI=OFF \
            -DWITH_ZLIB=ON -DWITH_SFTP=ON -DWITH_BENCHMARKS=OFF
        # CMake exports these to imported targets but omits them from libssh.pc.
        sed -i -e 's/^Requires.private:.*/Requires.private: libcrypto zlib/' \
            -e '/^Cflags:/s/$/ -DLIBSSH_STATIC/' "$PREFIX/lib/pkgconfig/libssh.pc"
        echo 'Libs.private: -liphlpapi -lws2_32' >> "$PREFIX/lib/pkgconfig/libssh.pc"
        ;;
    srt)
        cross_cmake -DENABLE_SHARED=OFF -DENABLE_STATIC=ON -DENABLE_APPS=OFF \
            -DENABLE_TESTING=OFF -DENABLE_ENCRYPTION=ON -DUSE_ENCLIB=openssl
        ;;
    libwebp)
        cross_cmake -DWEBP_BUILD_ANIM_UTILS=OFF -DWEBP_BUILD_CWEBP=OFF -DWEBP_BUILD_DWEBP=OFF \
            -DWEBP_BUILD_GIF2WEBP=OFF -DWEBP_BUILD_IMG2WEBP=OFF -DWEBP_BUILD_VWEBP=OFF \
            -DWEBP_BUILD_WEBPINFO=OFF -DWEBP_BUILD_WEBPMUX=OFF -DWEBP_BUILD_LIBWEBPMUX=ON \
            -DWEBP_BUILD_EXTRAS=OFF
        ;;
    # The DFSG archive omits the documentation XML. Install headers, libraries and .pc files.
    libtheora)
        # The x86 assembly path faults during the first frame on Win64 (also under Wine).
        MAKE_SUBDIRS=lib cross_autotools --disable-examples --disable-doc --disable-spec --disable-asm
        install -d "$PREFIX/include/theora"
        install -m644 "$SRC_DIR"/include/theora/*.h "$PREFIX/include/theora/"
        ;;
    xvidcore)
        cd "$SRC_DIR/build/generic"
        CONF=1 CC="$TARGET_ARCH-clang" AR="$TARGET_ARCH-ar" RANLIB="$TARGET_ARCH-ranlib" \
            ./configure --host="$TARGET_ARCH" --prefix="$PREFIX"
        make -j"$JOBS" xvidcore.a
        install -m644 =build/xvidcore.a "$PREFIX/lib/libxvidcore.a"
        install -m644 "$SRC_DIR/src/xvid.h" "$PREFIX/include/"
        ;;
    davs2|xavs2)
        if [[ "$PKG_NAME" == xavs2 ]]; then
            # Match the thread pool callback type without casting function pointers.
            sed -i '/^static void \*encoder_aec_encode_one_frame(xavs2_t \*h)/{
                s/(xavs2_t \*h)/(void *opaque)/
                n
                a\    xavs2_t *h = opaque;
            }' "$SRC_DIR/source/encoder/encoder.c"
            record_source_patch
        fi
        cd "$SRC_DIR/build/linux"
        CONF=1 CC="$TARGET_ARCH-clang" CXX="$TARGET_ARCH-clang++" \
            bash configure --host="$TARGET_ARCH" --prefix="$PREFIX" --cross-prefix="$TARGET_ARCH-" \
                --disable-shared --disable-cli
        make -j"$JOBS" install-lib-static
        sed -i '/^Version: /s/\.$/.0/' "$PREFIX/lib/pkgconfig/$PKG_NAME.pc"
        ;;
    uavs3d)
        cross_configure -DCOMPILE_10BIT=ON
        cmake --build "$BUILD_DIR" -j "$JOBS" --target uavs3d
        cmake --install "$BUILD_DIR"
        ;;
    astc)
        isa=SSE2
        if [[ "$GCC_ARCH" == x86-64-v3 ]]; then isa=AVX2; fi
        cross_configure -DASTCENC_ISA_"$isa"=ON -DASTCENC_CLI=OFF -DASTCENC_WERROR=OFF
        cmake --build "$BUILD_DIR" -j "$JOBS"
        install -Dm644 "$SRC_DIR/Source/astcenc.h" "$PREFIX/include/astcenc/astcenc.h"
        install -m644 "$BUILD_DIR"/Source/libastcenc-*-static.a "$PREFIX/lib/libastcenc.a"
        ;;
    opencore-amr|vo-amrwbenc) cross_autotools ;;
    libgsm)
        cd "$BUILD_DIR"
        files=()
        for file in "$SRC_DIR"/src/*.c; do
            [[ "$file" == */toast* ]] || files+=("$file")
        done
        "$TARGET_ARCH-clang" -std=gnu89 -I"$SRC_DIR/inc" -DSASR -DWAV49 -c "${files[@]}"
        "$TARGET_ARCH-ar" rcs "$PREFIX/lib/libgsm.a" ./*.o
        install -Dm644 "$SRC_DIR/inc/gsm.h" "$PREFIX/include/gsm/gsm.h"
        ;;
    libopenmpt)
        cross_autotools --disable-openmpt123 --disable-examples --disable-tests \
            --without-mpg123 --without-vorbisfile --without-sndfile
        ;;
    libmodplug) cross_cmake ;;
    game-music-emu) cross_cmake -DGME_BUILD_SHARED=OFF -DGME_BUILD_STATIC=ON -DGME_BUILD_TESTING=OFF ;;
    libbs2b)
        cd "$BUILD_DIR"
        "$TARGET_ARCH-clang" -I"$SRC_DIR/src" -c "$SRC_DIR/src/bs2b.c"
        "$TARGET_ARCH-ar" rcs "$PREFIX/lib/libbs2b.a" bs2b.o
        install -d "$PREFIX/include/bs2b"
        install -m644 "$SRC_DIR"/src/bs2b*.h "$PREFIX/include/bs2b/"
        static_pc libbs2b 3.1.0 "-lbs2b" "-I$PREFIX/include/bs2b"
        ;;
    libmysofa) cross_cmake -DBUILD_TESTS=OFF -DBUILD_SHARED_LIBS=OFF ;;
    snappy) cross_cmake -DSNAPPY_BUILD_TESTS=OFF -DSNAPPY_BUILD_BENCHMARKS=OFF ;;
    *) exit 2 ;;
esac
