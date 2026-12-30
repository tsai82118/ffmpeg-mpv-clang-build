#!/usr/bin/env bash
set -Eeuo pipefail

# Clean-room MIT standalone builder for LLVM/Clang (optional 2-stage IR PGO)
# + Dual MinGW-w64 Sysroots (x86-64-v3 & x86-64) + compiler-rt (builtins + profile)
# + libc++ + cppwinrt + Rust + cargo-c + sccache.
# Standalone builder; zero external build-recipe repo required.

export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

LLVM_REPO_URL="https://github.com/llvm/llvm-project.git"
MINGW_REPO_URL="https://github.com/mingw-w64/mingw-w64.git"
CPPWINRT_REPO_URL="https://github.com/microsoft/cppwinrt.git"
WINMD_URL="https://github.com/microsoft/windows-rs/raw/master/crates/libs/default/Windows.winmd"
CARGO_C_URL="https://github.com/lu-zero/cargo-c/releases/latest/download/cargo-c-x86_64-unknown-linux-musl.tar.gz"
SCCACHE_REPO_URL="https://github.com/mozilla/sccache.git"
TARGET_ARCH="x86_64-w64-mingw32"
RUST_TARGET_TRIPLE="x86_64-pc-windows-gnu"

OUT_DIR="/opt/toolchain"
WORK_DIR="/tmp/toolchain-work"
JOBS="$(nproc)"
SEED_CACHE_DIR=""
HEARTBEAT_INTERVAL="${CI_HEARTBEAT_INTERVAL:-90}"
CLEANUP=1
LOCK_FILE=""
TRACK_UPSTREAM=0
REQUESTED_CLANG_VER=""
REQUESTED_LLVM_REF=""
REQUESTED_MINGW_REF=""
REQUESTED_RUST_TOOLCHAIN=""
REQUESTED_SCCACHE_VER=""
ENABLE_CPPWINRT=1
HOST_PGO_MODE="off"
HOST_PGO_OUT=""
HOST_PGO_PROFDATA=""

show_help() {
cat <<'EOF'
Standalone LLVM/Clang + Dual MinGW-w64 Sysroots (x86-64-v3 & x86-64) + Rust + sccache Builder
=============================================================================================

Usage:
  bash scripts/build-toolchain.sh [options]

Options:
  --out-dir <dir>              Destination toolchain directory               [/opt/toolchain]
  --work-dir <dir>             Temporary build workspace                     [/tmp/toolchain-work]
  --jobs <N>                   Parallel ninja/make jobs                      [nproc]
  --seed-cache-dir <dir>       Optional folder with prebuilt .tar.zst        [none]
                               toolchain archives to skip compilation
  --use-lock <file>            Pin toolchain components from JSON lock
  --track-upstream             Follow latest stable upstream releases
  --clang-version <N|latest>   Optional target Clang major or 'latest'
  --llvm-ref <ref>             Explicit llvm-project tag, branch, or SHA     [latest stable]
  --mingw-ref <ref>            Explicit mingw-w64 tag, branch, or SHA        [latest stable]
  --rust-toolchain <name>      Explicit Rust toolchain name                  [stable]
  --sccache-version <vX.Y.Z>   Explicit sccache release tag                  [latest stable]
  --no-cppwinrt                Skip building cppwinrt and WinRT headers
  --host-pgo-mode <mode>       Host Clang 2-stage IR PGO: off|train|use      [off]
  --host-pgo-out <file>        Output merged .profdata path (mode=train)
  --host-pgo-profdata <file>   Input merged .profdata path (mode=use)
  --heartbeat <sec>            VM/sub-build monitor interval seconds         [90]
                               (0 disables background monitor)
  --no-cleanup                 Keep --work-dir after completion
  -h, --help                   Show this help and exit
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --out-dir) OUT_DIR="$2"; shift 2 ;;
        --work-dir) WORK_DIR="$2"; shift 2 ;;
        --jobs) JOBS="$2"; shift 2 ;;
        --seed-cache-dir) SEED_CACHE_DIR="$2"; shift 2 ;;
        --clang-version) REQUESTED_CLANG_VER="$2"; shift 2 ;;
        --llvm-ref) REQUESTED_LLVM_REF="$2"; shift 2 ;;
        --mingw-ref) REQUESTED_MINGW_REF="$2"; shift 2 ;;
        --rust-toolchain) REQUESTED_RUST_TOOLCHAIN="$2"; shift 2 ;;
        --sccache-version) REQUESTED_SCCACHE_VER="$2"; shift 2 ;;
        --no-cppwinrt) ENABLE_CPPWINRT=0; shift ;;
        --host-pgo-mode) HOST_PGO_MODE="$2"; shift 2 ;;
        --host-pgo-out) HOST_PGO_OUT="$2"; shift 2 ;;
        --host-pgo-profdata) HOST_PGO_PROFDATA="$2"; shift 2 ;;
        --heartbeat) HEARTBEAT_INTERVAL="$2"; shift 2 ;;
        --no-cleanup) CLEANUP=0; shift ;;
        --use-lock) LOCK_FILE="$2"; shift 2 ;;
        --track-upstream) TRACK_UPSTREAM=1; shift ;;
        -h|--help) show_help; exit 0 ;;
        *) echo "Unknown arg: $1" >&2; exit 2 ;;
    esac
done

log() { printf '\n==> [toolchain] %s\n' "$*"; }

case "$HOST_PGO_MODE" in
    off|train|use) ;;
    *) echo "ERROR: Invalid --host-pgo-mode '${HOST_PGO_MODE}' (expected off, train, or use)." >&2; exit 2 ;;
esac
if [[ "$HOST_PGO_MODE" == "train" && -z "$HOST_PGO_OUT" ]]; then
    echo "ERROR: --host-pgo-out is required when --host-pgo-mode train." >&2
    exit 2
fi
if [[ "$HOST_PGO_MODE" == "use" ]]; then
    if [[ -z "$HOST_PGO_PROFDATA" || ! -s "$HOST_PGO_PROFDATA" ]]; then
        echo "ERROR: --host-pgo-profdata must point to an existing non-empty .profdata file when --host-pgo-mode use." >&2
        exit 2
    fi
    HOST_PGO_PROFDATA_ABS="$(realpath "$HOST_PGO_PROFDATA")"
    HOST_BOLT="$(command -v llvm-bolt || true)"
    HOST_MERGE_FDATA="$(command -v merge-fdata || true)"
    HOST_PROFDATA_READER="$(command -v llvm-profdata || true)"
    for tool in "$HOST_BOLT" "$HOST_MERGE_FDATA" "$HOST_PROFDATA_READER"; do
        [[ -x "$tool" ]] || { echo "Missing native BOLT, merge-fdata or llvm-profdata" >&2; exit 1; }
    done
fi

# Capture Linux host compilers BEFORE prepending $CLANG_ROOT/bin to PATH so host tools
# (gendef, widl, cppwinrt) never accidentally pick the newly built MinGW-defaulting Clang.
HOST_CC="$(command -v clang || true)"
HOST_CXX="$(command -v clang++ || true)"
if [[ -z "$HOST_CC" || -z "$HOST_CXX" ]]; then
    echo "ERROR: Host clang and clang++ are required in PATH." >&2
    exit 1
fi

if [[ -n "$LOCK_FILE" && "$TRACK_UPSTREAM" -eq 1 ]]; then
    echo "ERROR: --use-lock and --track-upstream are mutually exclusive." >&2
    exit 2
fi
if [[ -n "$LOCK_FILE" && "$HOST_PGO_MODE" == "train" ]]; then
    echo "ERROR: --use-lock cannot be combined with --host-pgo-mode train." >&2
    exit 2
fi
if [[ -n "$LOCK_FILE" && ( -n "$REQUESTED_CLANG_VER" || -n "$REQUESTED_LLVM_REF" || -n "$REQUESTED_MINGW_REF" || -n "$REQUESTED_RUST_TOOLCHAIN" || -n "$REQUESTED_SCCACHE_VER" ) ]]; then
    echo "ERROR: --use-lock cannot be combined with explicit version/ref overrides." >&2
    exit 2
fi

