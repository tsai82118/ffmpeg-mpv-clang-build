#!/usr/bin/env bash
set -euo pipefail

cd "$SRC_DIR"
# Bind the reviewed subset to the archive actually verified by manifest_tool.
PYTHONPATH="$SCRIPT_DIR" python3 -B - "$SOURCE_EVIDENCE/zvbi.base" <<'PY'
import json
from pathlib import Path
import sys
from zvbi_subset import ARCHIVE, require
base = json.loads(Path(sys.argv[1]).read_bytes())
require(base["receipts"]["zvbi"]["head"] == base["package"]["sha256"] == ARCHIVE, "unexpected ZVBI pin")
PY
python3 -B "$SCRIPT_DIR/zvbi_subset.py" "$SRC_DIR" "$WORK_DIR"
autoreconf -fiv
# No capture devices, PNG exporter, daemon or upstream applications.
ac_cv_lib_png_png_destroy_write_struct=no CC_FOR_BUILD="$HOST_CC" CONF=1 \
    CC="$TARGET_ARCH-clang" CXX="$TARGET_ARCH-clang++" AR="$TARGET_ARCH-ar" \
    RANLIB="$TARGET_ARCH-ranlib" NM="$TARGET_ARCH-nm" STRIP="$TARGET_ARCH-strip" \
    PKG_CONFIG="$TARGET_ARCH-pkg-config" ./configure --host="$TARGET_ARCH" \
    --prefix="$PREFIX" --disable-shared --enable-static --disable-dvb --disable-v4l \
    --disable-bktr --disable-proxy --disable-tests --disable-examples --disable-nls \
    --without-x --without-doxygen
make -C src -j"$JOBS" SHELL=/bin/bash CC_FOR_BUILD="$HOST_CC" ccfont2.xbm wstfont2.xbm
make -C src -j"$JOBS" SHELL=/bin/bash libzvbi.la
python3 -B "$SCRIPT_DIR/zvbi_subset.py" audit "$SRC_DIR"
install -m644 src/.libs/libzvbi.a "$PREFIX/lib/"
install -m644 src/libzvbi.h "$PREFIX/include/"
install -m644 zvbi-0.2.pc "$PREFIX/lib/pkgconfig/"
"$TARGET_ARCH-pkg-config" --static --cflags --libs zvbi-0.2
