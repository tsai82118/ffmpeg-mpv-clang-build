#!/usr/bin/env bash
set -euo pipefail
source "$SCRIPT_DIR/cross-build.sh"

case "$PKG_NAME" in
    yaml-cpp) cross_cmake -DYAML_CPP_BUILD_TESTS=OFF -DYAML_CPP_BUILD_TOOLS=OFF -DYAML_CPP_BUILD_CONTRIB=OFF ;;
    pystring) cross_cmake ;;
    minizip-ng)
        cross_cmake -DMZ_PPMD=OFF -DMZ_COMPAT=OFF -DMZ_BZIP2=OFF -DMZ_LZMA=OFF -DMZ_ZSTD=OFF \
            -DMZ_LIBBSD=OFF -DMZ_FETCH_LIBS=OFF -DMZ_OPENSSL=OFF -DMZ_ICONV=OFF
        ;;
    imath) cross_cmake -DIMATH_BUILD_TESTS=OFF -DIMATH_BUILD_EXAMPLES=OFF ;;
    opencolorio)
        # MinGW libc++ takes a wide character pointer, not a wstring overload.
        sed -i 's/Platform::filenameToUTF(filepath), mode/Platform::filenameToUTF(filepath).c_str(), mode/' \
            "$SRC_DIR/src/OpenColorIO/transforms/FileTransform.cpp"
        record_source_patch
        cross_cmake -DOCIO_BUILD_APPS=OFF -DOCIO_BUILD_TESTS=OFF -DOCIO_BUILD_GPU_TESTS=OFF \
            -DOCIO_BUILD_PYTHON=OFF -DOCIO_INSTALL_EXT_PACKAGES=NONE -DOCIO_USE_SSE2=ON
        cat >> "$PREFIX/lib/pkgconfig/OpenColorIO.pc" <<'PC'
Requires.private: yaml-cpp Imath expat minizip-ng
Libs.private: -lpystring -lgdi32 -lbcrypt
Cflags.private: -DOpenColorIO_SKIP_IMPORTS
PC
        ;;
    whisper)
        cross_cmake -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_EXAMPLES=OFF \
            -DWHISPER_BUILD_SERVER=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF \
            -DGGML_AVX=OFF -DGGML_AVX2=OFF -DGGML_FMA=OFF -DGGML_F16C=OFF \
            -DGGML_AVX512=OFF -DGGML_CPU_ALL_VARIANTS=OFF
        for lib in ggml ggml-base ggml-cpu; do
            if [[ -s "$PREFIX/lib/$lib.a" ]]; then ln -sfn "$lib.a" "$PREFIX/lib/lib$lib.a"; fi
        done
        echo 'Libs.private: -lggml-cpu' >> "$PREFIX/lib/pkgconfig/whisper.pc"
        ;;
    *) echo "Unexpected package: $PKG_NAME" >&2; exit 2 ;;
esac
