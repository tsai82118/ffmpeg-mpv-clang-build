#!/usr/bin/env bash
set -euo pipefail

make -C "$SRC_DIR" PREFIX="$PREFIX" install

# Upstream carries its MIT notices in the individual headers.
if [[ "$PROFILE" == full ]]; then
    for header in "$SRC_DIR"/include/ffnvcodec/*.h; do
        notice="$SRC_DIR/NOTICE-${header##*/}.txt"
        sed -n '1,/^[[:space:]]*\*\//p' "$header" > "$notice"
        grep -q 'Permission is hereby granted' "$notice"
    done
fi
