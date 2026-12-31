#!/usr/bin/env bash
set -euo pipefail

cd "$SRC_DIR"
python3 - "$SRC_DIR/etc/luajit.pc" <<'PY_PC'
from pathlib import Path
import sys

pc = Path(sys.argv[1])
if pc.is_file():
    lines = [ln for ln in pc.read_text(encoding="utf-8", errors="replace").splitlines() if not ln.startswith("Libs.private")]
    pc.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
PY_PC
record_source_patch

# build-engine.sh exports TARGET_ARCH as the MinGW triplet, whereas LuaJIT's
# src/Makefile treats TARGET_ARCH as extra compiler flags and appends via +=.
lua_lto=0
if [[ "$PROFILE" == full ]]; then lua_lto=1; fi
env -u TARGET_ARCH LTO="$lua_lto" make -j "$JOBS" \
    TARGET_SYS=Windows \
    PREFIX="$PREFIX" \
    HOST_CC="${HOST_CC} -m64" \
    CROSS="${TARGET_ARCH}-" \
    TARGET_CC="${TARGET_ARCH}-clang" \
    TARGET_AR="${TARGET_ARCH}-ar rcus" \
    TARGET_STRIP="${TARGET_ARCH}-strip" \
    BUILDMODE=static \
    XCFLAGS="-DLUAJIT_ENABLE_LUA52COMPAT" \
    FILE_T=luajit.exe \
    INSTALL_DEP=src/luajit.exe \
    amalg

env -u TARGET_ARCH LTO="$lua_lto" make \
    TARGET_SYS=Windows \
    PREFIX="$PREFIX" \
    HOST_CC="${HOST_CC} -m64" \
    CROSS="${TARGET_ARCH}-" \
    TARGET_CC="${TARGET_ARCH}-clang" \
    TARGET_AR="${TARGET_ARCH}-ar rcus" \
    TARGET_STRIP="${TARGET_ARCH}-strip" \
    BUILDMODE=static \
    XCFLAGS="-DLUAJIT_ENABLE_LUA52COMPAT" \
    FILE_T=luajit.exe \
    INSTALL_DEP=src/luajit.exe \
    install

rm -f "$PREFIX"/bin/luajit* "$PREFIX"/lib/lua*.dll
for req in "$PREFIX/lib/libluajit-5.1.a" "$PREFIX/lib/pkgconfig/luajit.pc"; do
    if [[ ! -s "$req" ]]; then
        echo "ERROR: Expected LuaJIT artifact missing: $req" >&2
        exit 1
    fi
done
