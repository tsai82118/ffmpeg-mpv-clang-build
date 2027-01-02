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
    if [[ "$PROFILE" == full ]]; then
        LICENSE_FLAGS+=(--enable-libfdk-aac --enable-libfdk-xhe-aac --enable-libmpeghdec)
    fi
fi
programs=(--enable-ffmpeg --enable-ffprobe --enable-ffplay)
if [[ "${LOCAL_PRODUCT:-}" == mpv ]]; then
    programs=(--disable-programs)
fi

probe=0
FEATURES=(--enable-schannel --disable-opencl --disable-vaapi --disable-bzlib --disable-lzma)
if [[ "$PROFILE" == full ]]; then
    if ! grep -q -- '--enable-libvvdec' "$SRC_DIR/configure"; then
        git -C "$SRC_DIR" apply --check "$WORK_DIR/vvdec.patch"
        git -C "$SRC_DIR" apply --intent-to-add "$WORK_DIR/vvdec.patch"
    fi
    # The tagged C API takes the lens and focal length at correction time.
    if grep -q 'lf_modifier_create(lensfun->lens,' "$SRC_DIR/libavfilter/vf_lensfun.c" &&
       grep -A1 'lf_modifier_create (' "$PREFIX/include/lensfun/lensfun.h" | grep -q 'float imgcrop, int imgwidth'; then
        sed -i -E '
            /lf_modifier_create\(lensfun->lens,/,+1 {
                s/lf_modifier_create\(lensfun->lens,/lf_modifier_create(/
                /lensfun->focal_length,/d
            }
            s/(lf_modifier_enable_(tca_correction|distortion_correction|vignetting_correction|projection_transform)\(lensfun->modifier)([,)])/\1, lensfun->lens, lensfun->focal_length\3/
        ' "$SRC_DIR/libavfilter/vf_lensfun.c"
    fi
    test -x "$WORK_DIR/bin/glslang"
    probe=1
    FULL_CFLAGS="-DLIBTWOLAME_STATIC -DZMQ_STATIC -DCURL_STATICLIB -DRABBITMQ_STATIC -DMODPLUG_STATIC -DLIBSSH_STATIC -DAL_LIBTYPE_STATIC"
    FEATURES=(
        --glslc="$WORK_DIR/bin/glslang"
        --enable-libdvdread --enable-libdvdnav --enable-libbluray --enable-librubberband
        --enable-openal --enable-libfontconfig --enable-lcms2 --enable-libxml2
        --enable-vaapi --enable-cuvid --enable-mediafoundation
        --enable-libwebp --enable-libtheora --enable-libxvid --enable-libdavs2
        --enable-libxavs2 --enable-libuavs3d --enable-libastcenc
        --enable-libsrt --enable-libssh --enable-bzlib --enable-lzma --enable-libsnappy
        --enable-libopencore-amrnb --enable-libopencore-amrwb --enable-libvo-amrwbenc
        --enable-libgsm --enable-libopenmpt --enable-libmodplug --enable-libgme
        --enable-libbs2b --enable-libmysofa
        --enable-openssl --disable-schannel --enable-opencl
        --enable-gmp --enable-libcurl --enable-frei0r --enable-ladspa --enable-libvidstab
        --enable-libqrencode --enable-libquirc --enable-chromaprint --enable-librist
        --enable-libzmq --enable-librabbitmq --enable-libcaca --enable-libcdio --enable-libflite
        --enable-lv2 --enable-cairo --enable-liblensfun --enable-librsvg
        --enable-libopencolorio --enable-whisper
        --enable-libzimg --enable-libsoxr --enable-libjxl --enable-libopenjpeg
        --enable-libaribcaption --enable-libaribb24
        --enable-libx264 --enable-libx265 --enable-libsvtav1 --enable-libaom
        --enable-libdav1d --enable-libvpx --enable-librav1e --enable-libvvenc --enable-libvvdec
        --enable-liboapv --enable-libxeve --enable-libxevd --enable-libsvtjpegxs
        --enable-libkvazaar --enable-libopenh264 --enable-liblcevc-dec
        --enable-liblc3 --enable-libtwolame --enable-libshine --enable-libspeex
        --enable-libcodec2 --enable-libilbc --enable-libopus --enable-libvorbis --enable-libmp3lame
        --enable-avisynth --enable-vapoursynth --enable-amf --enable-libvpl --enable-libvmaf
    )
    if [[ "$LICENSE" == gpl ]]; then
        FEATURES+=(--enable-libzvbi)
    else
        FEATURES+=(--disable-libzvbi)
    fi
fi

record_source_patch
if ! CONF="$probe" "$SRC_DIR/configure" \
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
    --enable-w32threads \
    --disable-pthreads \
    --enable-zlib \
    --enable-iconv \
    "${FEATURES[@]}" \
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
    "${programs[@]}" \
    --disable-doc \
    --disable-debug \
    --disable-libxcb \
    --disable-xlib \
    --disable-vdpau \
    --disable-sndio \
    --disable-alsa \
    --extra-cflags="-I${PREFIX}/include ${FULL_CFLAGS:-}" \
    --extra-cxxflags="-I${PREFIX}/include" \
    --extra-ldflags="-L${PREFIX}/lib -Wl,--guard-cf" \
    --extra-libs="-lc++ -lc++abi -lwinpthread"; then
    echo "--- [ffmpeg configure failed] Tail of ffbuild/config.log ---" >&2
    tail -n 120 ffbuild/config.log >&2 || true
    exit 1
fi

# Third-party static archives may still need libwinpthread. FFmpeg uses Win32.
grep -qx '#define HAVE_W32THREADS 1' config.h
grep -qx '#define HAVE_PTHREADS 0' config.h
if [[ "$PROFILE" == full ]]; then
    grep -qx 'HAVE_SPIRV_UNIFIED1_SPIRV_H=yes' ffbuild/config.mak
    grep -qx 'CONFIG_SCALE_VULKAN_FILTER=yes' ffbuild/config.mak
fi
python3 -B "$SCRIPT_DIR/terminal_build.py" build make -j"$JOBS"
make install

cp -f ffbuild/config.mak "$WORK_DIR/ffmpeg-config.mak"
if [[ "${LOCAL_PRODUCT:-}" == mpv ]]; then exit 0; fi
mkdir -p "$STAGE_FFMPEG"
for exe in ffmpeg.exe ffprobe.exe ffplay.exe; do
    if [[ ! -s "$PREFIX/bin/$exe" ]]; then
        echo "ERROR: Missing built FFmpeg executable: $PREFIX/bin/$exe" >&2
        exit 1
    fi
    cp -f "$PREFIX/bin/$exe" "$STAGE_FFMPEG/$exe"
done