validate_git_ref() {
    local ref="$1" label="$2"
    if [[ -z "$ref" ]]; then
        echo "ERROR: Empty ${label}." >&2
        exit 2
    fi
    if [[ ! "$ref" =~ ^[A-Za-z0-9._/-]{1,128}$ ]] \
        || [[ "$ref" == -* || "$ref" == /* || "$ref" == .* || "$ref" == */ || "$ref" == *. ]] \
        || [[ "$ref" == *..* || "$ref" == *//* || "$ref" == *'@{'* || "$ref" == *.lock* ]]; then
        echo "ERROR: Invalid ${label} '${ref}'." >&2
        exit 2
    fi
}

LOCK_LLVM_COMMIT=""
LOCK_MINGW_COMMIT=""
LOCK_CLANG_VER=""
LOCK_CLANG_FULL_VERSION=""
LOCK_RUST_TOOLCHAIN=""
LOCK_SCCACHE_VER=""
LOCK_FINGERPRINT=""
if [[ -n "$LOCK_FILE" ]]; then
    LOCK_LINES="$(python3 - "$LOCK_FILE" <<'PY_LOCK'
import json, re, sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
fields = {
    "clang_version": str(data.get("clang_version", "")),
    "clang_full_version": str(data.get("clang_full_version", "")),
    "llvm_commit": str(data.get("llvm_commit", "")).lower(),
    "rust_toolchain": str(data.get("rust_toolchain", "")),
    "mingw_commit": str(data.get("mingw_commit", "")).lower(),
    "sccache_version": str(data.get("sccache_version", "")),
}
sha_re = r"(?:[0-9a-f]{40}|[0-9a-f]{64})"
if not re.fullmatch(r"ghcr\.io/[a-z0-9._/-]+", str(data.get("image_repo", ""))):
    raise SystemExit("ERROR: toolchain lock image_repo is invalid")
if not re.fullmatch(r"sha256:[0-9a-f]{64}", str(data.get("image_digest", ""))):
    raise SystemExit("ERROR: toolchain lock image_digest must be sha256:<64 lowercase hex characters>")
if not re.fullmatch(r"[0-9]{1,3}", fields["clang_version"]):
    raise SystemExit("ERROR: toolchain lock clang_version must be 1-3 decimal digits")
if not re.fullmatch(r"[0-9]{1,3}\.[0-9]+\.[0-9]+", fields["clang_full_version"]):
    raise SystemExit("ERROR: toolchain lock clang_full_version must be major.minor.patch")
if fields["clang_full_version"].split(".", 1)[0] != fields["clang_version"]:
    raise SystemExit("ERROR: toolchain lock clang_full_version major does not match clang_version")
if not re.fullmatch(sha_re, fields["llvm_commit"]):
    raise SystemExit("ERROR: toolchain lock llvm_commit must be a full 40- or 64-character hex SHA")
if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", fields["rust_toolchain"]):
    raise SystemExit("ERROR: toolchain lock rust_toolchain is invalid")
if fields["mingw_commit"] and not re.fullmatch(sha_re, fields["mingw_commit"]):
    raise SystemExit("ERROR: toolchain lock mingw_commit must be a full 40- or 64-character hex SHA when present")
if fields["sccache_version"] and not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", fields["sccache_version"]):
    raise SystemExit("ERROR: toolchain lock sccache_version must match vX.Y.Z when present")
print("\n".join(fields[k] for k in ("clang_version", "clang_full_version", "llvm_commit", "rust_toolchain", "mingw_commit", "sccache_version")))
PY_LOCK
)" || exit 2
    mapfile -t LOCK_FIELDS <<< "$LOCK_LINES"
    LOCK_CLANG_VER="${LOCK_FIELDS[0]}"
    LOCK_CLANG_FULL_VERSION="${LOCK_FIELDS[1]}"
    LOCK_LLVM_COMMIT="${LOCK_FIELDS[2]}"
    LOCK_RUST_TOOLCHAIN="${LOCK_FIELDS[3]}"
    LOCK_MINGW_COMMIT="${LOCK_FIELDS[4]:-}"
    LOCK_SCCACHE_VER="${LOCK_FIELDS[5]:-}"
    LOCK_FINGERPRINT="$(sha256sum "$LOCK_FILE" | awk '{print $1}')"
fi

if [[ -f "$SCRIPT_DIR/ci_heartbeat.sh" ]]; then
    source "$SCRIPT_DIR/ci_heartbeat.sh"
else
    start_ci_heartbeat() { :; }
    stop_ci_heartbeat() { :; }
fi

CI_CURRENT_PHASE="init"
CI_ERROR_LINE=""
TOOLCHAIN_PHASE_LOG=""
TOOLCHAIN_ACTIVE_PHASE=""
TOOLCHAIN_ACTIVE_NINJA=""
TOOLCHAIN_ACTIVE_SNAPSHOT=""
TOOLCHAIN_ACTIVE_LINK_TRACE=""
LINK_MEASURE_LAUNCHER=""

toolchain_phase_end() {
    if [[ -z "$TOOLCHAIN_ACTIVE_PHASE" ]]; then
        return 0
    fi
    stop_ci_heartbeat
    if [[ -f "$SCRIPT_DIR/build_metrics.py" ]]; then
        python3 -B "$SCRIPT_DIR/build_metrics.py" finish \
            "$TOOLCHAIN_ACTIVE_PHASE" \
            "${TOOLCHAIN_ACTIVE_NINJA:-$WORK_DIR}" \
            "$TOOLCHAIN_ACTIVE_SNAPSHOT" \
            --link-trace "$TOOLCHAIN_ACTIVE_LINK_TRACE" \
            --phase-log "$TOOLCHAIN_PHASE_LOG" || true
    fi
    [[ -z "$TOOLCHAIN_ACTIVE_LINK_TRACE" ]] || rm -f -- "$TOOLCHAIN_ACTIVE_LINK_TRACE" || true
    TOOLCHAIN_ACTIVE_PHASE=""
    TOOLCHAIN_ACTIVE_NINJA=""
    TOOLCHAIN_ACTIVE_SNAPSHOT=""
    TOOLCHAIN_ACTIVE_LINK_TRACE=""
}

toolchain_phase_begin() {
    local phase="$1" ninja_dir="${2:-}"
    if [[ -n "$TOOLCHAIN_ACTIVE_PHASE" ]]; then
        toolchain_phase_end
    fi
    CI_CURRENT_PHASE="$phase"
    TOOLCHAIN_ACTIVE_PHASE="$phase"
    TOOLCHAIN_ACTIVE_NINJA="$ninja_dir"
    TOOLCHAIN_ACTIVE_LINK_TRACE=""
    if [[ -d "$WORK_DIR" ]]; then
        TOOLCHAIN_ACTIVE_LINK_TRACE="$(mktemp "$WORK_DIR/.ci-links-${phase}.XXXXXXXX")" || TOOLCHAIN_ACTIVE_LINK_TRACE=""
    fi
    start_ci_heartbeat "$WORK_DIR" "$HEARTBEAT_INTERVAL" "tc:${phase}"
    TOOLCHAIN_ACTIVE_SNAPSHOT=""
    if [[ -f "$SCRIPT_DIR/build_metrics.py" ]]; then
        TOOLCHAIN_ACTIVE_SNAPSHOT="$(python3 -B "$SCRIPT_DIR/build_metrics.py" start "$phase" "$ninja_dir" 2>/dev/null || true)"
    fi
}

emit_toolchain_phase_summary() {
    if [[ -n "$TOOLCHAIN_PHASE_LOG" && -f "$TOOLCHAIN_PHASE_LOG" ]]; then
        if [[ -f "$SCRIPT_DIR/build_metrics.py" ]]; then
            python3 -B "$SCRIPT_DIR/build_metrics.py" phase-summary "$TOOLCHAIN_PHASE_LOG" || true
        fi
        rm -f -- "$TOOLCHAIN_PHASE_LOG" || true
        TOOLCHAIN_PHASE_LOG=""
    fi
}

on_toolchain_exit() {
    local rc="$1" line="${CI_ERROR_LINE:-$2}"
    trap - ERR EXIT
    if (( rc != 0 )); then
        set +e
    fi
    if [[ -n "$TOOLCHAIN_ACTIVE_PHASE" ]]; then
        toolchain_phase_end || true
    fi
    stop_ci_heartbeat
    emit_toolchain_phase_summary
    [[ -z "$TOOLCHAIN_ACTIVE_LINK_TRACE" ]] || rm -f -- "$TOOLCHAIN_ACTIVE_LINK_TRACE" || true
    [[ -z "$LINK_MEASURE_LAUNCHER" ]] || rm -f -- "$LINK_MEASURE_LAUNCHER" || true
    if (( rc != 0 )); then
        printf '\n[ci-failure] stage=toolchain:%s file=build-toolchain.sh line=%s exit_code=%s\n' \
            "$CI_CURRENT_PHASE" "$line" "$rc" >&2
        if [[ -f "$SCRIPT_DIR/build_diagnostics.py" ]]; then
            python3 -B "$SCRIPT_DIR/build_diagnostics.py" resources "$WORK_DIR" "" >&2 || true
        fi
    fi
    exit "$rc"
}

trap 'CI_ERROR_LINE=${CI_ERROR_LINE:-$LINENO}' ERR
trap 'on_toolchain_exit $? $LINENO' EXIT

relocate_clang_symlinks() {
    local bin_dir="$1"
    python3 - "$bin_dir" <<'FIXSYM'
import os
import re
import shutil
import sys
from pathlib import Path

bdir = Path(sys.argv[1])
if not bdir.is_dir():
    sys.exit(0)
fixed = 0
for p in sorted(bdir.iterdir()):
    if p.is_symlink():
        target = os.readlink(p)
        m = re.match(r'^.*/clang_root[^/]*/bin/([^/]+)$', target)
        cand_name = m.group(1) if m else (Path(target).name if not p.exists() else "")
        if cand_name and (bdir / cand_name).exists() and target != cand_name:
            p.unlink()
            p.symlink_to(cand_name)
            fixed += 1

pkgconf_bin = shutil.which("pkgconf") or shutil.which("pkg-config")
if pkgconf_bin:
    for wrapper_name in ("x86_64-w64-mingw32-pkgconf", "x86_64-w64-mingw32-pkg-config"):
        wp = bdir / wrapper_name
        if (wp.is_symlink() and not wp.exists()) or not wp.exists():
            if wp.is_symlink():
                wp.unlink()
            wp.symlink_to(pkgconf_bin)
            fixed += 1
if fixed:
    print(f"  Relocated {fixed} cached toolchain symlink(s) to relative targets in {bdir}")
FIXSYM
}

resolve_latest_llvm_tag() {
    git ls-remote --tags --refs "$LLVM_REPO_URL" | python3 -c '
import re, sys
pat = re.compile(r"^refs/tags/llvmorg-(\d+)\.(\d+)\.(\d+)$")
versions = set()
for line in sys.stdin:
    parts = line.split()
    if len(parts) != 2:
        continue
    m = pat.fullmatch(parts[1])
    if m:
        versions.add(tuple(int(x) for x in m.groups()))
if not versions:
    raise SystemExit("ERROR: No stable llvmorg-X.Y.Z tags found upstream.")
latest = sorted(versions)[-1]
print(f"{latest[0]} llvmorg-{latest[0]}.{latest[1]}.{latest[2]}")
'
}

resolve_latest_v_tag() {
    local repo_url="$1"
    git ls-remote --tags --refs "$repo_url" | python3 -c '
import re, sys
pat = re.compile(r"^refs/tags/v(\d+)\.(\d+)\.(\d+)$")
versions = set()
for line in sys.stdin:
    parts = line.split()
    if len(parts) != 2:
        continue
    m = pat.fullmatch(parts[1])
    if m:
        versions.add(tuple(int(x) for x in m.groups()))
if not versions:
    raise SystemExit("ERROR: No stable vX.Y.Z tags found upstream.")
latest = sorted(versions)[-1]
print(f"v{latest[0]}.{latest[1]}.{latest[2]}")
'
}

fetch_sparse_llvm() {
    local dest="$1" ref="$2"
    rm -rf "$dest"
    mkdir -p "$dest"
    git -C "$dest" init
    git -C "$dest" remote add origin "$LLVM_REPO_URL"
    git -C "$dest" sparse-checkout init --cone
    git -C "$dest" sparse-checkout set \
        cmake llvm clang lld libc compiler-rt libcxx libcxxabi libunwind runtimes third-party
    git -C "$dest" fetch --depth 1 --filter=blob:none origin "$ref"
    git -C "$dest" checkout --detach FETCH_HEAD
}

fetch_mingw_src() {
    local dest="$1" ref="$2"
    rm -rf "$dest"
    mkdir -p "$dest"
    git -C "$dest" init
    git -C "$dest" remote add origin "$MINGW_REPO_URL"
    git -C "$dest" fetch --depth 1 --filter=blob:none origin "$ref"
    git -C "$dest" checkout --detach FETCH_HEAD
}

install_cross_wrappers() {
    local arch="$1" sysroot="$2" clang_root="$3"
    local bdir="$clang_root/bin"
    mkdir -p "$bdir" "$sysroot/lib"

    local pair src dst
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
        "llvm-rc:${TARGET_ARCH}-windres" \
        "llvm-addr2line:${TARGET_ARCH}-addr2line"; do
        src="${pair%%:*}"
        dst="${pair#*:}"
        ln -sfn "$src" "$bdir/$dst"
    done

    local pkgconf_bin
    pkgconf_bin="$(command -v pkgconf || command -v pkg-config || true)"
    if [[ -n "$pkgconf_bin" ]]; then
        ln -sfn "$pkgconf_bin" "$bdir/${TARGET_ARCH}-pkg-config"
        ln -sfn "$pkgconf_bin" "$bdir/${TARGET_ARCH}-pkgconf"
    fi

    local compiler clang_compiler driver_mode linker
    for compiler in clang++ g++ c++ clang gcc as; do
        driver_mode=""
        linker=""
        if [[ "$compiler" == "g++" || "$compiler" == "c++" ]]; then
            clang_compiler="clang++"
            driver_mode="--driver-mode=g++ -pthread"
        elif [[ "$compiler" == "clang++" ]]; then
            clang_compiler="clang++"
            driver_mode="--driver-mode=g++"
            linker="-lc++abi"
        else
            clang_compiler="clang"
        fi
        cat > "$bdir/${TARGET_ARCH}-${compiler}" <<WRAP_EOF
#!/usr/bin/env bash
PROG="${clang_root}/bin/${clang_compiler}"
FLAGS="-target ${RUST_TARGET_TRIPLE} ${driver_mode} --sysroot ${sysroot} -fuse-ld=lld --ld-path=${TARGET_ARCH}-ld -Wno-unused-command-line-argument"
ARCH_FLAGS="-march=${arch} -mtune=generic"
SKIP_OPT=""
CLANG_GC=""
LTO_FLAGS=""
OPT_FLAGS=""
if [[ "\${CONF:-}" == "1" ]]; then
    SKIP_OPT="-g0 -O0 -fno-lto -fno-data-sections -fno-function-sections"
else
    OPT_FLAGS="-O3 -mguard=cf"
    if [[ "\${GC:-1}" != "0" ]]; then
        CLANG_GC="-fdata-sections -ffunction-sections"
    fi
    if [[ "\${LTO:-1}" != "0" ]]; then
        LTO_FLAGS="-flto=thin"
    else
        # Keep sysroot runtime objects native even if a subproject adds IPO.
        OPT_FLAGS="\$OPT_FLAGS -fno-lto"
    fi
fi
exec "\$PROG" \$LTO_FLAGS \$ARCH_FLAGS "\$@" \$FLAGS \$OPT_FLAGS \$CLANG_GC ${linker} \$SKIP_OPT
WRAP_EOF
        chmod 755 "$bdir/${TARGET_ARCH}-${compiler}"
    done

    cat > "$bdir/${TARGET_ARCH}-ld" <<LD_EOF
#!/usr/bin/env bash
PROG="${clang_root}/bin/ld.lld"
FLAGS="-m i386pep --thinlto-cache-dir=${sysroot}/thinlto --thinlto-cache-policy=cache_size_bytes=1g:prune_interval=1m"
SKIP_OPT=""
LLD_GC=""
if [[ "\${CONF:-}" == "1" ]]; then
    SKIP_OPT="-O0 --lto-O0 --lto-CGO0 --no-gc-sections --no-guard-cf --build-id=none"
else
    FLAGS="\$FLAGS -O3 --lto-O3 --lto-CGO3 -s -Xlink=-release --no-guard-longjmp --guard-cf"
    if [[ "\${GC:-1}" != "0" ]]; then
        LLD_GC="--gc-sections --icf=safe"
    fi
    if [[ "\${PDB:-}" == "1" ]]; then
        FLAGS="\$FLAGS --pdb="
    fi
fi
LD_EOF
    # Capture the actual command line in Stage 1 only. The distributed
    # wrapper has neither a profiling hook nor a test-mode environment.
    if [[ "$HOST_PGO_MODE" == train ]]; then
        cat >> "$bdir/${TARGET_ARCH}-ld" <<'PROBE_EOF'
if [[ -n "${HOST_PGO_CAPTURE:-}" ]]; then
    printf '%s\0' "$PROG" "$@" $FLAGS $LLD_GC $SKIP_OPT > "$HOST_PGO_CAPTURE"
fi
PROBE_EOF
    fi
    cat >> "$bdir/${TARGET_ARCH}-ld" <<LD_EOF
if [[ "\${CONF:-0}" != "1" && -n "\${CI_LINK_TRACE:-}" && -f "\${CI_LINK_METRICS:-}" ]]; then
    exec python3 -B "\$CI_LINK_METRICS" measure-link "\${CI_LINK_PHASE:-cross}" "\$CI_LINK_TRACE" -- "\$PROG" "\$@" \$FLAGS \$LLD_GC \$SKIP_OPT
fi
exec "\$PROG" "\$@" \$FLAGS \$LLD_GC \$SKIP_OPT
LD_EOF
    chmod 755 "$bdir/${TARGET_ARCH}-ld"
}

mkdir -p "$OUT_DIR" "$WORK_DIR"
if [[ -z "$LOCK_FILE" ]]; then
    rm -f "$OUT_DIR/.toolchain-lock.sha256"
fi
SRC_DIR="$WORK_DIR/src"
RUSTUP_DIR="$OUT_DIR/rustup"
mkdir -p "$SRC_DIR" "$RUSTUP_DIR"
TOOLCHAIN_PHASE_LOG="$(mktemp "$WORK_DIR/.ci-phases.XXXXXXXX")" || TOOLCHAIN_PHASE_LOG=""

# Resolve target LLVM ref, Clang major version, MinGW-w64 ref, Rust toolchain, and sccache version
CLANG_VER=""
LLVM_REF=""
MINGW_REF=""
SCCACHE_VER=""
if [[ -n "$LOCK_FILE" ]]; then
    CLANG_VER="$LOCK_CLANG_VER"
    LLVM_REF="$LOCK_LLVM_COMMIT"
    if [[ -n "$LOCK_MINGW_COMMIT" ]]; then
        MINGW_REF="$LOCK_MINGW_COMMIT"
    else
        MINGW_REF="$(resolve_latest_v_tag "$MINGW_REPO_URL")"
        log "NOTE: Lockfile has no mingw_commit; resolved latest stable MinGW-w64 tag: $MINGW_REF"
    fi
    if [[ -n "$LOCK_SCCACHE_VER" ]]; then
        SCCACHE_VER="$LOCK_SCCACHE_VER"
    else
        SCCACHE_VER="$(resolve_latest_v_tag "$SCCACHE_REPO_URL")"
    fi
else
    if [[ -n "$REQUESTED_MINGW_REF" ]]; then
        MINGW_REF="$REQUESTED_MINGW_REF"
    else
        MINGW_REF="$(resolve_latest_v_tag "$MINGW_REPO_URL")"
        log "Resolved latest stable MinGW-w64 tag: $MINGW_REF"
    fi
    validate_git_ref "$MINGW_REF" "mingw-ref"
    if [[ -n "$REQUESTED_SCCACHE_VER" ]]; then
        SCCACHE_VER="$REQUESTED_SCCACHE_VER"
    else
        SCCACHE_VER="$(resolve_latest_v_tag "$SCCACHE_REPO_URL")"
        log "Resolved latest stable sccache tag: $SCCACHE_VER"
    fi
    if [[ ! "$SCCACHE_VER" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        echo "ERROR: Invalid --sccache-version '${SCCACHE_VER}' (expected vX.Y.Z)." >&2
        exit 2
    fi
    if [[ "$REQUESTED_CLANG_VER" == "latest" || ( -z "$REQUESTED_CLANG_VER" && -z "$REQUESTED_LLVM_REF" ) ]]; then
        read -r RESOLVED_MAJOR RESOLVED_TAG < <(resolve_latest_llvm_tag)
        CLANG_VER="$RESOLVED_MAJOR"
        LLVM_REF="${REQUESTED_LLVM_REF:-$RESOLVED_TAG}"
        log "Resolved latest stable LLVM tag: $RESOLVED_TAG (Clang $CLANG_VER)"
    elif [[ -n "$REQUESTED_CLANG_VER" ]]; then
        if [[ ! "$REQUESTED_CLANG_VER" =~ ^[0-9]{1,3}$ ]]; then
            echo "ERROR: Invalid --clang-version '${REQUESTED_CLANG_VER}' (expected 1-3 decimal digits or 'latest')." >&2
            exit 2
        fi
        CLANG_VER="$REQUESTED_CLANG_VER"
        LLVM_REF="${REQUESTED_LLVM_REF:-release/${CLANG_VER}.x}"
    else
        LLVM_REF="$REQUESTED_LLVM_REF"
        if [[ "$LLVM_REF" =~ ^llvmorg-([0-9]{1,3})\. ]]; then
            CLANG_VER="${BASH_REMATCH[1]}"
        elif [[ "$LLVM_REF" =~ ^release/([0-9]{1,3})\.x$ ]]; then
            CLANG_VER="${BASH_REMATCH[1]}"
        fi
    fi
    validate_git_ref "$LLVM_REF" "llvm-ref"
fi

# If --llvm-ref was e.g. 'main' or a commit SHA without --clang-version, clone first to read LLVM_VERSION_MAJOR.
LLVM_SRC="$SRC_DIR/llvm"
if [[ -z "$CLANG_VER" ]]; then
    log "Sparse-cloning llvm-project at $LLVM_REF to detect LLVM major version"
    fetch_sparse_llvm "$LLVM_SRC" "$LLVM_REF"
    CLANG_VER="$(sed -n 's/^[[:space:]]*set(LLVM_VERSION_MAJOR[[:space:]]*\([0-9]\{1,3\}\)).*/\1/p' "$LLVM_SRC/cmake/Modules/LLVMVersion.cmake" | head -n1)"
fi

if [[ ! "$CLANG_VER" =~ ^[0-9]{1,3}$ ]]; then
    echo "ERROR: Invalid Clang major version '${CLANG_VER}' (expected 1-3 decimal digits)." >&2
    exit 1
fi

RUST_TOOLCHAIN="${LOCK_RUST_TOOLCHAIN:-${REQUESTED_RUST_TOOLCHAIN:-stable}}"
CLANG_ROOT="$OUT_DIR/clang_root"
mkdir -p "$CLANG_ROOT"

if [[ -n "$LOCK_FILE" ]]; then
    HAS_CACHED_TOOLCHAIN=0
    for cached_path in \
        "$CLANG_ROOT/bin/clang" \
        "$OUT_DIR/sysroot-x86-64-v3/.llvm-clang-toolchain-complete" \
        "$OUT_DIR/sysroot-x86-64/.llvm-clang-toolchain-complete" \
        "$RUSTUP_DIR/.cargo/bin/cargo"; do
        if [[ -e "$cached_path" ]]; then
            HAS_CACHED_TOOLCHAIN=1
            break
        fi
    done
    LOCK_MARKER="$OUT_DIR/.toolchain-lock.sha256"
    if [[ "$HAS_CACHED_TOOLCHAIN" -eq 1 ]]; then
        if [[ ! -f "$LOCK_MARKER" ]] || [[ "$(<"$LOCK_MARKER")" != "$LOCK_FINGERPRINT" ]]; then
            echo "ERROR: Existing toolchain cache has no matching lock fingerprint. Use a fresh --out-dir or remove the stale output before building with --use-lock." >&2
            exit 2
        fi
    fi
fi

log "Standalone MIT builder | clang_version: $CLANG_VER | llvm_ref: $LLVM_REF | mingw_ref: $MINGW_REF | host_pgo: $HOST_PGO_MODE | jobs: $JOBS"

# Host Clang PGO preflight (before spending time cloning/building Stage 1 LLVM)
HOST_CLANG_MAJOR=""
HOST_LLVM_PROFDATA=""
if [[ "$HOST_PGO_MODE" == "train" ]]; then
    HOST_CLANG_MAJOR="$("$HOST_CC" --version | sed -n 's/.*clang version \([0-9][0-9]*\).*/\1/p' | head -n1)"
    if [[ ! "$HOST_CLANG_MAJOR" =~ ^[0-9]+$ ]]; then
        echo "ERROR: Could not determine host Clang major version from $HOST_CC." >&2
        exit 1
    fi
    HOST_LLVM_PROFDATA="$(command -v "llvm-profdata-${HOST_CLANG_MAJOR}" || command -v llvm-profdata || true)"
    if [[ -z "$HOST_LLVM_PROFDATA" ]]; then
        echo "ERROR: llvm-profdata-${HOST_CLANG_MAJOR} (or llvm-profdata) is required for --host-pgo-mode train." >&2
        exit 1
    fi
    log "Running Host Clang IR PGO preflight with $HOST_CXX (major ${HOST_CLANG_MAJOR}) and $HOST_LLVM_PROFDATA"
    PGO_PREFLIGHT_DIR="$WORK_DIR/pgo-preflight"
    rm -rf "$PGO_PREFLIGHT_DIR"
    mkdir -p "$PGO_PREFLIGHT_DIR/raw"
    cat > "$PGO_PREFLIGHT_DIR/preflight.cpp" <<'PREFLIGHT_CPP'
#include <iostream>
#include <vector>
int main() { std::vector<int> v{1, 2, 3, 4}; int s = 0; for (int x : v) s += x; return s == 10 ? 0 : 1; }
PREFLIGHT_CPP
    "$HOST_CXX" -O2 -std=c++20 -stdlib=libc++ -ftls-model=local-exec \
        -fprofile-generate="$PGO_PREFLIGHT_DIR/raw" -fuse-ld=lld \
        "$PGO_PREFLIGHT_DIR/preflight.cpp" -o "$PGO_PREFLIGHT_DIR/preflight"
    "$PGO_PREFLIGHT_DIR/preflight"
    "$HOST_LLVM_PROFDATA" merge -sparse -o "$PGO_PREFLIGHT_DIR/preflight.profdata" "$PGO_PREFLIGHT_DIR/raw"/*.profraw
    if [[ ! -s "$PGO_PREFLIGHT_DIR/preflight.profdata" ]]; then
        echo "ERROR: Host Clang IR PGO preflight did not produce a valid .profdata file." >&2
        exit 1
    fi
    rm -rf "$PGO_PREFLIGHT_DIR"
    log "Host Clang IR PGO preflight passed (libclang-rt-${HOST_CLANG_MAJOR}-dev + llvm-profdata verified)"
fi

# Optional offline/local seed cache extraction (never used by GitHub Actions CI)
if [[ -n "$SEED_CACHE_DIR" && -d "$SEED_CACHE_DIR" && -z "$LOCK_FILE" ]]; then
    HOST_ARCHIVE="$SEED_CACHE_DIR/toolchain-host.tar.zst"
    if [[ -f "$HOST_ARCHIVE" && ! -x "$CLANG_ROOT/bin/clang" ]]; then
        log "Extracting host compiler seed archive: $HOST_ARCHIVE"
        tar --zstd -xf "$HOST_ARCHIVE" -C "$CLANG_ROOT"
        relocate_clang_symlinks "$CLANG_ROOT/bin"
    fi
    for arch in x86-64-v3 x86-64; do
        SYSROOT_ARCHIVE="$SEED_CACHE_DIR/toolchain-sysroot-${arch}.tar.zst"
        SYSROOT_DIR="$OUT_DIR/sysroot-${arch}"
        mkdir -p "$SYSROOT_DIR"
        if [[ -f "$SYSROOT_ARCHIVE" && ! -f "$SYSROOT_DIR/.llvm-clang-toolchain-complete" ]]; then
            log "Extracting sysroot seed archive (${arch}): $SYSROOT_ARCHIVE"
            tar --zstd -xf "$SYSROOT_ARCHIVE" -C "$SYSROOT_DIR"
            touch "$SYSROOT_DIR/.llvm-clang-toolchain-complete"
        fi
    done
    RUSTUP_ARCHIVE="$SEED_CACHE_DIR/toolchain-rustup.tar.zst"
    if [[ -f "$RUSTUP_ARCHIVE" && ! -x "$RUSTUP_DIR/.cargo/bin/cargo" ]]; then
        log "Extracting Rust toolchain seed archive: $RUSTUP_ARCHIVE"
        mkdir -p "$RUSTUP_DIR"
        tar --zstd -xf "$RUSTUP_ARCHIVE" -C "$RUSTUP_DIR"
    fi
fi

MIMALLOC_SO="$("$HOST_CC" -print-file-name=libmimalloc.so)"
if [[ ! -f "$MIMALLOC_SO" ]]; then
    MIMALLOC_SO=""
    [[ "$HOST_PGO_MODE" != use ]] || { echo "libmimalloc-dev is required for the release driver" >&2; exit 1; }
fi

# 1. Fetch LLVM/Clang source & build Host LLVM/Clang + LLD
if [[ ! -d "$LLVM_SRC/llvm" ]]; then
    log "Sparse-cloning llvm-project at $LLVM_REF"
    fetch_sparse_llvm "$LLVM_SRC" "$LLVM_REF"
fi
ACTUAL_LLVM_COMMIT="$(git -C "$LLVM_SRC" rev-parse HEAD)"
if [[ ! "$ACTUAL_LLVM_COMMIT" =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]]; then
    echo "ERROR: Invalid LLVM source commit recorded: $ACTUAL_LLVM_COMMIT" >&2
    exit 1
fi

if [[ ! -x "$CLANG_ROOT/bin/clang" || ! -x "$CLANG_ROOT/bin/clang++" || ! -x "$CLANG_ROOT/bin/ld.lld" ]]; then
    log "Building host LLVM/Clang ${CLANG_VER} + LLD from $ACTUAL_LLVM_COMMIT"
    LLVM_BUILD="$WORK_DIR/build-llvm-host"
    rm -rf "$LLVM_BUILD"
    mkdir -p "$LLVM_BUILD"
    LINK_MEASURE_LAUNCHER="$WORK_DIR/ci-link-measure.sh"
    cat > "$LINK_MEASURE_LAUNCHER" <<'LINK_LAUNCH_EOF'
#!/usr/bin/env bash
if [[ -n "${CI_LINK_TRACE:-}" && -f "${CI_LINK_METRICS:-}" ]]; then
    exec python3 -B "$CI_LINK_METRICS" measure-link "${CI_LINK_PHASE:-llvm-host}" "$CI_LINK_TRACE" -- "$@"
fi
exec "$@"
LINK_LAUNCH_EOF
    chmod 755 "$LINK_MEASURE_LAUNCHER"
    LD_PRELOAD_ARGS=()
    [[ -n "$MIMALLOC_SO" ]] && LD_PRELOAD_ARGS=(env "LD_PRELOAD=$MIMALLOC_SO")
    LLVM_C_FLAGS="-g0 -ftls-model=local-exec"
    LLVM_CXX_FLAGS="-g0 -ftls-model=local-exec"
    LLVM_EXE_LINKER_FLAGS="-fuse-ld=lld -Wl,-s -Wl,--icf=all"
    LLVM_PGO_CMAKE_ARGS=()
    if [[ "$HOST_PGO_MODE" == "train" ]]; then
        rm -rf "$WORK_DIR/pgo-stage1-build-raw"
        mkdir -p "$WORK_DIR/pgo-stage1-build-raw"
        LLVM_EXE_LINKER_FLAGS="-fuse-ld=lld"
        LLVM_PGO_CMAKE_ARGS=(
            -DLLVM_BUILD_INSTRUMENTED=IR
            -DLLVM_VP_COUNTERS_PER_SITE=8
            -DLLVM_PROFILE_DATA_DIR="$WORK_DIR/pgo-stage1-build-raw"
        )
    elif [[ "$HOST_PGO_MODE" == "use" ]]; then
        # Bound host ThinLTO separately from Ninja. BOLT needs the original
        # executable's symbols and relocations, without pre-link folding.
        LLVM_EXE_LINKER_FLAGS="-fuse-ld=lld -Wl,--emit-relocs,--threads=2,--thinlto-jobs=2 -Wl,--push-state,--no-as-needed -lmimalloc -Wl,--pop-state"
        LLVM_C_FLAGS="${LLVM_C_FLAGS} -Wno-profile-instr-out-of-date -Wno-profile-instr-unprofiled -Wno-backend-plugin"
        LLVM_CXX_FLAGS="${LLVM_CXX_FLAGS} -Wno-profile-instr-out-of-date -Wno-profile-instr-unprofiled -Wno-backend-plugin"
        LLVM_PGO_CMAKE_ARGS=(
            -DLLVM_PROFDATA_FILE="$HOST_PGO_PROFDATA_ABS"
            -DLLVM_ENABLE_LTO=Thin
            '-DCMAKE_INSTALL_RPATH=$ORIGIN/../lib'
        )
    fi
    toolchain_phase_begin "llvm-host" "$LLVM_BUILD"
    cmake -S "$LLVM_SRC/llvm" -B "$LLVM_BUILD" -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX="$CLANG_ROOT" \
        -DCMAKE_C_COMPILER="$HOST_CC" \
        -DCMAKE_CXX_COMPILER="$HOST_CXX" \
        -DCMAKE_C_LINKER_LAUNCHER="$LINK_MEASURE_LAUNCHER" \
        -DCMAKE_CXX_LINKER_LAUNCHER="$LINK_MEASURE_LAUNCHER" \
        -DCMAKE_CXX_STANDARD=20 \
        -DCMAKE_CXX_SCAN_FOR_MODULES=OFF \
        -DCMAKE_CXX_COMPILER_CLANG_SCAN_DEPS=OFF \
        -DCMAKE_BUILD_WITH_INSTALL_RPATH=OFF \
        -DLLVM_INSTALL_TOOLCHAIN_ONLY=ON \
        -DLLVM_TARGETS_TO_BUILD="X86;NVPTX" \
        -DLLVM_ENABLE_PROJECTS="clang;lld" \
        -DLLVM_ENABLE_ASSERTIONS=OFF \
        -DLLVM_ENABLE_LIBCXX=ON \
        -DLLVM_ENABLE_LLD=ON \
        -DLLVM_ENABLE_PIC=OFF \
        -DLLVM_ENABLE_UNWIND_TABLES=OFF \
        -DLLVM_ENABLE_LIBXML2=OFF \
        -DLLVM_ENABLE_LIBEDIT=OFF \
        -DLLVM_ENABLE_LIBPFM=OFF \
        -DLLVM_PARALLEL_LINK_JOBS=1 \
        -DCLANG_ENABLE_STATIC_ANALYZER=OFF \
        -DCLANG_ENABLE_ARCMT=OFF \
        -DLLVM_INCLUDE_TESTS=OFF \
        -DLLVM_INCLUDE_EXAMPLES=OFF \
        -DLLVM_INCLUDE_DOCS=OFF \
        -DCLANG_INCLUDE_DOCS=OFF \
        -DLLVM_ENABLE_OCAMLDOC=OFF \
        -DLLVM_ENABLE_TELEMETRY=OFF \
        -DLLVM_INCLUDE_UTILS=OFF \
        -DLLVM_INCLUDE_RUNTIMES=OFF \
        -DLLVM_BUILD_RUNTIMES=OFF \
        -DLLVM_INCLUDE_BENCHMARKS=OFF \
        -DCLANG_DEFAULT_RTLIB=compiler-rt \
        -DCLANG_DEFAULT_UNWINDLIB=libunwind \
        -DCLANG_DEFAULT_CXX_STDLIB=libc++ \
        -DCLANG_DEFAULT_LINKER=lld \
        -DLLD_DEFAULT_LD_LLD_IS_MINGW=ON \
        -DLLVM_LINK_LLVM_DYLIB=OFF \
        -DLLVM_BUILD_LLVM_DYLIB=OFF \
        -DBUILD_SHARED_LIBS=OFF \
        -DLLVM_TOOL_LLVM_DRIVER_BUILD=ON \
        -DCLANG_TOOL_CLANG_SCAN_DEPS_BUILD=ON \
        -DCMAKE_C_FLAGS="$LLVM_C_FLAGS" \
        -DCMAKE_CXX_FLAGS="$LLVM_CXX_FLAGS" \
        -DCMAKE_EXE_LINKER_FLAGS="$LLVM_EXE_LINKER_FLAGS" \
        -DLLVM_TOOLCHAIN_TOOLS="llvm-driver;llvm-ar;llvm-ranlib;llvm-objdump;llvm-rc;llvm-cvtres;llvm-nm;llvm-strings;llvm-readobj;llvm-dlltool;llvm-pdbutil;llvm-objcopy;llvm-strip;llvm-cov;llvm-profdata;llvm-addr2line;llvm-symbolizer;llvm-windres;llvm-ml;llvm-readelf;llvm-size;llvm-config" \
        "${LLVM_PGO_CMAKE_ARGS[@]}"
    export CI_LINK_METRICS="$SCRIPT_DIR/build_metrics.py"
    export CI_LINK_PHASE="llvm-host"
    export CI_LINK_TRACE="$TOOLCHAIN_ACTIVE_LINK_TRACE"
    "${LD_PRELOAD_ARGS[@]}" ninja -C "$LLVM_BUILD" -j "$JOBS"
    unset CI_LINK_METRICS CI_LINK_PHASE CI_LINK_TRACE
    ninja -C "$LLVM_BUILD" -j "$JOBS" install
    if [[ "$HOST_PGO_MODE" == use ]]; then
        grep -E '^LLVM_ENABLE_LTO:[^=]+=Thin$' "$LLVM_BUILD/CMakeCache.txt"
        soname="$(objdump -p "$MIMALLOC_SO" | awk '$1 == "SONAME" {print $2}')"
        [[ "$soname" =~ ^libmimalloc\.so(\.[0-9]+)*$ ]]
        install -m 0644 -D "$MIMALLOC_SO" "$CLANG_ROOT/lib/$soname"
        for driver in clang ld.lld llvm-ar; do
            readelf -d "$CLANG_ROOT/bin/$driver" | grep -F "[$soname]"
            loaded="$(ldd "$CLANG_ROOT/bin/$driver" | awk -v n="$soname" '$1 == n {print $3}')"
            [[ "$loaded" -ef "$CLANG_ROOT/lib/$soname" ]] || { echo "Wrong allocator for $driver: $loaded" >&2; exit 1; }
        done
    fi
    toolchain_phase_end
    rm -f "$LINK_MEASURE_LAUNCHER"
    LINK_MEASURE_LAUNCHER=""
    rm -rf "$LLVM_BUILD"
    if [[ "$HOST_PGO_MODE" == "train" ]]; then
        rm -rf "$WORK_DIR/pgo-stage1-build-raw"
    fi
else
    log "Using existing host LLVM/Clang ${CLANG_VER}: $("$CLANG_ROOT/bin/clang" --version | head -n1)"
fi

relocate_clang_symlinks "$CLANG_ROOT/bin"
export PATH="$CLANG_ROOT/bin:$PATH"

# 2. Fetch MinGW-w64 source & build host gendef + widl
MINGW_SRC="$SRC_DIR/mingw-w64"
ACTUAL_MINGW_COMMIT="$LOCK_MINGW_COMMIT"
sysroot_ready() {
    local sysroot="$1"
    [[ -f "$sysroot/.llvm-clang-toolchain-complete" ]] \
        && [[ -f "$sysroot/lib/libc++.a" ]] \
        && [[ -f "$sysroot/lib/libstdc++.a" ]] \
        && [[ -f "$sysroot/lib/libwinpthread.a" ]] \
        && [[ -f "$CLANG_ROOT/lib/clang/${CLANG_VER}/lib/${RUST_TARGET_TRIPLE}/libclang_rt.builtins.a" ]]
}

NEED_SYSROOTS=0
for arch in x86-64-v3 x86-64; do
    if ! sysroot_ready "$OUT_DIR/sysroot-${arch}"; then
        NEED_SYSROOTS=1
        break
    fi
done

if [[ "$NEED_SYSROOTS" -eq 1 || ! -x "$CLANG_ROOT/bin/gendef" || ! -x "$CLANG_ROOT/bin/${TARGET_ARCH}-widl" ]]; then
    if [[ ! -d "$MINGW_SRC/mingw-w64-headers" ]]; then
        log "Cloning mingw-w64 at $MINGW_REF"
        fetch_mingw_src "$MINGW_SRC" "$MINGW_REF"
    fi
    ACTUAL_MINGW_COMMIT="$(git -C "$MINGW_SRC" rev-parse HEAD)"
    if [[ ! "$ACTUAL_MINGW_COMMIT" =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]]; then
        echo "ERROR: Invalid MinGW-w64 source commit recorded: $ACTUAL_MINGW_COMMIT" >&2
        exit 1
    fi
fi

toolchain_phase_begin "mingw-host-tools"
if [[ ! -x "$CLANG_ROOT/bin/gendef" ]]; then
    log "Building host gendef"
    GENDEF_BUILD="$WORK_DIR/build-gendef"
    rm -rf "$GENDEF_BUILD"
    mkdir -p "$GENDEF_BUILD"
    (
        cd "$GENDEF_BUILD"
        CC="$HOST_CC" "$MINGW_SRC/mingw-w64-tools/gendef/configure" --prefix="$CLANG_ROOT"
        make -j "$JOBS"
        make install-strip
    )
    rm -rf "$GENDEF_BUILD"
fi

if [[ ! -x "$CLANG_ROOT/bin/${TARGET_ARCH}-widl" ]]; then
    log "Building host widl"
    WIDL_BUILD="$WORK_DIR/build-widl"
    rm -rf "$WIDL_BUILD"
    mkdir -p "$WIDL_BUILD"
    (
        cd "$WIDL_BUILD"
        CC="$HOST_CC" "$MINGW_SRC/mingw-w64-tools/widl/configure" --prefix="$CLANG_ROOT" --target="$TARGET_ARCH"
        make -j "$JOBS"
        make install-strip
    )
    rm -rf "$WIDL_BUILD"
fi

# Optionally build host cppwinrt once and fetch Windows.winmd (needed by mpv SMTC)
CPPWINRT_SRC="$SRC_DIR/cppwinrt"
WINMD_FILE="$WORK_DIR/cppwinrt/Windows.winmd"
if [[ "$ENABLE_CPPWINRT" -eq 1 && "$HOST_PGO_MODE" != "train" && "$NEED_SYSROOTS" -eq 1 ]]; then
    if [[ ! -x "$CLANG_ROOT/bin/cppwinrt" ]]; then
        log "Cloning and building host cppwinrt"
        rm -rf "$CPPWINRT_SRC"
        git clone --depth 1 "$CPPWINRT_REPO_URL" "$CPPWINRT_SRC"
        CPPWINRT_BUILD="$WORK_DIR/build-cppwinrt"
        rm -rf "$CPPWINRT_BUILD"
        cmake -S "$CPPWINRT_SRC" -B "$CPPWINRT_BUILD" -G Ninja \
            -DCMAKE_BUILD_TYPE=Release \
            -DBUILD_SHARED_LIBS=OFF \
            -DCMAKE_INSTALL_PREFIX="$CLANG_ROOT" \
            -DCMAKE_C_COMPILER="$HOST_CC" \
            -DCMAKE_CXX_COMPILER="$HOST_CXX"
        ninja -C "$CPPWINRT_BUILD" -j "$JOBS"
        ninja -C "$CPPWINRT_BUILD" -j "$JOBS" install
        rm -rf "$CPPWINRT_BUILD"
    fi
    if [[ ! -s "$WINMD_FILE" ]]; then
        mkdir -p "$(dirname "$WINMD_FILE")"
        log "Downloading Windows.winmd for cppwinrt headers"
        curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 --retry 3 --retry-delay 2 \
            -o "$WINMD_FILE" "$WINMD_URL"
    fi
fi
toolchain_phase_end

# In host-pgo train mode, direct all Stage 1 compiler/linker profile output to a clean dir.
PGO_RAW_DIR="$WORK_DIR/pgo-train-raw"
if [[ "$HOST_PGO_MODE" == "train" ]]; then
    rm -rf "$PGO_RAW_DIR"
    mkdir -p "$PGO_RAW_DIR"
    export LLVM_PROFILE_FILE="${PGO_RAW_DIR}/clang-host-%4m.profraw"
    log "Stage 1 IR PGO profiling enabled: LLVM_PROFILE_FILE=$LLVM_PROFILE_FILE"
fi

# 3. Dual sysroots: build x86-64-v3 FIRST and x86-64 SECOND so shared
# compiler-rt builtins and profile runtime in CLANG_ROOT remain baseline x86-64 compatible.
# In --host-pgo-mode train, train on x86-64-v3 + synthetic multimedia/STL/LTO suite then exit.
CRT_AUTORECONF_DONE=0
RES_DIR="$(CCACHE_DISABLE=1 "$CLANG_ROOT/bin/clang" --print-resource-dir)"
SYSROOT_ARCH_LIST=(x86-64-v3 x86-64)
if [[ "$HOST_PGO_MODE" == "train" ]]; then
    SYSROOT_ARCH_LIST=(x86-64-v3)
fi
for arch in "${SYSROOT_ARCH_LIST[@]}"; do
    SYSROOT_DIR="$OUT_DIR/sysroot-${arch}"
    mkdir -p "$SYSROOT_DIR"
    install_cross_wrappers "$arch" "$SYSROOT_DIR" "$CLANG_ROOT"
    if sysroot_ready "$SYSROOT_DIR"; then
        log "Sysroot already ready for ${arch}: $SYSROOT_DIR"
        continue
    fi

    log "Building MinGW-w64 + compiler-rt builtins + libc++ + winpthreads sysroot for ${arch}"

    toolchain_phase_begin "sysroot-${arch}-crt"
    # 3a. mingw-w64-headers
    HDR_BUILD="$WORK_DIR/build-mingw-headers-${arch}"
    rm -rf "$HDR_BUILD"
    mkdir -p "$HDR_BUILD"
    (
        cd "$HDR_BUILD"
        "$MINGW_SRC/mingw-w64-headers/configure" \
            --host="$TARGET_ARCH" \
            --prefix="$SYSROOT_DIR" \
            --enable-sdk=all \
            --enable-idl \
            --with-default-msvcrt=ucrt
        make -j "$JOBS" install-strip
    )
    rm -rf "$HDR_BUILD"

    # 3b. mingw-w64-crt (with Control Flow Guard enabled)
    if [[ "$CRT_AUTORECONF_DONE" -eq 0 ]]; then
        (cd "$MINGW_SRC/mingw-w64-crt" && autoreconf -fi)
        CRT_AUTORECONF_DONE=1
    fi
    CRT_BUILD="$WORK_DIR/build-mingw-crt-${arch}"
    rm -rf "$CRT_BUILD"
    mkdir -p "$CRT_BUILD"
    (
        cd "$CRT_BUILD"
        CONF=1 CC="${TARGET_ARCH}-clang" AR="${TARGET_ARCH}-ar" RANLIB="${TARGET_ARCH}-ranlib" \
            DLLTOOL="${TARGET_ARCH}-dlltool" LD="${TARGET_ARCH}-ld" AS="${TARGET_ARCH}-as" \
            "$MINGW_SRC/mingw-w64-crt/configure" \
            --host="$TARGET_ARCH" \
            --prefix="$SYSROOT_DIR" \
            --with-sysroot="$SYSROOT_DIR" \
            --with-default-msvcrt=ucrt \
            --disable-lib32 \
            --enable-lib64 \
            --enable-cfguard
        LTO=0 GC=0 make -j "$JOBS"
        LTO=0 GC=0 make -j "$JOBS" install
    )
    rm -rf "$CRT_BUILD"
    toolchain_phase_end

    # 3c. compiler-rt builtins
    BUILTINS_BUILD="$WORK_DIR/build-compiler-rt-builtins-${arch}"
    rm -rf "$BUILTINS_BUILD"
    toolchain_phase_begin "sysroot-${arch}-builtins" "$BUILTINS_BUILD"
    CONF=1 LTO=0 cmake -S "$LLVM_SRC/compiler-rt/lib/builtins" -B "$BUILTINS_BUILD" -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=OFF \
        -DCMAKE_INSTALL_PREFIX="$CLANG_ROOT/lib/clang/${CLANG_VER}" \
        -DCMAKE_C_COMPILER="${TARGET_ARCH}-clang" \
        -DCMAKE_CXX_COMPILER="${TARGET_ARCH}-clang++" \
        -DCMAKE_SYSTEM_NAME=Windows \
        -DCMAKE_AR="$CLANG_ROOT/bin/llvm-ar" \
        -DCMAKE_RANLIB="$CLANG_ROOT/bin/llvm-ranlib" \
        -DCMAKE_C_COMPILER_WORKS=1 \
        -DCMAKE_CXX_COMPILER_WORKS=1 \
        -DCMAKE_C_COMPILER_TARGET="$RUST_TARGET_TRIPLE" \
        -DCOMPILER_RT_DEFAULT_TARGET_ONLY=TRUE \
        -DCOMPILER_RT_USE_BUILTINS_LIBRARY=TRUE \
        -DCOMPILER_RT_BUILD_BUILTINS=TRUE \
        -DCOMPILER_RT_INCLUDE_TESTS=FALSE \
        -DCOMPILER_RT_EXCLUDE_ATOMIC_BUILTIN=FALSE \
        -DLLVM_ENABLE_PER_TARGET_RUNTIME_DIR=TRUE \
        -DCMAKE_FIND_ROOT_PATH="$SYSROOT_DIR" \
        -DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=ONLY \
        -DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=ONLY \
        -DSANITIZER_CXX_ABI=libc++
    LTO=0 ninja -C "$BUILTINS_BUILD" -j "$JOBS"
    LTO=0 ninja -C "$BUILTINS_BUILD" -j "$JOBS" install
    toolchain_phase_end
    rm -rf "$BUILTINS_BUILD"

    # 3d. libunwind + libc++abi + libc++ (static, Win32 threads)
    LIBCXX_BUILD="$WORK_DIR/build-libcxx-${arch}"
    rm -rf "$LIBCXX_BUILD"
    toolchain_phase_begin "sysroot-${arch}-libcxx" "$LIBCXX_BUILD"
    CONF=1 LTO=0 cmake -S "$LLVM_SRC/runtimes" -B "$LIBCXX_BUILD" -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=OFF \
        -DCMAKE_CXX_FLAGS_RELEASE="-O3 -DNDEBUG -march=${arch} -fno-lto" \
        -DCMAKE_INSTALL_PREFIX="$SYSROOT_DIR" \
        -DCMAKE_C_COMPILER="${TARGET_ARCH}-clang" \
        -DCMAKE_CXX_COMPILER="${TARGET_ARCH}-clang++" \
        -DCMAKE_SYSTEM_NAME=Windows \
        -DCMAKE_AR="$CLANG_ROOT/bin/llvm-ar" \
        -DCMAKE_RANLIB="$CLANG_ROOT/bin/llvm-ranlib" \
        -DCMAKE_C_COMPILER_WORKS=1 \
        -DCMAKE_CXX_COMPILER_WORKS=1 \
        -DCMAKE_C_COMPILER_TARGET="$RUST_TARGET_TRIPLE" \
        -DCMAKE_CXX_COMPILER_TARGET="$RUST_TARGET_TRIPLE" \
        -DLLVM_ENABLE_RUNTIMES="libunwind;libcxxabi;libcxx" \
        -DLIBUNWIND_USE_COMPILER_RT=TRUE \
        -DLIBUNWIND_ENABLE_SHARED=OFF \
        -DLIBUNWIND_ENABLE_STATIC=ON \
        -DLIBCXX_USE_COMPILER_RT=ON \
        -DLIBCXX_ENABLE_SHARED=OFF \
        -DLIBCXX_ENABLE_STATIC=ON \
        -DLIBCXX_ENABLE_STATIC_ABI_LIBRARY=TRUE \
        -DLIBCXX_CXX_ABI=libcxxabi \
        -DLIBCXX_LIBDIR_SUFFIX="" \
        -DLIBCXX_INCLUDE_TESTS=FALSE \
        -DLIBCXXABI_INCLUDE_TESTS=FALSE \
        -DLIBUNWIND_INCLUDE_TESTS=FALSE \
        -DLIBCXX_ENABLE_ABI_LINKER_SCRIPT=FALSE \
        -DLIBCXX_HAS_WIN32_THREAD_API=ON \
        -DLIBCXXABI_HAS_WIN32_THREAD_API=ON \
        -DLIBCXXABI_USE_COMPILER_RT=ON \
        -DLIBCXXABI_USE_LLVM_UNWINDER=ON \
        -DLIBCXXABI_ENABLE_SHARED=OFF \
        -DLIBCXXABI_LIBDIR_SUFFIX=""
    LTO=0 ninja -C "$LIBCXX_BUILD" -j "$JOBS"
    LTO=0 ninja -C "$LIBCXX_BUILD" -j "$JOBS" install
    cp -f "$SYSROOT_DIR/lib/libc++.a" "$SYSROOT_DIR/lib/libstdc++.a"
    toolchain_phase_end
    rm -rf "$LIBCXX_BUILD"

    # 3e. winpthreads (static)
    toolchain_phase_begin "sysroot-${arch}-winpthreads"
    WP_BUILD="$WORK_DIR/build-winpthreads-${arch}"
    rm -rf "$WP_BUILD"
    mkdir -p "$WP_BUILD"
    (
        cd "$WP_BUILD"
        CONF=1 CC="${TARGET_ARCH}-clang" AR="${TARGET_ARCH}-ar" RANLIB="${TARGET_ARCH}-ranlib" \
            DLLTOOL="${TARGET_ARCH}-dlltool" LD="${TARGET_ARCH}-ld" AS="${TARGET_ARCH}-as" \
            "$MINGW_SRC/mingw-w64-libraries/winpthreads/configure" \
            --host="$TARGET_ARCH" \
            --prefix="$SYSROOT_DIR" \
            --disable-shared \
            --enable-static
        LTO=0 GC=0 make -j "$JOBS"
        LTO=0 GC=0 make -j "$JOBS" install
    )
    rm -rf "$WP_BUILD"

    # 3f. WinRT headers for mpv SMTC support
    if [[ "$ENABLE_CPPWINRT" -eq 1 && "$HOST_PGO_MODE" != "train" ]]; then
        log "Generating cppwinrt headers into $SYSROOT_DIR/include"
        "$CLANG_ROOT/bin/cppwinrt" -input "$WINMD_FILE" -output "$SYSROOT_DIR/include/"
    fi

    touch "$SYSROOT_DIR/.llvm-clang-toolchain-complete"
    toolchain_phase_end
done

check_link_coverage() {
    local label="$1" data="$2" text="$WORK_DIR/${1}-profile.txt"
    if [[ ! -s "$data" ]]; then
        log "LLD coverage $label: no nonempty profile, COFF=0 ThinLTO=0"
        return 1
    fi
    "$HOST_LLVM_PROFDATA" merge -sparse --text "$data" -o "$text" || return 1
    PYTHONPATH="$SCRIPT_DIR" python3 -B - "$label" "$text" <<'PY_COVERAGE'
from pathlib import Path
import sys
from host_bolt import frequencies

counts = frequencies(Path(sys.argv[2]))
ok = True
for family, fragment in (("COFF", "3lld4coff"), ("ThinLTO", "thinlto")):
    active = {n: v for n, v in counts.items() if v > 0 and fragment in n.lower()}
    peak = max(active.values(), default=0)
    sample = max(active, key=active.get)[:120] if active else "-"
    print(f"[lld-coverage] mode={sys.argv[1]} {family} active={len(active)} peak={peak} sample={sample}")
    ok &= bool(active)
sys.exit(0 if ok else 1)
PY_COVERAGE
}

profile_stage1_linker() {
    local capture="$1" cache="$2" mode raw chosen=""
    local -a link=()
    mapfile -d '' -t link < "$capture"
    [[ "${link[0]}" -ef "$CLANG_ROOT/bin/ld.lld" ]]
    log "Stage 1 linker ${link[0]} -> $(realpath "${link[0]}")"
    readelf -SW "${link[0]}" | grep -E '__llvm_prf_(cnts|data)'
    # Run the identical MinGW command twice without the Clang parent or the
    # timing wrapper. Fast process exit can skip the profile runtime's atexit.
    for mode in default cleanup; do
        raw="$WORK_DIR/lld-$mode.profraw"
        rm -f "$raw"
        rm -rf "$cache"
        if [[ "$mode" == default ]]; then
            env -u LLD_IN_TEST LLVM_PROFILE_FILE="$raw" "${link[@]}"
        else
            env LLD_IN_TEST=1 LLVM_PROFILE_FILE="$raw" "${link[@]}"
        fi
        if check_link_coverage "$mode" "$raw" && [[ -z "$chosen" ]]; then
            chosen="$mode"
        fi
    done
    if [[ -z "$chosen" ]]; then
        echo "ERROR: Neither successful LLD link produced both COFF and ThinLTO counters." >&2
        return 1
    fi
    log "Including one isolated LLD sample ($chosen) in the Stage 1 IR profile"
    cp "$WORK_DIR/lld-$chosen.profraw" "$PGO_RAW_DIR/lld.profraw"
}

run_host_clang_pgo_training_suite() {
    local suite_dir="$WORK_DIR/host-pgo-suite"
    local sysroot_v3="$OUT_DIR/sysroot-x86-64-v3"
    local sample="${1:-normal}"
    rm -rf "$suite_dir"
    mkdir -p "$suite_dir"

    cat > "$suite_dir/dsp.h" <<'DSP_H'
#ifndef DSP_H
#define DSP_H
#include <stdint.h>
#include <stddef.h>
typedef struct { uint32_t range, low, ctx[64]; } CabacState;
void dsp_dct8x8(const int16_t *in, int16_t *out);
void dsp_idct8x8(const int16_t *in, int16_t *out);
uint32_t dsp_sad16x16(const uint8_t *a, int sa, const uint8_t *b, int sb);
void dsp_yuv_to_rgb(const uint8_t *y, const uint8_t *u, const uint8_t *v, uint8_t *rgb, size_t n);
void dsp_lanczos_row(const uint8_t *src, uint8_t *dst, int w, int dst_w);
void dsp_fir_audio(const float *in, const float *taps, float *out, size_t n, size_t k);
uint32_t dsp_cabac_encode(CabacState *st, const uint8_t *syms, size_t n);
#endif
DSP_H

    cat > "$suite_dir/dsp_video.c" <<'DSP_VIDEO_C'
#include "dsp.h"
#include <stdlib.h>

void dsp_dct8x8(const int16_t *in, int16_t *out) {
    int32_t tmp[64];
    for (int r = 0; r < 8; ++r) {
        const int16_t *row = in + r * 8;
        int32_t *t = tmp + r * 8;
        for (int k = 0; k < 8; ++k) {
            int32_t sum = 0;
            for (int n = 0; n < 8; ++n) sum += (int32_t)row[n] * ((n * k + 3) & 15 ? 11 : -7);
            t[k] = sum >> 3;
        }
    }
    for (int c = 0; c < 8; ++c) {
        for (int k = 0; k < 8; ++k) {
            int32_t sum = 0;
            for (int n = 0; n < 8; ++n) sum += tmp[n * 8 + c] * ((n + k * 2) & 7 ? 13 : -9);
            out[k * 8 + c] = (int16_t)(sum >> 4);
        }
    }
}

void dsp_idct8x8(const int16_t *in, int16_t *out) {
    for (int i = 0; i < 64; ++i) {
        int32_t acc = in[i] * 7 + in[(i + 1) & 63] * 3 - in[(i + 7) & 63] * 2;
        out[i] = (int16_t)(acc >> 3);
    }
}

uint32_t dsp_sad16x16(const uint8_t *a, int sa, const uint8_t *b, int sb) {
    uint32_t sad = 0;
    for (int y = 0; y < 16; ++y) {
        for (int x = 0; x < 16; ++x) {
            int d = (int)a[y * sa + x] - (int)b[y * sb + x];
            sad += (uint32_t)(d < 0 ? -d : d);
        }
    }
    return sad;
}

void dsp_yuv_to_rgb(const uint8_t *y, const uint8_t *u, const uint8_t *v, uint8_t *rgb, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        int cy = (int)y[i] - 16;
        int cu = (int)u[i] - 128;
        int cv = (int)v[i] - 128;
        int r = (298 * cy + 409 * cv + 128) >> 8;
        int g = (298 * cy - 100 * cu - 208 * cv + 128) >> 8;
        int b = (298 * cy + 516 * cu + 128) >> 8;
        rgb[i * 3 + 0] = (uint8_t)(r < 0 ? 0 : (r > 255 ? 255 : r));
        rgb[i * 3 + 1] = (uint8_t)(g < 0 ? 0 : (g > 255 ? 255 : g));
        rgb[i * 3 + 2] = (uint8_t)(b < 0 ? 0 : (b > 255 ? 255 : b));
    }
}

void dsp_lanczos_row(const uint8_t *src, uint8_t *dst, int w, int dst_w) {
    for (int x = 0; x < dst_w; ++x) {
        int sx = (x * w) / (dst_w > 0 ? dst_w : 1);
        int acc = 0, wsum = 0;
        for (int k = -3; k <= 3; ++k) {
            int ix = sx + k;
            if (ix < 0) ix = 0;
            if (ix >= w) ix = w - 1;
            int wt = 8 - (k < 0 ? -k : k) * 2;
            acc += src[ix] * wt;
            wsum += wt;
        }
        int out = wsum ? acc / wsum : 0;
        dst[x] = (uint8_t)(out < 0 ? 0 : (out > 255 ? 255 : out));
    }
}
DSP_VIDEO_C

    cat > "$suite_dir/dsp_audio_cabac.c" <<'DSP_AUDIO_C'
#include "dsp.h"

void dsp_fir_audio(const float *in, const float *taps, float *out, size_t n, size_t k) {
    for (size_t i = 0; i < n; ++i) {
        float acc = 0.0f;
        for (size_t j = 0; j < k && j <= i; ++j) acc += in[i - j] * taps[j];
        out[i] = acc;
    }
}

uint32_t dsp_cabac_encode(CabacState *st, const uint8_t *syms, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        uint32_t idx = (syms[i] + i) & 63;
        uint32_t p = st->ctx[idx] | 1u;
        uint32_t rps = (st->range * p) >> 8;
        if (syms[i] & 1) {
            st->low += st->range - rps;
            st->range = rps ? rps : 1u;
            st->ctx[idx] = (p + 3u) & 255u;
        } else {
            st->range = (st->range > rps ? st->range - rps : 1u);
            st->ctx[idx] = (p > 2u ? p - 2u : 1u);
        }
        while (st->range < 0x100u) {
            st->range <<= 1;
            st->low = (st->low << 1) ^ (uint32_t)(i & 1u);
        }
    }
    return st->low ^ st->range;
}
DSP_AUDIO_C

    cat > "$suite_dir/pipeline.cpp" <<'PIPELINE_CPP'
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <memory>
#include <numeric>
#include <regex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>
#include <windows.h>

extern "C" {
#include "dsp.h"
}

template <typename T>
struct RingBuffer {
    std::vector<T> buf;
    explicit RingBuffer(size_t n) : buf(n) {}
    T fold(T seed) const {
        return std::accumulate(buf.begin(), buf.end(), seed, [](T a, T b) { return static_cast<T>((a * 31) ^ b); });
    }
};

struct FrameJob {
    std::string tag;
    std::vector<int16_t> coeffs;
    std::vector<uint8_t> pixels;
    uint32_t run() {
        std::vector<int16_t> out(64), recon(64);
        dsp_dct8x8(coeffs.data(), out.data());
        dsp_idct8x8(out.data(), recon.data());
        std::vector<uint8_t> rgb(pixels.size() * 3), scaled(pixels.size());
        dsp_yuv_to_rgb(pixels.data(), pixels.data(), pixels.data(), rgb.data(), pixels.size());
        dsp_lanczos_row(pixels.data(), scaled.data(), static_cast<int>(pixels.size()), static_cast<int>(scaled.size()));
        CabacState st{0x400u, 0u, {}};
        uint32_t c = dsp_cabac_encode(&st, scaled.data(), scaled.size());
        return c ^ dsp_sad16x16(pixels.data(), 16, scaled.data(), 16) ^ static_cast<uint32_t>(recon[0]);
    }
};

int main() {
    std::unordered_map<std::string, uint32_t> table;
    std::regex pat(R"(frame_[0-9]+)");
    std::atomic<uint32_t> acc{0};
    auto job = std::make_unique<FrameJob>();
    job->tag = "frame_001";
    job->coeffs.resize(64, 7);
    job->pixels.resize(256, 128);
    if (std::regex_match(job->tag, pat)) {
        table[job->tag] = job->run();
    }
    RingBuffer<uint32_t> rb(16);
    rb.buf[0] = table["frame_001"];
    std::thread worker([&]{
        std::vector<float> in(64, 0.5f), taps(8, 0.125f), out(64, 0.0f);
        dsp_fir_audio(in.data(), taps.data(), out.data(), in.size(), taps.size());
        acc.fetch_add(static_cast<uint32_t>(out[16] * 100.0f), std::memory_order_relaxed);
    });
    worker.join();
    SYSTEMTIME st{};
    GetSystemTime(&st);
    return (acc.load() + rb.fold(st.wSecond)) == 0xFFFFFFFFu ? 1 : 0;
}
PIPELINE_CPP

    log "Running Host Clang IR PGO training suite (ThinLTO + Full LTO + x86-64-v3 + x86-64 + GUARD_CF + LLD)"
    rm -rf "$sysroot_v3/thinlto"
    install_cross_wrappers x86-64-v3 "$sysroot_v3" "$CLANG_ROOT"
    # Pass A: ThinLTO x86-64-v3
    LTO=1 "${TARGET_ARCH}-clang" -std=c17 -O3 -march=x86-64-v3 -mguard=cf -flto=thin -c "$suite_dir/dsp_video.c" -o "$suite_dir/dsp_video_v3.o"
    LTO=1 "${TARGET_ARCH}-clang" -std=c17 -O3 -march=x86-64-v3 -mguard=cf -flto=thin -c "$suite_dir/dsp_audio_cabac.c" -o "$suite_dir/dsp_audio_v3.o"
    LTO=1 "${TARGET_ARCH}-clang++" -std=c++20 -O3 -march=x86-64-v3 -mguard=cf -flto=thin -c "$suite_dir/pipeline.cpp" -o "$suite_dir/pipeline_v3.o"
    "${TARGET_ARCH}-ar" rcs "$suite_dir/libdsp_v3.a" "$suite_dir/dsp_video_v3.o" "$suite_dir/dsp_audio_v3.o"
    "${TARGET_ARCH}-ranlib" "$suite_dir/libdsp_v3.a"
    local -a v3_link=("${TARGET_ARCH}-clang++" -O3 -march=x86-64-v3 -mguard=cf -flto=thin
        "$suite_dir/pipeline_v3.o" "$suite_dir/libdsp_v3.a" -Wl,--guard-cf -o "$suite_dir/train_thin_v3.exe")
    if [[ "$HOST_PGO_MODE" == train ]]; then
        HOST_PGO_CAPTURE="$suite_dir/lld.args" LTO=1 "${v3_link[@]}"
        profile_stage1_linker "$suite_dir/lld.args" "$sysroot_v3/thinlto"
    else
        LTO=1 "${v3_link[@]}"
        if [[ "$sample" == bolt-sample ]]; then
            # One extra, untimed collection link so the ELF fini hook runs.
            # Never time this probe or run it on the optimized binaries.
            rm -rf "$sysroot_v3/thinlto"
            env -u CI_LINK_TRACE LLD_IN_TEST=1 LTO=1 "${v3_link[@]}"
        fi
    fi
    "${TARGET_ARCH}-nm" "$suite_dir/libdsp_v3.a" >/dev/null
    "${TARGET_ARCH}-readelf" -h "$suite_dir/train_thin_v3.exe" >/dev/null
    "${TARGET_ARCH}-objcopy" --only-keep-debug "$suite_dir/train_thin_v3.exe" "$suite_dir/train_thin_v3.dbg" || true
    "${TARGET_ARCH}-strip" "$suite_dir/train_thin_v3.exe" || true

    # Pass B: ThinLTO baseline x86-64 (exercises non-AVX2 codegen/ISel)
    if [[ "$HOST_PGO_MODE" == use ]]; then
        rm -rf "$OUT_DIR/sysroot-x86-64/thinlto"
        install_cross_wrappers x86-64 "$OUT_DIR/sysroot-x86-64" "$CLANG_ROOT"
    fi
    LTO=1 "${TARGET_ARCH}-clang" -std=c17 -O3 -march=x86-64 -mguard=cf -flto=thin -c "$suite_dir/dsp_video.c" -o "$suite_dir/dsp_video_base.o"
    LTO=1 "${TARGET_ARCH}-clang" -std=c17 -O3 -march=x86-64 -mguard=cf -flto=thin -c "$suite_dir/dsp_audio_cabac.c" -o "$suite_dir/dsp_audio_base.o"
    LTO=1 "${TARGET_ARCH}-clang++" -std=c++20 -O3 -march=x86-64 -mguard=cf -flto=thin -c "$suite_dir/pipeline.cpp" -o "$suite_dir/pipeline_base.o"
    LTO=1 "${TARGET_ARCH}-clang++" -O3 -march=x86-64 -mguard=cf -flto=thin \
        "$suite_dir/pipeline_base.o" "$suite_dir/dsp_video_base.o" "$suite_dir/dsp_audio_base.o" \
        -Wl,--guard-cf -o "$suite_dir/train_thin_base.exe"

    # Pass C: Full LTO x86-64-v3 (matches single-partition UCRT-safe Full LTO link)
    install_cross_wrappers x86-64-v3 "$sysroot_v3" "$CLANG_ROOT"
    LTO=1 "${TARGET_ARCH}-clang" -std=c17 -O3 -march=x86-64-v3 -mguard=cf -flto=full -c "$suite_dir/dsp_video.c" -o "$suite_dir/dsp_video_full.o"
    LTO=1 "${TARGET_ARCH}-clang" -std=c17 -O3 -march=x86-64-v3 -mguard=cf -flto=full -c "$suite_dir/dsp_audio_cabac.c" -o "$suite_dir/dsp_audio_full.o"
    LTO=1 "${TARGET_ARCH}-clang++" -std=c++20 -O3 -march=x86-64-v3 -mguard=cf -flto=full -c "$suite_dir/pipeline.cpp" -o "$suite_dir/pipeline_full.o"
    LTO=1 "${TARGET_ARCH}-clang++" -O3 -march=x86-64-v3 -mguard=cf -flto=full \
        "$suite_dir/pipeline_full.o" "$suite_dir/dsp_video_full.o" "$suite_dir/dsp_audio_full.o" \
        -Wl,-Xlink=-opt:lldltopartitions=1 -Wl,--guard-cf -o "$suite_dir/train_full_v3.exe"

    # Ensure sysroot_v3 was not polluted with stale temp files
    rm -rf "$suite_dir" "$sysroot_v3/thinlto"
    if [[ "$HOST_PGO_MODE" == use ]]; then
        rm -rf "$OUT_DIR/sysroot-x86-64/thinlto"
        install_cross_wrappers x86-64 "$OUT_DIR/sysroot-x86-64" "$CLANG_ROOT"
    fi
}

if [[ "$HOST_PGO_MODE" == "train" ]]; then
    toolchain_phase_begin "host-pgo-suite"
    export CI_LINK_METRICS="$SCRIPT_DIR/build_metrics.py"
    export CI_LINK_PHASE="host-pgo-suite"
    export CI_LINK_TRACE="$TOOLCHAIN_ACTIVE_LINK_TRACE"
    run_host_clang_pgo_training_suite
    unset CI_LINK_METRICS CI_LINK_PHASE CI_LINK_TRACE
    toolchain_phase_end
    unset LLVM_PROFILE_FILE

    shopt -s nullglob
    PGO_RAW_FILES=("$PGO_RAW_DIR"/*.profraw)
    shopt -u nullglob
    if [[ "${#PGO_RAW_FILES[@]}" -eq 0 ]]; then
        echo "ERROR: Stage 1 Host Clang training produced zero .profraw files in $PGO_RAW_DIR." >&2
        exit 1
    fi
    NON_EMPTY_RAW=()
    for rf in "${PGO_RAW_FILES[@]}"; do
        [[ -s "$rf" ]] && NON_EMPTY_RAW+=("$rf")
    done
    if [[ "${#NON_EMPTY_RAW[@]}" -eq 0 ]]; then
        echo "ERROR: All Stage 1 Host Clang .profraw files in $PGO_RAW_DIR were empty." >&2
        exit 1
    fi

    mkdir -p "$(dirname "$HOST_PGO_OUT")"
    HOST_PGO_OUT_TMP="${HOST_PGO_OUT}.tmp"
    log "Merging ${#NON_EMPTY_RAW[@]} Stage 1 Host Clang .profraw file(s) with $HOST_LLVM_PROFDATA"
    "$HOST_LLVM_PROFDATA" merge -sparse -o "$HOST_PGO_OUT_TMP" "${NON_EMPTY_RAW[@]}"
    mv -f "$HOST_PGO_OUT_TMP" "$HOST_PGO_OUT"
    check_link_coverage merged "$HOST_PGO_OUT"
    log "Sparse IR profile includes COFF and ThinLTO"

    PROF_SHOW="$("$HOST_LLVM_PROFDATA" show --topn=10 "$HOST_PGO_OUT")"
    printf '%s\n' "$PROF_SHOW"
    PROF_BYTES="$(stat -c%s "$HOST_PGO_OUT")"
    if [[ "$PROF_BYTES" -lt 102400 ]]; then
        echo "ERROR: Merged Host Clang PGO profile is unexpectedly small (${PROF_BYTES} bytes < 100 KiB)." >&2
        exit 1
    fi
    python3 - "$HOST_PGO_OUT" "$PROF_SHOW" "$CLANG_VER" "$ACTUAL_LLVM_COMMIT" "$ACTUAL_MINGW_COMMIT" "$HOST_CC" "$HOST_CLANG_MAJOR" <<'PY_HOST_PGO_META'
import hashlib, json, re, sys
from datetime import datetime, timezone
from pathlib import Path

prof_path = Path(sys.argv[1])
show_text = sys.argv[2]
clang_ver, llvm_commit, mingw_commit, host_cc, host_clang_major = sys.argv[3:8]

m_funcs = re.search(r"Total functions:\s*(\d+)", show_text)
m_max = re.search(r"Maximum function count:\s*(\d+)", show_text)
total_funcs = int(m_funcs.group(1)) if m_funcs else 0
max_count = int(m_max.group(1)) if m_max else 0
if total_funcs < 1000:
    raise SystemExit(f"ERROR: Host Clang PGO profile Total functions {total_funcs} < 1000")
if max_count < 1000:
    raise SystemExit(f"ERROR: Host Clang PGO profile Maximum function count {max_count} < 1000")

h = hashlib.sha256()
with prof_path.open("rb") as fh:
    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
        h.update(chunk)

meta = {
    "schema_version": 1,
    "clang_version": clang_ver,
    "llvm_commit": llvm_commit,
    "mingw_commit": mingw_commit,
    "host_compiler": host_cc,
    "host_clang_major": int(host_clang_major),
    "pgo_instrumentation": "IR",
    "vp_counters_per_site": 8,
    "total_functions": total_funcs,
    "maximum_function_count": max_count,
    "built_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "profdata_filename": prof_path.name,
    "profdata_sha256": h.hexdigest(),
    "profdata_size_bytes": prof_path.stat().st_size,
}
meta_path = prof_path.parent / "host-clang-pgo-metadata.json"
meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n")
print(f"[host-pgo] Wrote metadata: {meta_path} (functions={total_funcs}, max_count={max_count})")
PY_HOST_PGO_META

    CLANG_FULL_VERSION="$("$CLANG_ROOT/bin/clang" --version | sed -n 's/.*clang version \([0-9][0-9.]*\).*/\1/p' | head -n1)"
    python3 - "$HOST_PGO_OUT" "$CLANG_FULL_VERSION" <<'PY_HOST_PGO_VER'
import json, sys
from pathlib import Path
meta_path = Path(sys.argv[1]).parent / "host-clang-pgo-metadata.json"
meta = json.loads(meta_path.read_text(encoding="utf-8"))
meta["clang_full_version"] = sys.argv[2]
meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n")
PY_HOST_PGO_VER

    log "Host Clang Stage 1 IR PGO training complete: $HOST_PGO_OUT (${PROF_BYTES} bytes)"
    emit_toolchain_phase_summary
    if [[ "$CLEANUP" -eq 1 ]]; then
        log "Cleaning temporary work directory: $WORK_DIR"
        rm -rf "$WORK_DIR"
    fi
    exit 0
fi

# 3g. Prebuild compiler-rt profile runtime on baseline x86-64 sysroot and install to both paths
PROFILE_WIN_PATH="${RES_DIR}/lib/windows/libclang_rt.profile-x86_64.a"
PROFILE_GNU_PATH="${RES_DIR}/lib/${RUST_TARGET_TRIPLE}/libclang_rt.profile.a"
if [[ ! -f "$PROFILE_WIN_PATH" || ! -f "$PROFILE_GNU_PATH" ]]; then
    log "Prebuilding libclang_rt.profile runtime (baseline x86-64)"
    PROF_BUILD="$WORK_DIR/build-compiler-rt-profile"
    rm -rf "$PROF_BUILD"
    toolchain_phase_begin "compiler-rt-profile" "$PROF_BUILD"
    CONF=1 LTO=0 cmake -S "$LLVM_SRC/compiler-rt" -B "$PROF_BUILD" -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=OFF \
        -DCMAKE_SYSTEM_NAME=Windows \
        -DCMAKE_C_COMPILER="${TARGET_ARCH}-clang" \
        -DCMAKE_CXX_COMPILER="${TARGET_ARCH}-clang++" \
        -DCMAKE_AR="$CLANG_ROOT/bin/llvm-ar" \
        -DCMAKE_RANLIB="$CLANG_ROOT/bin/llvm-ranlib" \
        -DCMAKE_FIND_ROOT_PATH="$OUT_DIR/sysroot-x86-64" \
        -DCMAKE_C_COMPILER_TARGET="$RUST_TARGET_TRIPLE" \
        -DCMAKE_CXX_COMPILER_TARGET="$RUST_TARGET_TRIPLE" \
        -DCMAKE_ASM_COMPILER_TARGET="$RUST_TARGET_TRIPLE" \
        -DCMAKE_C_COMPILER_WORKS=1 \
        -DCMAKE_CXX_COMPILER_WORKS=1 \
        -DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY \
        -DCOMPILER_RT_DEFAULT_TARGET_ONLY=ON \
        -DCOMPILER_RT_USE_BUILTINS_LIBRARY=ON \
        -DCOMPILER_RT_BUILD_BUILTINS=OFF \
        -DCOMPILER_RT_BUILD_SANITIZERS=OFF \
        -DCOMPILER_RT_BUILD_XRAY=OFF \
        -DCOMPILER_RT_BUILD_LIBFUZZER=OFF \
        -DCOMPILER_RT_BUILD_MEMPROF=OFF \
        -DCOMPILER_RT_BUILD_ORC=OFF \
        -DCOMPILER_RT_BUILD_CTX_PROFILE=OFF \
        -DCOMPILER_RT_BUILD_PROFILE=ON
    LTO=0 GC=0 ninja -C "$PROF_BUILD" -j "$JOBS" profile
    BUILT_PROFILE_RT="$(find "$PROF_BUILD" -type f -name 'libclang_rt.profile*.a' | head -n1 || true)"
    if [[ -z "$BUILT_PROFILE_RT" || ! -f "$BUILT_PROFILE_RT" ]]; then
        echo "ERROR: libclang_rt.profile archive not produced by compiler-rt build." >&2
        exit 1
    fi
    mkdir -p "$(dirname "$PROFILE_WIN_PATH")" "$(dirname "$PROFILE_GNU_PATH")"
    cp -f "$BUILT_PROFILE_RT" "$PROFILE_WIN_PATH"
    cp -f "$BUILT_PROFILE_RT" "$PROFILE_GNU_PATH"
    toolchain_phase_end
    rm -rf "$PROF_BUILD"
    log "Installed profile runtime to $PROFILE_WIN_PATH and $PROFILE_GNU_PATH"
fi

BUILTINS_A="$CLANG_ROOT/lib/clang/${CLANG_VER}/lib/${RUST_TARGET_TRIPLE}/libclang_rt.builtins.a"
if [[ ! -f "$BUILTINS_A" ]]; then
    echo "ERROR: Missing compiler-rt builtins archive: $BUILTINS_A" >&2
    exit 1
fi

relocate_clang_symlinks "$CLANG_ROOT/bin"

if [[ "$HOST_PGO_MODE" == use && ! -s "$CLANG_ROOT/host-optimization.json" ]]; then
    toolchain_phase_begin "host-bolt"
    BOLT_ARGS=(--bin-dir "$CLANG_ROOT/bin" --work "$(mktemp -d "$WORK_DIR/bolt.XXXXXXXX")"
        --profile "$HOST_PGO_PROFDATA_ABS" --profdata-tool "$HOST_PROFDATA_READER"
        --bolt "$HOST_BOLT" --merge "$HOST_MERGE_FDATA")
    python3 -B "$SCRIPT_DIR/host_bolt.py" instrument "${BOLT_ARGS[@]}"
    run_host_clang_pgo_training_suite bolt-sample
    python3 -B "$SCRIPT_DIR/host_bolt.py" optimize "${BOLT_ARGS[@]}"
    # Re-run both cold-cache COFF links on the final, uninstrumented tools.
    run_host_clang_pgo_training_suite
    toolchain_phase_end
fi

CROSS_CLANG="$CLANG_ROOT/bin/${TARGET_ARCH}-clang"
if [[ ! -x "$CROSS_CLANG" ]]; then
    echo "ERROR: Missing cross Clang compiler: $CROSS_CLANG" >&2
    exit 1
fi
if ! "$CROSS_CLANG" --version 2>&1 | python3 -c '
import re, sys
expected = sys.argv[1]
text = sys.stdin.read()
m = re.search(r"\bclang version\s+(\d+)", text)
if not m:
    print("ERROR: Could not parse cross Clang version output", file=sys.stderr)
    raise SystemExit(1)
if m.group(1) != expected:
    print(f"ERROR: Cross Clang major version {m.group(1)} does not match CLANG_VER {expected}", file=sys.stderr)
    raise SystemExit(1)
print(f"Cross Clang major version verified: {m.group(1)}")
' "$CLANG_VER"; then
    echo "ERROR: Failed to validate $CROSS_CLANG version." >&2
    exit 1
fi

# 4. Cross-compile + CFG + PGO-profile link smoke tests (baseline x86-64)
log "Running cross-compile C, C++, CFG, and PGO-profile link smoke tests"
toolchain_phase_begin "smoke-tests"
SMOKE_DIR="$WORK_DIR/smoke"
rm -rf "$SMOKE_DIR"
mkdir -p "$SMOKE_DIR"
cat > "$SMOKE_DIR/smoke.c" <<'SMOKE_C'
#include <stdio.h>
int main(void) { volatile int s = 0; for (int i = 0; i < 10; ++i) s += i; return s == 45 ? 0 : 1; }
SMOKE_C
cat > "$SMOKE_DIR/smoke.cpp" <<'SMOKE_CPP'
#include <thread>
#include <vector>
int main() { std::vector<int> v{1, 2, 3}; int out = 0; std::thread t([&]{ out = v[2]; }); t.join(); return out == 3 ? 0 : 1; }
SMOKE_CPP
export CI_LINK_METRICS="$SCRIPT_DIR/build_metrics.py"
export CI_LINK_PHASE="smoke-tests"
export CI_LINK_TRACE="$TOOLCHAIN_ACTIVE_LINK_TRACE"
LTO=0 "$CROSS_CLANG" -mguard=cf "$SMOKE_DIR/smoke.c" -Wl,--guard-cf -o "$SMOKE_DIR/smoke-c.exe"
LTO=0 "${TARGET_ARCH}-clang++" -std=c++20 -mguard=cf "$SMOKE_DIR/smoke.cpp" -Wl,--guard-cf -o "$SMOKE_DIR/smoke-cpp.exe"
LTO=0 "$CROSS_CLANG" -O2 -fprofile-generate -mguard=cf -c "$SMOKE_DIR/smoke.c" -o "$SMOKE_DIR/smoke-pgo.o"
LTO=0 "$CROSS_CLANG" "$SMOKE_DIR/smoke-pgo.o" "$PROFILE_GNU_PATH" -Wl,--guard-cf -o "$SMOKE_DIR/smoke-pgo.exe"
unset CI_LINK_METRICS CI_LINK_PHASE CI_LINK_TRACE
rm -rf "$SMOKE_DIR"
toolchain_phase_end

# 5. Rust + targets + cargo-c
toolchain_phase_begin "rust-cargo-c-sccache"
export RUSTUP_HOME="$RUSTUP_DIR/.rustup"
export CARGO_HOME="$RUSTUP_DIR/.cargo"
export PATH="$CARGO_HOME/bin:$PATH"

if [[ ! -x "$CARGO_HOME/bin/cargo" ]]; then
    log "Installing Rust toolchain via rustup into $RUSTUP_DIR"
    curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 https://sh.rustup.rs \
        | sh -s -- -y --default-toolchain "$RUST_TOOLCHAIN" \
            --target x86_64-pc-windows-gnu,x86_64-pc-windows-gnullvm \
            --no-modify-path --profile minimal
fi

log "Ensuring Rust toolchain $RUST_TOOLCHAIN and Windows GNU targets"
"$CARGO_HOME/bin/rustup" toolchain install "$RUST_TOOLCHAIN"
"$CARGO_HOME/bin/rustup" default "$RUST_TOOLCHAIN"
"$CARGO_HOME/bin/rustup" target add --toolchain "$RUST_TOOLCHAIN" x86_64-pc-windows-gnu x86_64-pc-windows-gnullvm

if [[ -z "$LOCK_RUST_TOOLCHAIN" ]]; then
    if [[ "$RUST_TOOLCHAIN" == "stable" ]]; then
        RUST_VERSION_LINE="$("$CARGO_HOME/bin/rustc" +"$RUST_TOOLCHAIN" --version)"
        RUST_TOOLCHAIN="$(python3 -c '
import re, sys
m = re.search(r"\brustc\s+(\d+\.\d+\.\d+)\b", sys.argv[1])
if not m:
    raise SystemExit(f"ERROR: Could not identify installed stable Rust version: {sys.argv[1]}")
print(m.group(1))
' "$RUST_VERSION_LINE")"
    elif [[ "$RUST_TOOLCHAIN" == "nightly" ]]; then
        RUST_VERSION_LINE="$("$CARGO_HOME/bin/rustc" +nightly --version)"
        RUST_DATE="$(python3 -c '
import re, sys
m = re.search(r"\(([0-9a-f]{8,16}) (\d{4}-\d{2}-\d{2})\)", sys.argv[1])
if not m:
    raise SystemExit(f"ERROR: Could not identify the installed nightly Rust date: {sys.argv[1]}")
print(m.group(2))
' "$RUST_VERSION_LINE")"
        RUST_TOOLCHAIN="nightly-$RUST_DATE"
    fi
fi

if [[ ! -x "$CARGO_HOME/bin/cargo-cinstall" ]]; then
    log "Installing prebuilt cargo-c into $CARGO_HOME/bin"
    mkdir -p "$CARGO_HOME/bin"
    if ! curl -fsSL "$CARGO_C_URL" | tar -xz -C "$CARGO_HOME/bin"; then
        log "Prebuilt cargo-c download failed; falling back to cargo install --locked cargo-c"
        "$CARGO_HOME/bin/cargo" install --locked cargo-c
    fi
fi

# 5b. Latest-stable Mozilla sccache (verified against official .sha256 sidecar)
if [[ ! -x "$CARGO_HOME/bin/sccache" ]]; then
    log "Installing sccache ${SCCACHE_VER} into $CARGO_HOME/bin"
    mkdir -p "$CARGO_HOME/bin"
    SCCACHE_URL="https://github.com/mozilla/sccache/releases/download/${SCCACHE_VER}/sccache-${SCCACHE_VER}-x86_64-unknown-linux-musl.tar.gz"
    SCCACHE_TGZ="$WORK_DIR/sccache.tar.gz"
    SCCACHE_SHA_FILE="$WORK_DIR/sccache.tar.gz.sha256"
    SCCACHE_TMP="$WORK_DIR/sccache-extract"
    rm -rf "$SCCACHE_TGZ" "$SCCACHE_SHA_FILE" "$SCCACHE_TMP"
    mkdir -p "$SCCACHE_TMP"
    curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 --retry 3 --retry-delay 2 \
        -o "$SCCACHE_TGZ" "$SCCACHE_URL"
    curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 --retry 3 --retry-delay 2 \
        -o "$SCCACHE_SHA_FILE" "${SCCACHE_URL}.sha256"
    SCCACHE_EXPECTED_SHA="$(tr -d '[:space:]' < "$SCCACHE_SHA_FILE" | awk '{print $1}')"
    if [[ ! "$SCCACHE_EXPECTED_SHA" =~ ^[0-9a-fA-F]{64}$ ]]; then
        echo "ERROR: Invalid upstream sccache .sha256 checksum: '${SCCACHE_EXPECTED_SHA}'" >&2
        exit 1
    fi
    printf '%s  %s\n' "${SCCACHE_EXPECTED_SHA,,}" "$SCCACHE_TGZ" | sha256sum -c -
    tar -xzf "$SCCACHE_TGZ" --strip-components=1 -C "$SCCACHE_TMP"
    install -m 0755 "$SCCACHE_TMP/sccache" "$CARGO_HOME/bin/sccache"
    if [[ -f "$SCCACHE_TMP/LICENSE" ]]; then
        mkdir -p "$SRC_DIR/sccache"
        cp -f "$SCCACHE_TMP/LICENSE" "$SRC_DIR/sccache/LICENSE"
    fi
    rm -rf "$SCCACHE_TGZ" "$SCCACHE_SHA_FILE" "$SCCACHE_TMP"
fi
"$CARGO_HOME/bin/sccache" --version

# 6. Upstream toolchain license & notice bundle + Metadata markers
toolchain_phase_end
stop_ci_heartbeat
python3 "$SCRIPT_DIR/bundle_toolchain_licenses.py" \
    --toolchain-dir "$OUT_DIR" \
    --work-dir "$WORK_DIR" \
    --fetch-upstream \
    --embed-into-subdirs \
    --strict

printf '%s\n' "standalone-mit" > "$OUT_DIR/toolchain-builder.txt"
printf '%s\n' "$CLANG_VER" > "$OUT_DIR/clang-version.txt"
printf '%s\n' "$ACTUAL_LLVM_COMMIT" > "$OUT_DIR/llvm-commit.txt"
printf '%s\n' "$ACTUAL_MINGW_COMMIT" > "$OUT_DIR/mingw-commit.txt"
printf '%s\n' "$RUST_TOOLCHAIN" > "$OUT_DIR/rust-toolchain.txt"
printf '%s\n' "$SCCACHE_VER" > "$OUT_DIR/sccache-version.txt"
if [[ "$HOST_PGO_MODE" == "use" ]]; then
    printf '%s\n' "ir-pgo" > "$OUT_DIR/host-pgo.txt"
else
    printf '%s\n' "off" > "$OUT_DIR/host-pgo.txt"
fi
rm -f "$OUT_DIR/recipe-commit.txt"

CLANG_FULL_VERSION="$("$CLANG_ROOT/bin/clang" --version | sed -n 's/.*clang version \([0-9][0-9.]*\).*/\1/p' | head -n1)"
if [[ -z "$CLANG_FULL_VERSION" || "$CLANG_FULL_VERSION" != "${CLANG_VER}."* ]]; then
    echo "ERROR: Could not verify full Clang version '${CLANG_FULL_VERSION}' against major ${CLANG_VER}." >&2
    exit 1
fi
if [[ -n "$LOCK_CLANG_FULL_VERSION" && "$CLANG_FULL_VERSION" != "$LOCK_CLANG_FULL_VERSION" ]]; then
    echo "ERROR: Built Clang version $CLANG_FULL_VERSION does not match toolchain.lock.json ($LOCK_CLANG_FULL_VERSION)." >&2
    exit 1
fi
printf '%s\n' "$CLANG_FULL_VERSION" > "$OUT_DIR/clang-full-version.txt"
date -u +%Y-%m-%dT%H:%M:%SZ > "$OUT_DIR/built-utc.txt"
if [[ -n "$LOCK_FILE" ]]; then
    printf '%s\n' "$LOCK_FINGERPRINT" > "$OUT_DIR/.toolchain-lock.sha256"
fi

log "Standalone toolchain build complete:"
log "  BUILDER:     standalone-mit"
log "  CLANG_ROOT:  $CLANG_ROOT ($("$CLANG_ROOT/bin/clang" --version | head -n1))"
log "  LLVM_COMMIT: $ACTUAL_LLVM_COMMIT"
log "  MINGW:       $ACTUAL_MINGW_COMMIT"
log "  PROFILE_RT:  $PROFILE_WIN_PATH , $PROFILE_GNU_PATH"
log "  SYSROOTS:    $OUT_DIR/sysroot-x86-64-v3 , $OUT_DIR/sysroot-x86-64"
log "  RUST:        $("$CARGO_HOME/bin/cargo" --version)"
log "  CARGO-C:     $("$CARGO_HOME/bin/cargo-cinstall" --version)"
log "  SCCACHE:     $("$CARGO_HOME/bin/sccache" --version)"
log "  HOST_PGO:    $HOST_PGO_MODE"

emit_toolchain_phase_summary
if [[ "$CLEANUP" -eq 1 ]]; then
    log "Cleaning temporary work directory: $WORK_DIR"
    rm -rf "$WORK_DIR"
fi
