#!/usr/bin/env bash
set -euo pipefail
source "$SCRIPT_DIR/cross-build.sh"

case "$PKG_NAME" in
    gmp) ABI=64 CC_FOR_BUILD="$HOST_CC" cross_autotools --disable-assembly ;;
    curl)
        cross_cmake -DBUILD_CURL_EXE=OFF -DBUILD_EXAMPLES=OFF -DBUILD_LIBCURL_DOCS=OFF \
            -DBUILD_MISC_DOCS=OFF -DCURL_USE_OPENSSL=ON -DCURL_USE_SCHANNEL=OFF \
            -DCURL_USE_LIBPSL=ON -DCURL_USE_LIBSSH2=OFF -DUSE_LIBIDN2=OFF \
            -DCURL_CA_NATIVE=ON -DCURL_WINDOWS_SSPI=ON -DUSE_WIN32_IDN=ON \
            -DUSE_NGHTTP2=ON -DUSE_NGTCP2=ON -DCURL_BROTLI=ON -DCURL_ZSTD=ON \
            -DCMAKE_C_FLAGS="-DNGHTTP2_STATICLIB -DNGHTTP3_STATICLIB -DNGTCP2_STATICLIB -DPSL_STATIC"
        grep -qx '#define CURL_CA_NATIVE 1' "$BUILD_DIR/lib/curl_config.h"
        # Exercise the actual MinGW static closure, without contacting any server.
        read -ra curl_flags <<< "$("$TARGET_ARCH-pkg-config" --static --cflags --libs libcurl)"
        "$TARGET_ARCH-clang" "$SCRIPT_DIR/check-curl.c" "${curl_flags[@]}" -o "$BUILD_DIR/check-curl.exe"
        # /work belongs to the runner. Wine requires an existing prefix owned
        # by its own UID. The engine removes this private tree with the stage.
        (
            WINEPREFIX="$(mktemp -d "$BUILD_DIR/curl-wine.XXXXXXXX")"
            export WINEPREFIX WINEARCH=win64 WINEDEBUG=-all
            wine "$BUILD_DIR/check-curl.exe"
            timeout 60s wineserver -w
        )
        ;;
    dlfcn) cross_cmake -DBUILD_TESTS=OFF ;;
    ladspa) install -m 644 "$SRC_DIR/src/ladspa.h" "$PREFIX/include/" ;;
    frei0r) install -m 644 "$SRC_DIR/include/frei0r.h" "$PREFIX/include/" ;;
    opencl-headers) cross_cmake -DOPENCL_HEADERS_BUILD_TESTING=OFF ;;
    opencl-icd)
        # Dispatch to installed drivers at runtime without importing OpenCL.dll.
        cross_cmake -DOPENCL_ICD_LOADER_BUILD_SHARED_LIBS=OFF -DENABLE_OPENCL_LAYERS=OFF \
            -DOPENCL_ICD_LOADER_HEADERS_DIR="$PREFIX/include" -DOPENCL_ICD_LOADER_BUILD_TESTING=OFF
        if [[ -f "$PREFIX/lib/OpenCL.a" ]]; then mv "$PREFIX/lib/OpenCL.a" "$PREFIX/lib/libOpenCL.a"; fi
        static_pc OpenCL 3.0 "-lOpenCL -lcfgmgr32 -lsetupapi -lole32 -ladvapi32"
        ;;
    libvidstab) cross_cmake -DUSE_OMP=OFF -DBUILD_TESTING=OFF ;;
    libqrencode) cross_cmake -DWITH_TOOLS=OFF -DWITH_TESTS=OFF ;;
    libquirc)
        cd "$BUILD_DIR"
        "$TARGET_ARCH-clang" -c "$SRC_DIR"/lib/*.c
        "$TARGET_ARCH-ar" rcs "$PREFIX/lib/libquirc.a" ./*.o
        install -m 644 "$SRC_DIR/lib/quirc.h" "$PREFIX/include/"
        ;;
    chromaprint)
        cross_cmake -DBUILD_TESTS=OFF -DBUILD_TOOLS=OFF -DFFT_LIB=kissfft -DKISSFFT_SOURCE_DIR="$SRC_DIR/kissfft"
        echo 'Cflags.private: -DCHROMAPRINT_NODLL' >> "$PREFIX/lib/pkgconfig/libchromaprint.pc"
        ;;
    librist)
        cross_meson -Dtest=false -Dbuilt_tools=false -Dhave_mingw_pthreads=true \
            -Dbuiltin_lz4=true -Dbuiltin_cjson=true -Duse_mbedtls=false
        ;;
    libzmq)
        cross_cmake -DBUILD_SHARED=OFF -DBUILD_STATIC=ON -DBUILD_TESTS=OFF \
            "-DCMAKE_CXX_FLAGS=-include new" -DZMQ_HAVE_IPC=OFF -DZMQ_WIN32_WINNT=0x0A00 -DWITH_DOCS=OFF -DENABLE_DRAFTS=OFF -DWITH_LIBSODIUM=OFF
        sed -i '/^Libs.private:/s/$/ -lws2_32 -liphlpapi -ladvapi32/; /^Cflags:/s/$/ -DZMQ_STATIC/' "$PREFIX/lib/pkgconfig/libzmq.pc"
        ;;
    librabbitmq)
        cross_cmake -DBUILD_SHARED_LIBS=OFF -DBUILD_STATIC_LIBS=ON -DBUILD_EXAMPLES=OFF \
            -DBUILD_TOOLS=OFF -DBUILD_TESTS=OFF -DBUILD_API_DOCS=OFF -DENABLE_SSL_SUPPORT=ON
        ;;
    libcaca)
        CPPFLAGS=-DCACA_STATIC ac_cv_func_sprintf_s=yes ac_cv_func_vsnprintf_s=yes MAKE_DIR=caca MAKE_SUBDIRS=. cross_autotools --disable-doc --disable-cxx --disable-imlib2 \
            --disable-python --disable-ruby --disable-java --disable-csharp --disable-gl \
            --disable-x11 --disable-ncurses --disable-slang --disable-plugins
        echo 'Cflags.private: -DCACA_STATIC' >> "$PREFIX/lib/pkgconfig/caca.pc"
        ;;
    libcdio|libcdio-paranoia)
        cross_autotools --disable-cxx --disable-example-progs --disable-cddb --disable-rpath \
            --disable-vcd-info --disable-cd-info --disable-cd-drive --disable-cd-read \
            --disable-iso-info --disable-iso-read --disable-cd-paranoia
        ;;
    libflite)
        cd "$SRC_DIR"
        CC="$TARGET_ARCH-clang" AR="$TARGET_ARCH-ar" RANLIB="$TARGET_ARCH-ranlib" \
            ./configure --host="$TARGET_ARCH" --prefix="$PREFIX" --with-audio=none
        # Flite's mingw configure branch hardcodes the 32-bit GNU tools.
        sed -i "s/i386-mingw32-/$TARGET_ARCH-/g;s/ -shared / /g" config/config
        sed -i 's/^BUILD_DIRS = include src lang doc$/BUILD_DIRS = include src lang/' Makefile
        # MinGW UCRT already supplies C99 snprintf. The MSVC fallback has external
        # inline linkage in C and leaves an undefined c99_snprintf at link time.
        sed -i '/^#ifdef _WIN32$/{N;s/#ifdef _WIN32\n#define snprintf c99_snprintf/#if defined(_WIN32) \&\& !defined(__MINGW32__)\n#define snprintf c99_snprintf/;P;D;}' include/cst_file.h
        record_source_patch
        make -j "$JOBS" HOST_ONLY_DIRS=
        install -D -m 644 -t "$PREFIX/include/flite" include/*.h
        install -m 644 build/*/lib/*.a "$PREFIX/lib/"
        ;;
    lv2|zix|serd|sord|sratom|lilv)
        cross_meson -Dauto_features=disabled -Ddocs=disabled -Dtests=disabled
        ;;
    *) echo "Unexpected package: $PKG_NAME" >&2; exit 2 ;;
esac
