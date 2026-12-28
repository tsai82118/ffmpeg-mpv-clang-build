#!/usr/bin/env bash
set -euo pipefail

make -C "$SRC_DIR" PREFIX="$PREFIX" install
