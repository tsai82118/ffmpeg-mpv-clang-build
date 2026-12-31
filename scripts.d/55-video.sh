#!/usr/bin/env bash
set -euo pipefail
source "$SCRIPT_DIR/cross-build.sh"

check_win32_threads() {
    local header="$1"
    if ! grep -Eq '^#define[[:space:]]+CONFIG_MULTITHREAD[[:space:]]+1$' "$header" ||
            ! grep -Eq '^#define[[:space:]]+HAVE_PTHREAD_H[[:space:]]+0$' "$header"; then
        echo "$PKG_NAME must use its Windows thread implementation with multithreading enabled" >&2
        return 1
    fi
    echo "[threads] $PKG_NAME uses native Win32 synchronization"
}

case "$PKG_NAME" in
    x264)
        # MinGW FFmpeg uses 16-byte stack alignment. Match both the C bitcode
        # and NASM assumptions, including x264's optional wider stack probes.
        sed -i -e 's/-mpreferred-stack-boundary=6/-mpreferred-stack-boundary=4/g' \
            -e 's/-mstack-alignment=64/-mstack-alignment=16/g' \
            -e 's/^\([[:space:]]*stack_alignment=\)64$/\116/' "$SRC_DIR/configure"
        record_source_patch
        cd "$BUILD_DIR"
        # PREALLOC_END writes several typed pointers via uint8_t **.
        # Pointer TBAA can otherwise leave the original offsets in those fields.
        CFLAGS=-fno-strict-aliasing CC="$TARGET_ARCH-clang" AR="$TARGET_ARCH-ar" RANLIB="$TARGET_ARCH-ranlib" \
            "$SRC_DIR/configure" --host="$TARGET_ARCH" --cross-prefix="$TARGET_ARCH-" \
            --prefix="$PREFIX" --enable-static --disable-cli --bit-depth=all --chroma-format=all
        grep -Eq '^#define STACK_ALIGNMENT 16$' config.h
        grep -Eq '^#define HAVE_WIN32THREAD 1$' config.h
        grep -Eq '(^|[[:space:]])-DSTACK_ALIGNMENT=16([[:space:]]|$)' config.mak
        make -j "$JOBS"
        make install
        ;;
    x265)
        # Without a tag CMake attempts a separate fetch and may omit x265.pc.
        fetch_pinned_tag
        SRC_DIR="$SRC_DIR/source"
        # Upstream merges the 8, 10 and 12-bit static archives. Use LLVM ar for bitcode.
        cross_cmake -DENABLE_MULTILIB=ON -DENABLE_CLI=OFF -DENABLE_SHARED=OFF \
            -DMULTILIB_ARCHIVER="$(command -v "$TARGET_ARCH-ar")" \
            -DMULTILIB_CMAKE_ARGS="-DCMAKE_TOOLCHAIN_FILE=$CMAKE_TOOLCHAIN_FILE"
        "$TARGET_ARCH-pkg-config" --exists x265
        ;;
    svt-av1) cross_cmake -DBUILD_APPS=OFF -DSVT_AV1_LTO=OFF ;;
    aom)
        # FindThreads sees the fallback winpthreads archive in our sysroot.
        # Select the SRWLOCK / CONDITION_VARIABLE branch of aom_pthread.h.
        sed -i '/^set(HAVE_PTHREAD_H /c\set(HAVE_PTHREAD_H 0)' \
            "$SRC_DIR/cmake/aom_configure.cmake"
        record_source_patch
        cross_configure -DENABLE_DOCS=OFF -DENABLE_EXAMPLES=OFF -DENABLE_TESTS=OFF -DENABLE_TOOLS=OFF
        check_win32_threads "$BUILD_DIR/config/aom_config.h"
        cmake --build "$BUILD_DIR" -j "$JOBS"
        cmake --install "$BUILD_DIR"
        ;;
    vpx)
        # VP9 is an input to the mandatory synthetic PGO decode workload.
        # Both configure passes probe pthread.h. Leave the other feature
        # probes intact and avoid adding -lpthread to the static .pc file.
        sed -i 's/check_header pthread\.h /false /' \
            "$SRC_DIR/configure" "$SRC_DIR/build/make/configure.sh"
        # The native SRWLOCK trylock uses EBUSY without including its CRT header
        # on some releases. Leave revisions that already include it untouched.
        thread_header="$SRC_DIR/vpx_util/vpx_pthread.h"
        if grep -qw EBUSY "$thread_header" && ! grep -Eq '^#include[[:space:]]+<errno\.h>' "$thread_header"; then
            sed -i '/^#if defined(_WIN32) && !HAVE_PTHREAD_H$/a #include <errno.h>' "$thread_header"
            grep -q '^#include <errno.h>' "$thread_header"
        fi
        record_source_patch
        cd "$BUILD_DIR"
        CONF=1 CROSS="$TARGET_ARCH-" CC="$TARGET_ARCH-clang" CXX="$TARGET_ARCH-clang++" \
            "$SRC_DIR/configure" --target=x86_64-win64-gcc --prefix="$PREFIX" --as=nasm \
            --enable-static --disable-shared --enable-vp9-highbitdepth --disable-examples \
            --disable-tools --disable-docs --disable-unit-tests --disable-libyuv
        check_win32_threads "$BUILD_DIR/vpx_config.h"
        # The archive still holds LLVM bitcode. Only strip final PE binaries.
        make -j "$JOBS" HAVE_GNU_STRIP=no
        make HAVE_GNU_STRIP=no install
        ;;
    dav1d) cross_meson -Denable_tools=false -Denable_tests=false -Denable_docs=false ;;
    rav1e) cross_cargo --no-default-features --features capi,asm,threading ;;
    vvenc) cross_cmake -DVVENC_LIBRARY_ONLY=ON -DVVENC_WARNINGS_AS_WERROR=OFF ;;
    vvdec)
        cross_cmake -DVVDEC_LIBRARY_ONLY=ON -DVVDEC_WARNINGS_AS_WERROR=OFF
        install -m 644 "$SRC_DIR/ffmpeg-integration/data/patch/v9-libvvdec.patch" "$WORK_DIR/vvdec.patch"
        ;;
    oapv)
        cross_cmake -DOAPV_BUILD_SHARED_LIB=OFF -DOAPV_BUILD_APPS=OFF -DENABLE_TESTS=OFF
        ;;
    xeve|xevd)
        # Their default install target unconditionally pulls in the DLLs and CLI.
        cross_configure -DSET_PROF=MAIN
        cmake --build "$BUILD_DIR" -j "$JOBS" --target "$PKG_NAME"
        install -m 644 "$BUILD_DIR/src_main/lib$PKG_NAME.a" "$PREFIX/lib/"
        install -m 644 "$SRC_DIR"/inc/*.h "$BUILD_DIR/${PKG_NAME}_exports.h" "$PREFIX/include/"
        static_pc "$PKG_NAME" "${PKG_REF#v}" "-l$PKG_NAME" "-D${PKG_NAME^^}_STATIC_DEFINE"
        ;;
    svt-jpeg-xs)
        # Cross compiler probes can reject a combined list of ISA options. Keep the
        # features local to the upstream dispatch objects, including on baseline.
        for dir in "$SRC_DIR"/Source/Lib/{Encoder,Decoder}/ASM_*; do
            case "${dir##*/}" in
                ASM_AVX512) features="-mavx512f -mavx512bw -mavx512cd -mavx512dq -mavx512vl -mpopcnt -mbmi2" ;;
                ASM_AVX2) features="-mavx2 -mbmi2 -mpopcnt" ;;
                ASM_SSE4_1) features="-msse4.1" ;;
                *) continue ;;
            esac
            sed -i "1i add_compile_options($features)" "$dir/CMakeLists.txt"
        done
        record_source_patch
        cross_cmake -DBUILD_APPS=OFF -DJPEGXS_LTO=OFF
        ;;
    kvazaar)
        cross_cmake -DBUILD_TESTS=OFF -DBUILD_KVAZAAR_BINARY=OFF
        echo 'Cflags.private: -DKVZ_STATIC_LIB' >> "$PREFIX/lib/pkgconfig/kvazaar.pc"
        ;;
    openh264) cross_meson -Dtests=disabled ;;
    lcevcdec)
        cross_cmake "-DCMAKE_C_FLAGS=-include errno.h" "-DCMAKE_CXX_FLAGS=-include errno.h -include cstdlib" -DVN_SDK_EXECUTABLES=OFF -DVN_SDK_SAMPLE_SOURCE=OFF -DVN_STRIP_RELEASE=OFF
        ;;
    *) echo "Unexpected package: $PKG_NAME" >&2; exit 2 ;;
esac
