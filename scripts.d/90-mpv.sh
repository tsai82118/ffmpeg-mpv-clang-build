#!/usr/bin/env bash
set -euo pipefail

# Force-include MinGW-w64's _load_config_used (from libmingwex.a) into the
# CRT-free -nodefaultlibs mpv.com wrapper so LLD emits a valid PE Load Config
# directory and instrumented CFG function table alongside GUARD_CF.
python3 - "$SRC_DIR/meson.build" <<'PY_MPV_COM_CFG'
from pathlib import Path
import re
import sys

path = Path(sys.argv[1])
if not path.is_file():
    raise SystemExit(f"ERROR: mpv meson.build not found: {path}")
text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")

def find_matching_paren(src: str, open_idx: int) -> int:
    depth = 0
    in_s = False
    in_d = False
    i = open_idx
    while i < len(src):
        ch = src[i]
        if in_d:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_d = False
        elif in_s:
            if ch == "'":
                in_s = False
        elif ch == '"':
            in_d = True
        elif ch == "'":
            in_s = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1

suffix_m = re.search(r"name_suffix\s*:\s*['\"]com['\"]", text)
if not suffix_m:
    raise SystemExit(f"ERROR: mpv.com target (name_suffix 'com') not found in {path}")
exec_start = text.rfind("executable(", 0, suffix_m.start())
if exec_start < 0:
    raise SystemExit(f"ERROR: mpv.com executable() block not found in {path}")
block_end = find_matching_paren(text, exec_start + len("executable"))
if block_end < 0:
    raise SystemExit(f"ERROR: Unterminated mpv.com executable() block in {path}")

block = text[exec_start : block_end + 1]
if "-Wl,-u,_load_config_used" in block:
    sys.exit(0)

link_list_m = re.search(r"link_args\s*:\s*\[([^\]]*)\]", block, flags=re.S)
if link_list_m:
    inner = link_list_m.group(1)
    tok = re.search(r"(['\"])-nodefaultlibs\1", inner)
    if tok:
        q = tok.group(1)
        repl = f"{tok.group(0)}, {q}-Wl,-u,_load_config_used{q}, {q}-lmingwex{q}"
        new_inner = inner[: tok.start()] + repl + inner[tok.end() :]
    else:
        stripped = inner.rstrip()
        trail = inner[len(stripped):]
        sep = "" if not stripped else (", " if not stripped.endswith(",") else " ")
        new_inner = stripped + f"{sep}'-Wl,-u,_load_config_used', '-lmingwex'" + trail
    new_block = block[: link_list_m.start(1)] + new_inner + block[link_list_m.end(1) :]
else:
    link_kw_m = re.search(r"(\blink_args\s*:\s*)([^,\)\n]+)", block)
    if link_kw_m:
        new_block = (
            block[: link_kw_m.end(1)]
            + f"{link_kw_m.group(2).strip()} + ['-Wl,-u,_load_config_used', '-lmingwex']"
            + block[link_kw_m.end(2) :]
        )
    else:
        rel = suffix_m.start() - exec_start
        new_block = block[:rel] + "link_args: ['-Wl,-u,_load_config_used', '-lmingwex'], " + block[rel:]

path.write_text(text[:exec_start] + new_block + text[block_end + 1 :], encoding="utf-8", newline="\n")
print(f"[mpv] Injected -Wl,-u,_load_config_used and -lmingwex into mpv.com link_args in {path}")
PY_MPV_COM_CFG
# Some dvdread headers define ASV_MAX_NR while retaining the scalar ASV
# offsets. Select mpv's matching implementation by the installed member.
if [[ "$PROFILE" == full ]] && grep -qw p_vobs_ea "$PREFIX/include/dvdread/ifo_types.h"; then
    sed -i '/^#if DVDREAD_VERSION .*defined(ASV_MAX_NR)/c\#if 0 /* scalar ASV offsets */' \
        "$SRC_DIR/stream/stream_dvda.c"
fi
record_source_patch

