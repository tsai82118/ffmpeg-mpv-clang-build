#!/usr/bin/env bash
set -euo pipefail

# Vulkan-Headers >= 1.4.370 removed VK_KHR_PORTABILITY_SUBSET_EXTENSION_NAME.
# Align older FFmpeg stable tags (e.g. n9.1) with upstream commit 8538c6528448
# (backported as d6350137979f on release/9.1) only when the installed Vulkan
# headers omit the macro and hwcontext_vulkan.c still references it.
python3 - "$SRC_DIR/libavutil/hwcontext_vulkan.c" "$PREFIX/include/vulkan" <<'PY_FFMPEG_VK_COMPAT'
from pathlib import Path
import re
import sys

src_file = Path(sys.argv[1])
vk_inc = Path(sys.argv[2])
if not src_file.is_file():
    sys.exit(0)

macro_defined = False
for hdr_name in ("vulkan_beta.h", "vulkan_core.h"):
    hdr = vk_inc / hdr_name
    if hdr.is_file():
        hdr_txt = hdr.read_text(encoding="utf-8", errors="replace")
        if re.search(r"(?m)^\s*#\s*define\s+VK_KHR_PORTABILITY_SUBSET_EXTENSION_NAME\b", hdr_txt):
            macro_defined = True
            break

if macro_defined:
    sys.exit(0)

text = src_file.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
updated, count = re.subn(
    r"(\{\s*)VK_KHR_PORTABILITY_SUBSET_EXTENSION_NAME(\s*,\s*FF_VK_EXT_PORTABILITY_SUBSET\b)",
    r'\1"VK_KHR_portability_subset"\2',
    text,
)
if count > 0 and updated != text:
    src_file.write_text(updated, encoding="utf-8", newline="\n")
    print(f"[ffmpeg] Applied Vulkan-Headers >= 1.4.370 portability subset compat ({count} site) in {src_file}")
PY_FFMPEG_VK_COMPAT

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
