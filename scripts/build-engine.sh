#!/usr/bin/env bash
set -Eeuo pipefail

# Clean-room MIT shell-stage build engine driven by packages/manifest.json.
# Builds independent GPLv3 Windows x64 FFmpeg and Portable mpv archives using
# the prebuilt LLVM/Clang + dual MinGW-w64 (GUARD_CF) toolchain container.

export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

TARGET_ARCH="x86_64-w64-mingw32"
RUST_TARGET_TRIPLE="x86_64-pc-windows-gnu"

GCC_ARCH="x86-64-v3"
LICENSE="gpl"
LOCAL_PRODUCT=""
PROFILE="minimal"
CHANNEL="nightly"
MANIFEST_PATH="$REPO_ROOT/packages/manifest.json"
PINNED_MANIFEST=""
FFMPEG_REF=""
MPV_REF=""
TOOLCHAIN_DIR="${CLANG_TOOLCHAIN_DIR:-/opt/toolchain}"
WORK_DIR="/work"
CCACHE_DIR="${CCACHE_DIR:-/ccache}"
OUT_DIR="/out"
STAMP="$(date -u +%Y%m%d-%H%M)"
JOBS=""
LTO_JOBS=""
DYNAMIC_LINK=0
PGO_TRAIN=0
PGO_DIR=""
PGO_FLAG=""
OPT_PROFILE=default
TOOLCHAIN_DIGEST=""
REPO_URL="https://github.com/tsai82118/ffmpeg-mpv-clang-build"
REPO_SHA="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || echo unknown)"
SKIP_SMOKE=0
REQUIRE_SMOKE=0
HEARTBEAT_INTERVAL="${CI_HEARTBEAT_INTERVAL:-90}"
HOST_UID="${HOST_UID:-}"
HOST_GID="${HOST_GID:-}"

