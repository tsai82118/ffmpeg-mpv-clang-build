#!/usr/bin/env bash
set -euo pipefail

if ! meson setup "$BUILD_DIR" "$SRC_DIR" \
    --cross-file "$MESON_CROSS_FILE" \
    --prefix="$PREFIX" \
    --buildtype=release \
    --default-library=static \
    --prefer-static \
    -Dgpl=true \
    -Dcplayer=true \
    -Dlibmpv=false \
    -Dc_link_args="-L${PREFIX}/lib -liconv -lc++ -lc++abi -Wl,--guard-cf" \
    -Dcpp_link_args="-L${PREFIX}/lib -liconv -lc++ -lc++abi -Wl,--guard-cf" \
    -Dzlib=enabled \
    -Diconv=enabled \
    -Dlua=luajit \
    -Dshaderc=enabled \
    -Dspirv-cross=enabled \
    -Dvulkan=enabled \
    -Dd3d11=enabled \
    -Dlcms2=enabled \
    -Dwin32-smtc=enabled \
    -Djavascript=disabled \
    -Dlibarchive=disabled \
    -Duchardet=disabled \
    -Dsixel=disabled \
    -Dsubrandr=disabled \
    -Dvapoursynth=disabled \
    -Drubberband=disabled \
    -Ddvdnav=disabled \
    -Dcdda=disabled \
    -Dlibbluray=disabled \
    -Dlibcurl=disabled \
    -Dzimg=disabled \
    -Dsdl2-audio=disabled \
    -Dsdl2-video=disabled \
    -Dsdl2-gamepad=disabled \
    -Dmanpage-build=disabled \
    -Dhtml-build=disabled \
    -Dpdf-build=disabled \
    -Dtests=false; then
    echo "--- [mpv meson setup failed] Tail of meson-logs/meson-log.txt ---" >&2
    tail -n 120 "$BUILD_DIR/meson-logs/meson-log.txt" >&2 || true
    exit 1
fi

ninja -C "$BUILD_DIR" -j "$JOBS"

mkdir -p "$STAGE_MPV/portable_config"
for bin in mpv.exe mpv.com; do
    if [[ ! -s "$BUILD_DIR/$bin" ]]; then
        echo "ERROR: Missing built mpv executable: $BUILD_DIR/$bin" >&2
        exit 1
    fi
    cp -f "$BUILD_DIR/$bin" "$STAGE_MPV/$bin"
done

cat > "$STAGE_MPV/portable_config/mpv.conf" <<'MPV_CONF'
# Clean default portable configuration (M1 minimal GPLv3 build).
# Video output defaults to gpu-next; hardware decoding defaults to auto-safe.
vo=gpu-next
hwdec=auto-safe
MPV_CONF
