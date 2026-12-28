#!/usr/bin/env bash
set -euo pipefail

cd "$BUILD_DIR"

LICENSE_FLAGS=(--enable-gpl --enable-version3)
if [[ "$LICENSE" == "nonfree" ]]; then
    LICENSE_FLAGS+=(--enable-nonfree)
fi

if ! "$SRC_DIR/configure" \
    --prefix="$PREFIX" \
    --arch=x86_64 \
    --target-os=mingw32 \
    --cross-prefix="${TARGET_ARCH}-" \
    --pkg-config="${TARGET_ARCH}-pkg-config" \
    --pkg-config-flags="--static" \
    --cc="${TARGET_ARCH}-clang" \
    --cxx="${TARGET_ARCH}-clang++" \
    --ar="${TARGET_ARCH}-ar" \
    --ranlib="${TARGET_ARCH}-ranlib" \
    --nm="${TARGET_ARCH}-nm" \
    --strip="${TARGET_ARCH}-strip" \
    --windres="${TARGET_ARCH}-windres" \
    "${LICENSE_FLAGS[@]}" \
    --enable-static \
    --disable-shared \
    --enable-lto=thin \
    --enable-zlib \
    --enable-iconv \
    --enable-schannel \
    --enable-libass \
    --enable-libfreetype \
    --enable-libfribidi \
    --enable-libharfbuzz \
    --enable-libplacebo \
    --enable-vulkan \
    --enable-d3d11va \
    --enable-d3d12va \
    --enable-dxva2 \
    --enable-nvenc \
    --enable-nvdec \
    --enable-cuda-llvm \
    --enable-sdl2 \
    --enable-ffmpeg \
    --enable-ffprobe \
    --enable-ffplay \
    --disable-doc \
    --disable-debug \
    --disable-opencl \
    --disable-libxcb \
    --disable-xlib \
    --disable-vaapi \
    --disable-vdpau \
    --disable-sndio \
    --disable-alsa \
    --disable-bzlib \
    --disable-lzma \
    --extra-cflags="-I${PREFIX}/include" \
    --extra-cxxflags="-I${PREFIX}/include" \
    --extra-ldflags="-L${PREFIX}/lib -Wl,--guard-cf" \
    --extra-libs="-lc++ -lc++abi -lwinpthread"; then
    echo "--- [ffmpeg configure failed] Tail of ffbuild/config.log ---" >&2
    tail -n 120 ffbuild/config.log >&2 || true
    exit 1
fi

make -j "$JOBS"
make install

cp -f ffbuild/config.mak "$WORK_DIR/ffmpeg-config.mak"
mkdir -p "$STAGE_FFMPEG"
for exe in ffmpeg.exe ffprobe.exe ffplay.exe; do
    if [[ ! -s "$PREFIX/bin/$exe" ]]; then
        echo "ERROR: Missing built FFmpeg executable: $PREFIX/bin/$exe" >&2
        exit 1
    fi
    cp -f "$PREFIX/bin/$exe" "$STAGE_FFMPEG/$exe"
done