show_help() {
cat <<'EOF'
Clean-Room Shell-Stage Build Engine (scripts.d/*.sh + packages/manifest.json)
=============================================================================

Usage:
  bash scripts/build-engine.sh [options]

Options:
  --arch <x86-64|x86-64-v3>     Target CPU architecture                [x86-64-v3]
  --license <gpl|nonfree>       License isolation tier                 [gpl]
  --profile <minimal|full>           Manifest package profile               [minimal]
  --channel <nightly|stable>    Dual-track release channel             [nightly]
  --manifest <file>             Declarative package manifest path      [packages/manifest.json]
  --pinned-manifest <file>      Pre-resolved pinned JSON manifest      [auto-resolve]
  --ffmpeg-ref <ref>            Optional FFmpeg git ref override       [channel default]
  --mpv-ref <ref>               Optional mpv git ref override          [channel default]
  --toolchain-dir <dir>         Read-only prebuilt toolchain dir       [/opt/toolchain]
  --work-dir <dir>              Build scratch workspace                [/work]
  --ccache-dir <dir>            Persisted ccache directory             [/ccache]
  --out-dir <dir>               Output ZIP / metadata directory        [/out]
  --stamp <STAMP>               Archive timestamp suffix               [YYYYMMDD-HHMM]
  --jobs <N>                    Override parallel compile jobs         [auto]
  --lto-jobs <N>                Override ThinLTO backend jobs          [auto]
  --pgo-train                   Train GPLv3 synthetic workloads only
  --pgo-dir <dir>               Revalidate and use a dual-arch PGO release
  --toolchain-digest <digest>   Immutable GHCR image digest            [required for release]
  --repo-url <url>              Builder repository URL
  --repo-sha <sha>              Builder commit SHA (40 or 64 hex)
  --skip-smoke                  Skip Wine64 smoke verification
  --require-smoke               Fail if Wine64 is unavailable
  --heartbeat <sec>             VM/sub-build monitor interval seconds  [90]
  -h, --help                    Show this help and exit
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --arch) GCC_ARCH="$2"; shift 2 ;;
        --local-product) LOCAL_PRODUCT="${2:?Missing local product}"; shift 2 ;;
        --license) LICENSE="$2"; shift 2 ;;
        --profile) PROFILE="$2"; shift 2 ;;
        --channel) CHANNEL="$2"; shift 2 ;;
        --manifest) MANIFEST_PATH="$2"; shift 2 ;;
        --pinned-manifest) PINNED_MANIFEST="$2"; shift 2 ;;
        --ffmpeg-ref) FFMPEG_REF="$2"; shift 2 ;;
        --mpv-ref) MPV_REF="$2"; shift 2 ;;
        --toolchain-dir) TOOLCHAIN_DIR="$2"; shift 2 ;;
        --work-dir) WORK_DIR="$2"; shift 2 ;;
        --ccache-dir) CCACHE_DIR="$2"; shift 2 ;;
        --out-dir) OUT_DIR="$2"; shift 2 ;;
        --stamp) STAMP="$2"; shift 2 ;;
        --jobs) JOBS="$2"; shift 2 ;;
        --lto-jobs) LTO_JOBS="$2"; shift 2 ;;
        --pgo-train) PGO_TRAIN=1; shift ;;
        --pgo-dir) PGO_DIR="$2"; shift 2 ;;
        --toolchain-digest) TOOLCHAIN_DIGEST="$2"; shift 2 ;;
        --repo-url) REPO_URL="$2"; shift 2 ;;
        --repo-sha) REPO_SHA="$2"; shift 2 ;;
        --skip-smoke) SKIP_SMOKE=1; shift ;;
        --require-smoke) REQUIRE_SMOKE=1; shift ;;
        --heartbeat) HEARTBEAT_INTERVAL="$2"; shift 2 ;;
        -h|--help) show_help; exit 0 ;;
        *) echo "Unknown arg: $1" >&2; exit 2 ;;
    esac
done

case "$GCC_ARCH" in
    x86-64|x86-64-v3) ;;
    *) echo "ERROR: Invalid --arch '$GCC_ARCH'" >&2; exit 2 ;;
esac
case "$LICENSE" in
    gpl|nonfree) ;;
    *) echo "ERROR: Invalid --license '$LICENSE'" >&2; exit 2 ;;
esac
if [[ -n "$LOCAL_PRODUCT" ]]; then
    case "$LOCAL_PRODUCT" in ffmpeg|mpv|both) ;; *) exit 2 ;; esac
    if [[ "$LICENSE" != nonfree || "$PROFILE" != full || -n "${GITHUB_ACTIONS:-}" ||
          "$SKIP_SMOKE" == 1 || "$PGO_TRAIN" == 1 || -z "$TOOLCHAIN_DIGEST" ||
          "$TOOLCHAIN_DIGEST" != "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["image_digest"])' "$REPO_ROOT/toolchain.lock.json")" ]]; then
        echo "Local products require locked nonfree full builds with smoke and no training" >&2
        exit 2
    fi
    REQUIRE_SMOKE=1
fi
export LOCAL_PRODUCT
case "$PROFILE" in
    minimal) ;;
    full) [[ "$LICENSE" == gpl || -n "$LOCAL_PRODUCT" ]] || { echo "Use the local launcher for nonfree full builds" >&2; exit 2; } ;;
    *) echo "Invalid --profile: $PROFILE" >&2; exit 2 ;;
esac
if [[ "$PGO_TRAIN" == 1 || -n "$PGO_DIR" ]]; then
    if [[ "$PROFILE" != full || ( "$LICENSE" != gpl && -z "$LOCAL_PRODUCT" ) || -z "$TOOLCHAIN_DIGEST" ||
          ( "$PGO_TRAIN" == 1 && -n "$PGO_DIR" ) || "$SKIP_SMOKE" == 1 ]]; then
        echo "PGO requires a full build, a locked digest, smoke tests and one PGO mode" >&2
        exit 2
    fi
    REQUIRE_SMOKE=1
fi
case "$CHANNEL" in
    nightly|stable) ;;
    *) echo "ERROR: Invalid --channel '$CHANNEL'" >&2; exit 2 ;;
esac
if [[ -n "$JOBS" && ! "$JOBS" =~ ^[1-9][0-9]*$ ]]; then
    echo "ERROR: Invalid --jobs '$JOBS'" >&2
    exit 2
fi
if [[ -n "$LTO_JOBS" && ! "$LTO_JOBS" =~ ^[1-9][0-9]*$ ]]; then
    echo "ERROR: Invalid --lto-jobs '$LTO_JOBS'" >&2
    exit 2
fi
if [[ -n "$TOOLCHAIN_DIGEST" && ! "$TOOLCHAIN_DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]; then
    echo "ERROR: Invalid --toolchain-digest '$TOOLCHAIN_DIGEST'" >&2
    exit 2
fi

log() { printf '\n==> [engine:%s:%s] %s\n' "$LICENSE" "$GCC_ARCH" "$*"; }

if [[ -f "$SCRIPT_DIR/ci_heartbeat.sh" ]]; then
    source "$SCRIPT_DIR/ci_heartbeat.sh"
else
    start_ci_heartbeat() { :; }
    stop_ci_heartbeat() { :; }
fi

CI_CURRENT_PHASE="init"
CI_ERROR_LINE=""
ENGINE_PHASE_LOG=""
ENGINE_ACTIVE_PHASE=""
ENGINE_ACTIVE_NINJA=""
ENGINE_ACTIVE_SNAPSHOT=""
ENGINE_ACTIVE_LINK_TRACE=""

fix_host_ownership() {
    [[ "$(id -u)" -eq 0 ]] || return 0
    local dir target_uid target_gid
    target_uid="$HOST_UID"
    target_gid="$HOST_GID"
    if [[ ! "$target_uid" =~ ^[0-9]+$ || ! "$target_gid" =~ ^[0-9]+$ || "$target_uid:$target_gid" == "0:0" ]]; then
        return 0
    fi
    for dir in "$OUT_DIR" "$CCACHE_DIR" "${SCCACHE_DIR:-}" "${CARGO_HOME:-}"; do
        [[ -n "$dir" && -d "$dir" ]] || continue
        chown -R "${target_uid}:${target_gid}" "$dir" || true
        chmod -R u+rwX,go+rX,go-w "$dir" || true
    done
}

engine_phase_end() {
    if [[ -z "$ENGINE_ACTIVE_PHASE" ]]; then
        return 0
    fi
    stop_ci_heartbeat
    if [[ -f "$SCRIPT_DIR/build_metrics.py" ]]; then
        CI_THINLTO_TRACE="$ENGINE_ACTIVE_LINK_TRACE" python3 -B "$SCRIPT_DIR/build_metrics.py" finish \
            "$ENGINE_ACTIVE_PHASE" \
            "${ENGINE_ACTIVE_NINJA:-$WORK_DIR}" \
            "$ENGINE_ACTIVE_SNAPSHOT" \
            --link-trace "$ENGINE_ACTIVE_LINK_TRACE" \
            --phase-log "$ENGINE_PHASE_LOG" || true
    fi
    [[ -z "$ENGINE_ACTIVE_LINK_TRACE" ]] || rm -f -- "$ENGINE_ACTIVE_LINK_TRACE" || true
    ENGINE_ACTIVE_PHASE=""
    ENGINE_ACTIVE_NINJA=""
    ENGINE_ACTIVE_SNAPSHOT=""
    ENGINE_ACTIVE_LINK_TRACE=""
}

engine_phase_begin() {
    local phase="$1" ninja_dir="${2:-}"
    if [[ -n "$ENGINE_ACTIVE_PHASE" ]]; then
        engine_phase_end
    fi
    CI_CURRENT_PHASE="$phase"
    ENGINE_ACTIVE_PHASE="$phase"
    ENGINE_ACTIVE_NINJA="$ninja_dir"
    ENGINE_ACTIVE_LINK_TRACE=""
    if [[ -d "$WORK_DIR" ]]; then
        ENGINE_ACTIVE_LINK_TRACE="$(mktemp "$WORK_DIR/.ci-links-${phase}.XXXXXXXX")" || ENGINE_ACTIVE_LINK_TRACE=""
    fi
    start_ci_heartbeat "$WORK_DIR" "$HEARTBEAT_INTERVAL" "eng:${phase}"
    ENGINE_ACTIVE_SNAPSHOT=""
    if [[ -f "$SCRIPT_DIR/build_metrics.py" ]]; then
        ENGINE_ACTIVE_SNAPSHOT="$(python3 -B "$SCRIPT_DIR/build_metrics.py" start "$phase" "$ninja_dir" 2>/dev/null || true)"
    fi
}

emit_engine_phase_summary() {
    if [[ -n "$ENGINE_PHASE_LOG" && -f "$ENGINE_PHASE_LOG" ]]; then
        if [[ -f "$SCRIPT_DIR/build_metrics.py" ]]; then
            python3 -B "$SCRIPT_DIR/build_metrics.py" phase-summary "$ENGINE_PHASE_LOG" || true
        fi
        rm -f -- "$ENGINE_PHASE_LOG" || true
        ENGINE_PHASE_LOG=""
    fi
}

on_engine_exit() {
    local rc="$1" line="${CI_ERROR_LINE:-$2}"
    trap - ERR EXIT
    if (( rc != 0 )); then
        set +e
    fi
    if [[ -n "$ENGINE_ACTIVE_PHASE" ]]; then
        engine_phase_end || true
    fi
    stop_ci_heartbeat
    emit_engine_phase_summary
    [[ -z "$ENGINE_ACTIVE_LINK_TRACE" ]] || rm -f -- "$ENGINE_ACTIVE_LINK_TRACE" || true
    if (( rc != 0 )); then
        printf '\n[ci-failure] stage=engine:%s file=build-engine.sh line=%s exit_code=%s\n' \
            "$CI_CURRENT_PHASE" "$line" "$rc" >&2
        if [[ -f "$SCRIPT_DIR/build_diagnostics.py" ]]; then
            python3 -B "$SCRIPT_DIR/build_diagnostics.py" resources "$WORK_DIR" "" >&2 || true
        fi
    fi
    fix_host_ownership
    exit "$rc"
}

trap 'CI_ERROR_LINE=${CI_ERROR_LINE:-$LINENO}' ERR
trap 'on_engine_exit $? $LINENO' EXIT

# Capture Linux host compilers BEFORE prepending MinGW/Clang wrapper dirs to PATH.
HOST_CC="$(command -v gcc || command -v clang || true)"
HOST_CXX="$(command -v g++ || command -v clang++ || true)"
if [[ -z "$HOST_CC" || -z "$HOST_CXX" ]]; then
    echo "ERROR: Host gcc/clang and g++/clang++ are required in PATH." >&2
    exit 1
fi

CLANG_ROOT="$TOOLCHAIN_DIR/clang_root"
SYSROOT_DIR="$TOOLCHAIN_DIR/sysroot-${GCC_ARCH}"
if [[ ! -f "$TOOLCHAIN_DIR/clang-version.txt" ]]; then
    echo "ERROR: Missing $TOOLCHAIN_DIR/clang-version.txt" >&2
    exit 1
fi
CLANG_VER="$(tr -d '[:space:]' < "$TOOLCHAIN_DIR/clang-version.txt")"
if [[ ! "$CLANG_VER" =~ ^[0-9]{1,3}$ ]]; then
    echo "ERROR: Invalid clang-version.txt value: '$CLANG_VER'" >&2
    exit 1
fi
if [[ ! -x "$CLANG_ROOT/bin/clang" || ! -x "$CLANG_ROOT/bin/ld.lld" ]]; then
    echo "ERROR: Incomplete toolchain host binaries in $CLANG_ROOT/bin" >&2
    exit 1
fi
if [[ ! -f "$SYSROOT_DIR/.llvm-clang-toolchain-complete" ]]; then
    echo "ERROR: Incomplete MinGW-w64 sysroot at $SYSROOT_DIR" >&2
    exit 1
fi

mkdir -p "$WORK_DIR" "$OUT_DIR" "$CCACHE_DIR"
ENGINE_PHASE_LOG="$(mktemp "$WORK_DIR/.ci-phases.XXXXXXXX")" || ENGINE_PHASE_LOG=""

# Auto-detect runner resources when parallelism flags are not explicitly set.
AUTO_SHELL="$(python3 -B "$SCRIPT_DIR/detect_vm_resources.py" --shell --work-dir "$WORK_DIR" --license "$LICENSE")"
eval "$AUTO_SHELL"
THIN_IMPORT_FLAGS=""
if [[ "$PROFILE" == full ]]; then
    # MinGW LLD owns ThinLTO importing at the final static link.
    THIN_IMPORT_FLAGS="$(python3 -B "$SCRIPT_DIR/target_policy.py" --import-flags)"
    log "ThinLTO product links: $THIN_IMPORT_FLAGS"
fi
export CI_AUTO_MAKE_JOBS=0
if [[ -z "$JOBS" ]]; then
    export CI_AUTO_MAKE_JOBS=1
    JOBS="$AUTO_EFF_CPUS"
    if [[ "$AUTO_VM_TIER" == "TIGHT_FREE" ]]; then
        JOBS="$AUTO_SUB_MAKEJOBS"
    fi
fi
if [[ -z "$LTO_JOBS" ]]; then
    LTO_JOBS="$AUTO_THINLTO_JOBS"
    DYNAMIC_LINK=1
fi
export CCACHE_DIR
export CCACHE_BASEDIR="$WORK_DIR"
export CCACHE_MAXSIZE="${CCACHE_MAXSIZE:-${AUTO_CCACHE_MAXSIZE:-4G}}"
if [[ "$PROFILE" == full ]]; then
    export TOOLCHAIN_DIR
    export CARGO_HOME="${CARGO_HOME:-$WORK_DIR/cargo}"
    export SCCACHE_DIR="${SCCACHE_DIR:-$WORK_DIR/sccache}"
    export SCCACHE_CACHE_SIZE="${SCCACHE_CACHE_SIZE:-160M}"
    mkdir -p "$SCCACHE_DIR" "$CARGO_HOME"
    sccache --zero-stats
fi
export CCACHE_COMPRESS="1"
export CCACHE_COMPILERCHECK="content"
if command -v ccache >/dev/null 2>&1; then
    CCACHE_BIN="$(command -v ccache)"
    log "ccache enabled: $CCACHE_BIN (dir=$CCACHE_DIR maxsize=$CCACHE_MAXSIZE)"
    CCACHE_DIR="$CCACHE_DIR" "$CCACHE_BIN" --zero-stats >/dev/null 2>&1 || true
else
    CCACHE_BIN=""
fi

BIN_DIR="$WORK_DIR/bin"
PREFIX="$WORK_DIR/prefix"
SRC_ROOT="$WORK_DIR/src"
BUILD_ROOT="$WORK_DIR/build"
THINLTO_CACHE_DIR="$WORK_DIR/thinlto-${GCC_ARCH}"
STAGE_FFMPEG="$WORK_DIR/stage-ffmpeg"
STAGE_MPV="$WORK_DIR/stage-mpv"

NOTICE_DIR="$WORK_DIR/third-party-notices"
if [[ -d "$PREFIX" && -n "$(ls -A "$PREFIX")" ]]; then
    echo "Refusing to mix dependencies in a nonempty prefix. Use a fresh --work-dir." >&2
    exit 1
fi
rm -rf "$BIN_DIR" "$STAGE_FFMPEG" "$STAGE_MPV" "$NOTICE_DIR"
mkdir -p "$BIN_DIR" "$PREFIX/bin" "$PREFIX/include" "$PREFIX/lib/pkgconfig" "$PREFIX/share/pkgconfig" \
    "$SRC_ROOT" "$BUILD_ROOT" "$THINLTO_CACHE_DIR" "$STAGE_FFMPEG" "$STAGE_MPV"

# Create isolated per-arch wrappers under $WORK_DIR/bin without mutating /opt/toolchain.
for pair in \
    "llvm-ar:${TARGET_ARCH}-ar" \
    "llvm-ar:${TARGET_ARCH}-llvm-ar" \
    "llvm-ar:${TARGET_ARCH}-ranlib" \
    "llvm-ar:${TARGET_ARCH}-llvm-ranlib" \
    "llvm-ar:${TARGET_ARCH}-dlltool" \
    "llvm-objcopy:${TARGET_ARCH}-objcopy" \
    "llvm-objcopy:${TARGET_ARCH}-strip" \
    "llvm-size:${TARGET_ARCH}-size" \
    "llvm-strings:${TARGET_ARCH}-strings" \
    "llvm-nm:${TARGET_ARCH}-nm" \
    "llvm-readelf:${TARGET_ARCH}-readelf" \
    "llvm-addr2line:${TARGET_ARCH}-addr2line"; do
    ln -sfn "$CLANG_ROOT/bin/${pair%%:*}" "$BIN_DIR/${pair#*:}"
done
if [[ -x "$CLANG_ROOT/bin/${TARGET_ARCH}-widl" ]]; then
    ln -sfn "$CLANG_ROOT/bin/${TARGET_ARCH}-widl" "$BIN_DIR/${TARGET_ARCH}-widl"
fi

cat > "$BIN_DIR/${TARGET_ARCH}-rc-cpp" <<RCCPP_EOF
#!/usr/bin/env bash
exec "${CLANG_ROOT}/bin/clang" -target "${RUST_TARGET_TRIPLE}" --sysroot "${SYSROOT_DIR}" -isystem "${PREFIX}/include" -E -xc -DRC_INVOKED -Wno-unused-command-line-argument "\$@"
RCCPP_EOF
chmod 755 "$BIN_DIR/${TARGET_ARCH}-rc-cpp"

cat > "$BIN_DIR/${TARGET_ARCH}-windres" <<WINDRES_EOF
#!/usr/bin/env bash
HAS_PREPROC=0
for arg in "\$@"; do
    case "\$arg" in
        --preprocessor|--preprocessor=*|--version|-V|--help|-h) HAS_PREPROC=1; break ;;
    esac
done
if [[ "\$HAS_PREPROC" -eq 1 ]]; then
    exec -a "${BIN_DIR}/${TARGET_ARCH}-windres" "${CLANG_ROOT}/bin/llvm-rc" "\$@"
fi
exec -a "${BIN_DIR}/${TARGET_ARCH}-windres" "${CLANG_ROOT}/bin/llvm-rc" --preprocessor="${BIN_DIR}/${TARGET_ARCH}-rc-cpp" "\$@"
WINDRES_EOF
chmod 755 "$BIN_DIR/${TARGET_ARCH}-windres"

PKGCONF_BIN="$(command -v pkgconf || command -v pkg-config || true)"
if [[ -z "$PKGCONF_BIN" ]]; then
    echo "ERROR: pkgconf or pkg-config is required." >&2
    exit 1
fi
for pc_name in "${TARGET_ARCH}-pkg-config" "${TARGET_ARCH}-pkgconf"; do
    cat > "$BIN_DIR/$pc_name" <<PC_EOF
#!/usr/bin/env bash
export PKG_CONFIG_PATH=""
export PKG_CONFIG_LIBDIR="${PREFIX}/lib/pkgconfig:${PREFIX}/share/pkgconfig"
export PKG_CONFIG_SYSROOT_DIR=""
exec "${PKGCONF_BIN}" --static "\$@"
PC_EOF
    chmod 755 "$BIN_DIR/$pc_name"
done

cat > "$BIN_DIR/${TARGET_ARCH}-ld" <<LD_EOF
#!/usr/bin/env bash
PROG="${CLANG_ROOT}/bin/ld.lld"
FLAGS="-m i386pep --thinlto-cache-dir=${THINLTO_CACHE_DIR} --thinlto-cache-policy=cache_size_bytes=4g:prune_interval=1h"
SKIP_OPT=""
LLD_GC=""
LTO_OPT=""
if [[ "\${CONF:-0}" == "1" ]]; then
    SKIP_OPT="-O0 --lto-O0 --lto-CGO0 --no-gc-sections --no-guard-cf --build-id=none"
else
    FLAGS="\$FLAGS -O3 --lto-O3 --lto-CGO3 -s -Xlink=-release --no-guard-longjmp --guard-cf"
    if [[ "\${LTO:-1}" != "0" ]]; then
        LTO_OPT="--thinlto-jobs=${LTO_JOBS}"
        case "\${CI_THINLTO_TARGET:-}" in
            ffmpeg|mpv) LTO_OPT="\$LTO_OPT $THIN_IMPORT_FLAGS" ;;
        esac
    fi
    if [[ "\${GC:-1}" != "0" ]]; then
        LLD_GC="--gc-sections --icf=safe"
    fi
fi
# Serialise the large terminal links even when telemetry is off.
if [[ "\${CONF:-0}" != "1" && -n "\${CI_THINLTO_TARGET:-}" && -n "\${CI_LLD_LOCK_FILE:-}" ]]; then
    exec python3 -B "$SCRIPT_DIR/terminal_build.py" link "\$CI_LLD_LOCK_FILE" "\$PROG" "\$@" \$FLAGS \$LTO_OPT \$LLD_GC \$SKIP_OPT
fi
if [[ "\${CONF:-0}" != "1" && -n "\${CI_LINK_TRACE:-}" && -f "\${CI_LINK_METRICS:-}" ]]; then
    exec python3 -B "\$CI_LINK_METRICS" measure-link "\${CI_LINK_PHASE:-cross}" "\$CI_LINK_TRACE" -- "\$PROG" "\$@" \$FLAGS \$LTO_OPT \$LLD_GC \$SKIP_OPT
fi
exec "\$PROG" "\$@" \$FLAGS \$LTO_OPT \$LLD_GC \$SKIP_OPT
LD_EOF
chmod 755 "$BIN_DIR/${TARGET_ARCH}-ld"

# Limit implicit zeroing to eligible complete objects of at most 64 bytes.
AUTO_INIT_FLAGS="-ftrivial-auto-var-init=zero -ftrivial-auto-var-init-max-size=64"
for compiler in clang++ g++ c++ clang gcc as; do
    init_flags="$AUTO_INIT_FLAGS"
    if [[ "$compiler" == as ]]; then init_flags=""; fi
    driver_mode=""
    extra_link=""
    use_ccache=1
    if [[ "$compiler" == "g++" || "$compiler" == "c++" ]]; then
        clang_compiler="clang++"
        driver_mode="--driver-mode=g++ -pthread"
    elif [[ "$compiler" == "clang++" ]]; then
        clang_compiler="clang++"
        driver_mode="--driver-mode=g++"
        extra_link="-lc++abi"
    else
        clang_compiler="clang"
        [[ "$compiler" == "as" ]] && use_ccache=0
    fi
    cat > "$BIN_DIR/${TARGET_ARCH}-${compiler}" <<CC_EOF
#!/usr/bin/env bash
PROG="${CLANG_ROOT}/bin/${clang_compiler}"
FLAGS="-target ${RUST_TARGET_TRIPLE} ${driver_mode} --sysroot ${SYSROOT_DIR} -isystem ${PREFIX}/include -L${PREFIX}/lib -fuse-ld=lld --ld-path=${BIN_DIR}/${TARGET_ARCH}-ld -Wno-unused-command-line-argument"
ARCH_FLAGS="-march=${GCC_ARCH} -mtune=generic"
SKIP_OPT=""
CLANG_GC=""
LTO_FLAGS=""
OPT_FLAGS=""
if [[ "\${CONF:-0}" == "1" ]]; then
    SKIP_OPT="-g0 -O0 -fno-lto -fno-data-sections -fno-function-sections"
else
    OPT_FLAGS="-O3 -mguard=cf $init_flags"
    if [[ "\${GC:-1}" != "0" ]]; then
        CLANG_GC="-fdata-sections -ffunction-sections"
    fi
    if [[ "\${LTO:-1}" != "0" ]]; then
        LTO_FLAGS="-flto=thin"
    fi
fi
TARGET_OPTS=()
driver_link=1
if [[ "\$#" == 1 && "\$1" == -v ]]; then driver_link=0; fi
defaults=1
for arg in "\$@"; do
    case "\$arg" in
        -c|-E|-S|-M|-MM|-fsyntax-only|-emit-llvm|--version|-version|-dump*|-print*|--print*|--help*|-r|-###)
            driver_link=0 ;;
        -nostdlib|-nodefaultlibs|-nolibc|*win32-console-wrapper.c*|*mpv.com*)
            defaults=0 ;;
    esac
done
if [[ "\${CONF:-0}" != 1 && -n "\${CI_PGO_CLANG_FLAGS:-}" ]]; then
    if [[ "\$defaults" == 0 ]]; then
        TARGET_OPTS+=(-fno-profile-generate)
    else
        TARGET_OPTS+=(-ffp-contract=on "\$CI_PGO_CLANG_FLAGS")
        if [[ "\$CI_PGO_CLANG_FLAGS" == -fprofile-use=* && " \$* " == *" -c "* ]]; then
            : > "$WORK_DIR/pgo-used-\$CI_PGO_STAGE"
        fi
    fi
fi
# Non-instrumented consumers may still pull instrumented members from lib*.a.
# Resolve only referenced runtime symbols, without instrumenting the consumer.
if [[ "\${CI_PGO_TRAIN:-0}" == 1 && "\$driver_link" == 1 && "\$defaults" == 1 &&
      ( "\${CONF:-0}" == 1 || -z "\${CI_PGO_CLANG_FLAGS:-}" ) ]]; then
    TARGET_OPTS+=(-lclang_rt.profile)
fi
if [[ "${use_ccache}" == "1" && "\${CONF:-0}" != "1" && "\${CCACHE_DISABLE:-0}" != "1" && -n "${CCACHE_BIN}" ]]; then
    exec "${CCACHE_BIN}" "\$PROG" \$LTO_FLAGS \$ARCH_FLAGS "\$@" \$FLAGS \$OPT_FLAGS \$CLANG_GC ${extra_link} \$SKIP_OPT "\${TARGET_OPTS[@]}"
fi
exec "\$PROG" \$LTO_FLAGS \$ARCH_FLAGS "\$@" \$FLAGS \$OPT_FLAGS \$CLANG_GC ${extra_link} \$SKIP_OPT "\${TARGET_OPTS[@]}"
CC_EOF
    chmod 755 "$BIN_DIR/${TARGET_ARCH}-${compiler}"
done
ln -sfn "${TARGET_ARCH}-clang" "$BIN_DIR/${TARGET_ARCH}-cc"

CMAKE_TOOLCHAIN_FILE="$WORK_DIR/toolchain-mingw64.cmake"
cat > "$CMAKE_TOOLCHAIN_FILE" <<CMAKE_EOF
set(CMAKE_SYSTEM_NAME Windows)
set(CMAKE_SYSTEM_PROCESSOR x86_64)
set(CMAKE_C_COMPILER ${BIN_DIR}/${TARGET_ARCH}-clang)
set(CMAKE_CXX_COMPILER ${BIN_DIR}/${TARGET_ARCH}-clang++)
set(CMAKE_RC_COMPILER ${BIN_DIR}/${TARGET_ARCH}-windres)
set(CMAKE_AR ${BIN_DIR}/${TARGET_ARCH}-ar)
set(CMAKE_RANLIB ${BIN_DIR}/${TARGET_ARCH}-ranlib)
set(CMAKE_NM ${BIN_DIR}/${TARGET_ARCH}-nm)
set(CMAKE_OBJCOPY ${BIN_DIR}/${TARGET_ARCH}-objcopy)
set(CMAKE_STRIP ${BIN_DIR}/${TARGET_ARCH}-strip)
set(CMAKE_PREFIX_PATH ${PREFIX})
set(CMAKE_FIND_ROOT_PATH ${PREFIX} ${SYSROOT_DIR})
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
set(PKG_CONFIG_EXECUTABLE ${BIN_DIR}/${TARGET_ARCH}-pkg-config)
CMAKE_EOF

MESON_CROSS_FILE="$WORK_DIR/meson-mingw64.ini"
cat > "$MESON_CROSS_FILE" <<MESON_EOF
[binaries]
c = '${BIN_DIR}/${TARGET_ARCH}-clang'
cpp = '${BIN_DIR}/${TARGET_ARCH}-clang++'
ar = '${BIN_DIR}/${TARGET_ARCH}-ar'
strip = '${BIN_DIR}/${TARGET_ARCH}-strip'
windres = '${BIN_DIR}/${TARGET_ARCH}-windres'
pkg-config = '${BIN_DIR}/${TARGET_ARCH}-pkg-config'

[built-in options]
pkg_config_path = ['${PREFIX}/lib/pkgconfig', '${PREFIX}/share/pkgconfig']

[host_machine]
system = 'windows'
cpu_family = 'x86_64'
cpu = 'x86_64'
endian = 'little'
MESON_EOF

export PATH="$BIN_DIR:$CLANG_ROOT/bin:$PATH"
export PKG_CONFIG_PATH=""
export PKG_CONFIG_LIBDIR="$PREFIX/lib/pkgconfig:$PREFIX/share/pkgconfig"
export PKG_CONFIG_SYSROOT_DIR=""
export TARGET_ARCH RUST_TARGET_TRIPLE GCC_ARCH LICENSE PROFILE CHANNEL
export PREFIX CMAKE_TOOLCHAIN_FILE MESON_CROSS_FILE HOST_CC HOST_CXX JOBS LTO_JOBS THINLTO_JOBS="$LTO_JOBS"
export STAGE_FFMPEG STAGE_MPV WORK_DIR SCRIPT_DIR REPO_ROOT

# Resolve immutable package revisions once if not supplied by CI.
if [[ -z "$PINNED_MANIFEST" ]]; then
    PINNED_MANIFEST="$WORK_DIR/pinned.json"
    python3 -B "$SCRIPT_DIR/manifest_tool.py" resolve-commits \
        --manifest "$MANIFEST_PATH" \
        --profile "$PROFILE" \
        --channel "$CHANNEL" \
        --license "$LICENSE" \
        --repo-root "$REPO_ROOT" \
        --ffmpeg-ref "$FFMPEG_REF" \
        --mpv-ref "$MPV_REF" \
        --out "$PINNED_MANIFEST"
fi

if [[ ! -s "$PINNED_MANIFEST" ]]; then
    echo "ERROR: Pinned manifest not found or empty: $PINNED_MANIFEST" >&2
    exit 1
fi

read -r MANIFEST_SHA256 RESOLVED_FFMPEG_REF RESOLVED_FFMPEG_COMMIT < <(
    python3 -c '
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
print(d["manifest_sha256"], d["ffmpeg_ref"], d["ffmpeg_commit"])
' "$PINNED_MANIFEST"
)

log "Build engine | clang=${CLANG_VER} arch=${GCC_ARCH} profile=${PROFILE} channel=${CHANNEL} license=${LICENSE} jobs=${JOBS} lto_jobs=${LTO_JOBS} tier=${AUTO_VM_TIER}"
log "FFmpeg=${RESOLVED_FFMPEG_REF} (${RESOLVED_FFMPEG_COMMIT}) | manifest_sha256=${MANIFEST_SHA256}"

sanitize_and_verify_pkgconfig() {
    local stage_pkg="$1"
    python3 - "$PREFIX" "$BIN_DIR/${TARGET_ARCH}-pkg-config" "$stage_pkg" <<'PY_PC_VERIFY'
from pathlib import Path
import shlex
import subprocess
import sys

prefix = Path(sys.argv[1])
pkgconf = sys.argv[2]
stage_pkg = sys.argv[3]
pc_files = []
for sub in ("lib/pkgconfig", "share/pkgconfig"):
    d = prefix / sub
    if d.is_dir():
        pc_files.extend(sorted(d.glob("*.pc")))

for pc in pc_files:
    txt = pc.read_text(encoding="utf-8", errors="replace")
    new_txt = txt.replace("-lstdc++", "-lc++ -lc++abi")
    if new_txt != txt:
        pc.write_text(new_txt, encoding="utf-8", newline="\n")
    name = pc.stem
    res = subprocess.run([pkgconf, "--cflags", "--libs", name], capture_output=True, text=True)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise SystemExit(f"ERROR: [{stage_pkg}] pkg-config validation failed for {pc.name}: {detail}")
    prefix_str = str(prefix)
    for tok in shlex.split(res.stdout):
        if tok.startswith("-I") and len(tok) > 2:
            inc_dir = tok[2:]
            if inc_dir == prefix_str or inc_dir.startswith(prefix_str + "/"):
                if not Path(inc_dir).is_dir():
                    raise SystemExit(
                        f"ERROR: [{stage_pkg}] {pc.name} references missing include dir: {inc_dir}"
                    )
PY_PC_VERIFY
}

# Build every declarative stage in DAG order.
python3 -B "$SCRIPT_DIR/manifest_tool.py" list-stages --pinned "$PINNED_MANIFEST" \
    --manifest "$MANIFEST_PATH" --repo-root "$REPO_ROOT" --profile "$PROFILE" \
    --channel "$CHANNEL" --license "$LICENSE" --ffmpeg-ref "$FFMPEG_REF" --mpv-ref "$MPV_REF" \
    > "$WORK_DIR/stages.tsv"
if [[ -n "$LOCAL_PRODUCT" ]]; then
    for required in fdk-aac mpeghdec ffmpeg; do
        grep -q "^$required"$'\t' "$WORK_DIR/stages.tsv" || exit 2
    done
    last="$(tail -1 "$WORK_DIR/stages.tsv" | cut -f1)"
    [[ ( "$LOCAL_PRODUCT" == ffmpeg && "$last" == ffmpeg ) ||
       ( "$LOCAL_PRODUCT" != ffmpeg && "$last" == mpv ) ]] || exit 2
fi
source "$SCRIPT_DIR/build-options.sh"
export SOURCE_EVIDENCE
SOURCE_EVIDENCE="$(mktemp -d "$WORK_DIR/source-evidence.XXXXXXXX")"
SOURCE_ARGS=(--pinned "$PINNED_MANIFEST" --manifest "$MANIFEST_PATH" --repo-root "$REPO_ROOT"
    --profile "$PROFILE" --channel "$CHANNEL" --license "$LICENSE" --ffmpeg-ref "$FFMPEG_REF"
    --mpv-ref "$MPV_REF" --evidence-dir "$SOURCE_EVIDENCE" --arch "$GCC_ARCH" --stamp "$STAMP")
record_source_patch() {
    python3 -B "$SCRIPT_DIR/source_evidence.py" patch "$SOURCE_EVIDENCE" "$PKG_NAME" "$STAGE_SOURCE"
}
export -f record_source_patch
PGO_PACKAGES=""
export CI_PGO_TRAIN="$PGO_TRAIN"
if [[ "$PGO_TRAIN" == 1 ]]; then
    # Only pgo_train.py overrides this path with per-workload raw filenames.
    export LLVM_PROFILE_FILE="probe-%p-%m.profraw"
    OPT_PROFILE=train
    PGO_FLAG=-fprofile-generate
    if [[ "$GCC_ARCH" == x86-64-v3 ]]; then
        PYTHONPATH="$SCRIPT_DIR" python3 -B -c 'import pgo_train; raise SystemExit(0 if pgo_train.host_supports_avx2() else "AVX2 required for v3 training")'
    fi
elif [[ -n "$PGO_DIR" ]]; then
    python3 -B "$SCRIPT_DIR/pgo_release.py" verify-manifest --dir "$PGO_DIR" \
        --sums-file "$PGO_DIR/SHA256SUMS-pgo.txt" --metadata-file "$PGO_DIR/pgo-metadata.json" \
        --repo "${REPO_URL#https://github.com/}" --expected-clang-ver "$CLANG_VER" \
        --expected-toolchain-digest "$TOOLCHAIN_DIGEST"
    OPT_PROFILE=pgo
    PGO_FLAG="-fprofile-use=$PGO_DIR/pgo-clang-$GCC_ARCH.profdata"
fi
if [[ -n "$PGO_FLAG" ]]; then
    policy_args=()
    if [[ "$LOCAL_PRODUCT" == ffmpeg ]]; then policy_args+=(--ffmpeg-only); fi
    PGO_PACKAGES="$(python3 -B "$SCRIPT_DIR/target_policy.py" --pgo-stages "$WORK_DIR/stages.tsv" "${policy_args[@]}")"
    log "PGO mode=$OPT_PROFILE stages=$PGO_PACKAGES"
fi
mapfile -t STAGE_LINES < "$WORK_DIR/stages.tsv"
for line in "${STAGE_LINES[@]}"; do
    IFS=$'\t' read -r pkg stage_rel pkg_ref <<< "$line"
    stage_path="$REPO_ROOT/$stage_rel"
    pkg_src="$SRC_ROOT/$pkg"
    pkg_build="$BUILD_ROOT/$pkg"
    rm -rf "$pkg_build"
    mkdir -p "$pkg_build"

    log "Stage: ${pkg} (${stage_rel})"
    engine_phase_begin "$pkg" "$pkg_build"
    python3 -B "$SCRIPT_DIR/manifest_tool.py" fetch \
        "${SOURCE_ARGS[@]}" \
        --package "$pkg" \
        --dest "$pkg_src"

    if [[ "$pkg" == "ffmpeg" || "$pkg" == "mpv" ]]; then
        export CI_LINK_METRICS="$SCRIPT_DIR/build_metrics.py"
        export CI_LINK_PHASE="$pkg"
        export CI_LINK_TRACE="$ENGINE_ACTIVE_LINK_TRACE"
    else
        unset CI_LINK_METRICS CI_LINK_PHASE CI_LINK_TRACE
    fi

    (
        export SRC_DIR="$pkg_src"
        export STAGE_SOURCE="$pkg_src"
        export BUILD_DIR="$pkg_build"
        export PKG_NAME="$pkg" PKG_REF="$pkg_ref"
        stage_options "$pkg"
        bash "$stage_path"
    )
    python3 -B "$SCRIPT_DIR/source_evidence.py" finish "$SOURCE_EVIDENCE" "$pkg" "$pkg_src"
    unset CI_LINK_METRICS CI_LINK_PHASE CI_LINK_TRACE
    sanitize_and_verify_pkgconfig "$pkg"
    if [[ "$PROFILE" == full || "$pkg" == zlib ]]; then
        collect_notices "$pkg" "$pkg_src" "$NOTICE_DIR/$pkg"
    fi
    engine_phase_end
    rm -rf "$pkg_build" "$pkg_src"
done

# Emit revisions.json and GPLv3 compliance bundles.
if [[ -z "$TOOLCHAIN_DIGEST" ]]; then
    TOOLCHAIN_DIGEST="sha256:0000000000000000000000000000000000000000000000000000000000000000"
    log "WARNING: --toolchain-digest not provided; using placeholder digest for local dev run."
fi
REVISIONS_JSON="$WORK_DIR/revisions.json"
python3 -B "$SCRIPT_DIR/manifest_tool.py" write-revisions \
    "${SOURCE_ARGS[@]}" \
    --out "$REVISIONS_JSON" \
    --clang-version "$CLANG_VER" \
    --repo-sha "$REPO_SHA" \
    --toolchain-digest "$TOOLCHAIN_DIGEST"

if [[ "$LICENSE" == "gpl" ]]; then
    REPO_LICENSE_FILE="$REPO_ROOT/licenses/GPL-3.0.txt"
else
    REPO_LICENSE_FILE="$REPO_ROOT/licenses/NONFREE.txt"
fi
products=(ffmpeg mpv)
if [[ -n "$LOCAL_PRODUCT" && "$LOCAL_PRODUCT" != both ]]; then products=("$LOCAL_PRODUCT"); fi
for product in "${products[@]}"; do
    python3 -B "$SCRIPT_DIR/bundle_licenses.py" \
        --src-dir "$NOTICE_DIR" --repo-license "$REPO_LICENSE_FILE" \
        --revisions "$REVISIONS_JSON" --out-dir "$WORK_DIR/stage-$product" \
        --package "$product" --license "$LICENSE" --repo-url "$REPO_URL" --repo-sha "$REPO_SHA"
done

# Verify staged binaries (PE32+, GUARD_CF, zero stray DLLs, GPLv3 license, Wine64 smoke).
VERIFY_SMOKE_ARGS=()
VERIFY_PROFILE_ARGS=(--opt-profile "$OPT_PROFILE"
    --thinlto-import-flags="$THIN_IMPORT_FLAGS" --pgo-packages "$PGO_PACKAGES")
if [[ "$PROFILE" == full ]]; then
    VERIFY_PROFILE_ARGS+=(--mingw-prefix "$PREFIX" --expect-wave3)
    if [[ "$LICENSE" == gpl ]]; then VERIFY_PROFILE_ARGS+=(--expect-suite); fi
    if [[ "$LOCAL_PRODUCT" != ffmpeg ]]; then
        VERIFY_PROFILE_ARGS+=(--expect-curated-shaders --expect-player-suite
            --libmpv-probe "$WORK_DIR/mpv-client-smoke.exe")
        python3 -B "$SCRIPT_DIR/sync_mpv_shaders.py" --mpv-dir "$STAGE_MPV" \
            --mode Official --skip-input-plus --export-licenses-dir "$STAGE_MPV/LICENSES/shaders"
        cp "$SCRIPT_DIR/Sync-MpvShaders.ps1" "$STAGE_MPV/"
        cp "$REPO_ROOT/packages/README-MPV-SHADERS.txt" "$STAGE_MPV/"
    fi
    sccache --show-stats | tee "$WORK_DIR/sccache-stats.txt"
    awk '/^(Cache hits |Cache misses |Cache hit rate |Non-cacheable calls )/ {
        print "[sccache]", $0
    }' "$WORK_DIR/sccache-stats.txt"
fi
if [[ "$SKIP_SMOKE" -eq 0 ]]; then
    VERIFY_SMOKE_ARGS+=(--smoke)
fi
if [[ "$REQUIRE_SMOKE" -eq 1 ]]; then
    VERIFY_SMOKE_ARGS+=(--require-smoke)
fi

engine_phase_begin "verify-stage"
for product in "${products[@]}"; do
    python3 -B "$SCRIPT_DIR/verify_build.py" \
        --target "$WORK_DIR/stage-$product" --package "$product" \
        --license "$LICENSE" --profile "$PROFILE" "${VERIFY_PROFILE_ARGS[@]}" \
        --config-mak "$WORK_DIR/ffmpeg-config.mak" --gcc-arch "clang-${GCC_ARCH}" \
        --ffmpeg-ref "$RESOLVED_FFMPEG_REF" --ffmpeg-commit "$RESOLVED_FFMPEG_COMMIT" \
        --manifest-sha256 "$MANIFEST_SHA256" --toolchain-digest "$TOOLCHAIN_DIGEST" \
        "${VERIFY_SMOKE_ARGS[@]}"
done
engine_phase_end

if [[ "$PGO_TRAIN" == 1 ]]; then
    # Training artifacts never enter the executable release path.
    engine_phase_begin pgo-training
    mkdir -p "$WORK_DIR/training"
    cp "$STAGE_FFMPEG"/{ffmpeg,ffprobe}.exe "$STAGE_MPV/mpv.exe" "$WORK_DIR/training/"
    train_args=()
    if [[ "$GCC_ARCH" == x86-64-v3 ]]; then train_args+=(--require-avx2); fi
    python3 -B "$SCRIPT_DIR/pgo_train.py" --bin-dir "$WORK_DIR/training" --lib-dir "$PREFIX/lib" \
        --raw-dir "$WORK_DIR/profile-raw" --llvm-profdata "$CLANG_ROOT/bin/llvm-profdata" \
        --out-profdata "$OUT_DIR/pgo-clang-$GCC_ARCH.profdata" "${train_args[@]}"
    cp "$REVISIONS_JSON" "$OUT_DIR/"
    python3 -B "$SCRIPT_DIR/pgo_release.py" describe --dir "$OUT_DIR" \
        --arch "$GCC_ARCH" --toolchain-lock "$REPO_ROOT/toolchain.lock.json" --auto-init-flags="$AUTO_INIT_FLAGS"
    engine_phase_end
    exit 0
fi

if [[ "$OPT_PROFILE" == pgo ]]; then
    for target in ${PGO_PACKAGES//,/ }; do
        [[ -f "$WORK_DIR/pgo-used-$target" ]] || { echo "No profile-use compile for $target" >&2; exit 1; }
    done
    log "Profile-use compile argv confirmed for $PGO_PACKAGES"
    sha256sum "$PGO_DIR/pgo-clang-$GCC_ARCH.profdata"
fi

# Package independent ZIP archives + sidecar revisions.json + SHA256SUMS.txt.
archives=()
pairs=()
for product in "${products[@]}"; do
    archive="$product-${LICENSE}-win64-clang-${GCC_ARCH}-cfg-${STAMP}.zip"
    archives+=("$archive")
    pairs+=("$WORK_DIR/stage-$product" "$OUT_DIR/$archive")
done
python3 - "${pairs[@]}" <<'PY_ZIP'
from pathlib import Path
import sys
import zipfile

pairs = zip(map(Path, sys.argv[1::2]), map(Path, sys.argv[2::2]))
for src_dir, out_zip in pairs:
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(src_dir.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(src_dir).as_posix())
    print(f"[pack] Wrote {out_zip} ({out_zip.stat().st_size} bytes)")
PY_ZIP

cp -f "$REVISIONS_JSON" "$OUT_DIR/revisions.json"
(cd "$OUT_DIR" && sha256sum "${archives[@]}" > SHA256SUMS.txt)
cat "$OUT_DIR/SHA256SUMS.txt"

# Re-verify each packaged ZIP (Zip Slip / CRC / checksum / PE / license).
for index in "${!products[@]}"; do
    python3 -B "$SCRIPT_DIR/verify_build.py" \
        --target "$OUT_DIR/${archives[index]}" --package "${products[index]}" \
        --license "$LICENSE" --profile "$PROFILE" "${VERIFY_PROFILE_ARGS[@]}" \
        --verify-existing-sums --no-report
done

if [[ -n "$CCACHE_BIN" ]]; then
    log "[ccache] stats summary"
    CCACHE_DIR="$CCACHE_DIR" "$CCACHE_BIN" --show-stats || true
fi
emit_engine_phase_summary
log "$PROFILE build complete: $OUT_DIR (${archives[*]})"