extras=disabled
library=static
client=false
if [[ "$PROFILE" == full ]]; then
    extras=enabled
    library=shared
    client=true
fi
if ! meson setup "$BUILD_DIR" "$SRC_DIR" \
    --cross-file "$MESON_CROSS_FILE" \
    --prefix="$PREFIX" \
    --buildtype=release \
    --default-library="$library" --wrap-mode=nofallback \
    --prefer-static \
    -Dgpl=true \
    -Dcplayer=true \
    -Dlibmpv="$client" \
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
    -Dwin32-threads=enabled -Dwasapi=enabled \
    -Djavascript="$extras" -Dcplugins="$extras" \
    -Dlibarchive="$extras" -Dlibavdevice="$extras" \
    -Duchardet="$extras" -Djpeg="$extras" \
    -Dsixel="$extras" -Dcaca="$extras" \
    -Dsubrandr="$extras" -Dopenal="$extras" \
    -Dvaapi="$extras" -Dvaapi-win32="$extras" \
    -Dcuda-hwaccel="$extras" -Dcuda-interop="$extras" \
    -Damf="$extras" -Dd3d-hwaccel=enabled -Dd3d9-hwaccel="$extras" \
    -Ddirect3d="$extras" -Dgl-win32="$extras" \
    -Dgl-dxinterop="$extras" -Dgl-dxinterop-d3d9="$extras" \
    -Degl-angle="$extras" -Degl-angle-win32="$extras" \
    -Dvapoursynth="$extras" \
    -Drubberband="$extras" \
    -Ddvdnav="$extras" -Ddvda="$extras" \
    -Dcdda="$extras" \
    -Dlibbluray="$extras" \
    -Dlibcurl="$extras" \
    -Dzimg="$extras" \
    -Dsdl2-audio="$extras" \
    -Dsdl2-video="$extras" \
    -Dsdl2-gamepad="$extras" \
    -Dmanpage-build=disabled \
    -Dhtml-build=disabled \
    -Dpdf-build=disabled \
    -Dtests=false; then
    echo "--- [mpv meson setup failed] Tail of meson-logs/meson-log.txt ---" >&2
    tail -n 120 "$BUILD_DIR/meson-logs/meson-log.txt" >&2 || true
    exit 1
fi

python3 -B "$SCRIPT_DIR/terminal_build.py" build ninja -C "$BUILD_DIR" -j"$JOBS"

mkdir -p "$STAGE_MPV/portable_config"
for bin in mpv.exe mpv.com; do
    if [[ ! -s "$BUILD_DIR/$bin" ]]; then
        echo "ERROR: Missing built mpv executable: $BUILD_DIR/$bin" >&2
        exit 1
    fi
    cp -f "$BUILD_DIR/$bin" "$STAGE_MPV/$bin"
done

if [[ "$PROFILE" == full ]]; then
    # mpv.exe consumes the objects directly. Only the embedding SDK needs the DLL.
    mkdir -p "$STAGE_MPV/include/mpv" "$STAGE_MPV/lib"
    install -m 644 "$SRC_DIR"/include/mpv/*.h "$STAGE_MPV/include/mpv/"
    install -m 644 "$BUILD_DIR"/libmpv-*.dll "$STAGE_MPV/"
    install -m 644 "$BUILD_DIR"/libmpv.dll.a "$STAGE_MPV/lib/"
    CI_PGO_CLANG_FLAGS= "$TARGET_ARCH-clang" -I"$STAGE_MPV/include" \
        "$SCRIPT_DIR/mpv-client-smoke.c" "$STAGE_MPV/lib/libmpv.dll.a" -o "$WORK_DIR/mpv-client-smoke.exe"
fi

cat > "$STAGE_MPV/portable_config/mpv.conf" <<'MPV_CONF'
# Clean default portable configuration (no shaders enabled).
# Video output defaults to gpu-next; hardware decoding defaults to auto-safe.
vo=gpu-next
hwdec=auto-safe
MPV_CONF
