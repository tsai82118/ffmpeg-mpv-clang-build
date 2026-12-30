#!/usr/bin/env bash
# Lightweight periodic CI heartbeat monitor (load, RAM/Swap, disk, top CPU, latest sub-build log).
# Zero dependency on procps (`ps`/`free`); works cleanly inside minimal Ubuntu/Docker containers.

CI_HEARTBEAT_PID=""
CI_HEARTBEAT_START_EPOCH=""
CI_HB_LAST_USAGE=""
CI_HB_LAST_TIME=0

_hb_cgroup_dir() {
    local cg_root="/sys/fs/cgroup"
    local rel=""
    if [[ -r /proc/self/cgroup ]]; then
        rel="$(awk -F: '$1 == "0" && $2 == "" { sub(/^\/+/, "", $3); print $3; exit }' /proc/self/cgroup 2>/dev/null || true)"
        if [[ -n "$rel" && "$rel" != *..* && -d "${cg_root}/${rel}" ]]; then
            if [[ -f "${cg_root}/${rel}/cpu.stat" || -f "${cg_root}/${rel}/memory.events" ]]; then
                printf '%s' "${cg_root}/${rel}"
                return 0
            fi
        fi
    fi
    printf '%s' "$cg_root"
}

_hb_cpu_usage_usec() {
    local cg_dir=""
    cg_dir="$(_hb_cgroup_dir)"
    awk '$1 == "usage_usec" && $2 ~ /^[0-9]+$/ { print $2; exit }' "${cg_dir}/cpu.stat" 2>/dev/null || true
}

_hb_cgroup_peak_ram() {
    local cg_dir="" peak=""
    cg_dir="$(_hb_cgroup_dir)"
    peak="$(cat "${cg_dir}/memory.peak" 2>/dev/null || true)"
    if [[ "$peak" =~ ^[0-9]+$ ]]; then
        LC_ALL=C awk -v b="$peak" 'BEGIN { printf "%.1fG", b / 1073741824.0 }'
    else
        printf 'n/a'
    fi
}

_hb_max_rss_summary() {
    if command -v ps >/dev/null 2>&1 && [[ "${CI_HEARTBEAT_FORCE_PROC_FALLBACK:-0}" != "1" ]]; then
        local ps_rss=""
        ps_rss="$(ps -eo rss=,comm= --sort=-rss 2>/dev/null | awk '
            $2 != "ps" && $2 != "awk" && $2 != "sleep" && $1 ~ /^[0-9]+$/ {
                printf "%.0fM(%s)", $1 / 1024.0, $2
                found = 1
                exit
            }
            END { if (!found) printf "n/a" }
        ')" || true
        if [[ -n "$ps_rss" ]]; then
            printf '%s' "$ps_rss"
            return 0
        fi
    fi

    python3 - <<'PY_RSS' 2>/dev/null || printf "n/a"
from pathlib import Path

best_kib = -1
best_comm = ""
skip = {"sleep", "python3", "awk", "ps", "ci_heartbeat.sh"}
for p in Path("/proc").iterdir():
    if not p.name.isdigit():
        continue
    try:
        comm = (p / "comm").read_text(encoding="utf-8", errors="replace").strip()
        if not comm or comm in skip:
            continue
        rss_kib = 0
        for line in (p / "status").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    rss_kib = int(parts[1])
                break
        if rss_kib > best_kib:
            best_kib = rss_kib
            best_comm = comm
    except OSError:
        continue

if best_kib >= 0 and best_comm:
    print(f"{best_kib / 1024.0:.0f}M({best_comm})")
else:
    print("n/a")
PY_RSS
}

_hb_avg_cpus() {
    local previous="$1" current="$2" seconds="$3"
    if [[ "$previous" =~ ^[0-9]+$ && "$current" =~ ^[0-9]+$ ]] &&
        (( seconds > 0 && current >= previous )); then
        LC_ALL=C awk -v us="$((current - previous))" -v s="$seconds" 'BEGIN { printf "%.2f", us / 1000000 / s }'
    else
        printf 'n/a'
    fi
}

_hb_mem_summary() {
    awk '
        /^MemTotal:/     { mt = $2 }
        /^MemAvailable:/ { ma = $2 }
        /^SwapTotal:/    { st = $2 }
        /^SwapFree:/     { sf = $2 }
        END {
            if (mt > 0) {
                printf "RAM %.1fG/%.1fG | Swap %.1fG/%.1fG", (mt - ma) / 1048576.0, mt / 1048576.0, (st - sf) / 1048576.0, st / 1048576.0
            } else {
                printf "RAM n/a | Swap n/a"
            }
        }
    ' /proc/meminfo 2>/dev/null || printf "RAM n/a | Swap n/a"
}

_hb_disk_summary() {
    local target="${1:-/}"
    if [[ ! -d "$target" ]]; then
        target="/"
    fi
    local out=""
    out="$(df -BG --output=avail,pcent "$target" 2>/dev/null | awk 'NR==2 { gsub(/^[ \t]+/, "", $1); gsub(/^[ \t]+/, "", $2); printf "%sfree (%s)", $1, $2 }')" || true
    if [[ -z "$out" ]]; then
        out="$(df -h "$target" 2>/dev/null | awk 'NR==2 { printf "%sfree (%s)", $4, $5 }')" || true
    fi
    printf '%s' "${out:-n/a}"
}

_hb_top_summary() {
    if command -v ps >/dev/null 2>&1 && [[ "${CI_HEARTBEAT_FORCE_PROC_FALLBACK:-0}" != "1" ]]; then
        local ps_out=""
        ps_out="$(ps -eo pcpu=,comm= --sort=-pcpu 2>/dev/null | awk '
            $2 != "ps" && $2 != "awk" && $2 != "sleep" && ($1 + 0) >= 1.0 {
                printf "%s%s(%.0f%%)", (n > 0 ? ", " : ""), $2, $1
                n++
                if (n >= 4) exit
            }
            END { if (n == 0) printf "idle" }
        ')" || true
        if [[ -n "$ps_out" ]]; then
            printf '%s' "$ps_out"
            return 0
        fi
    fi

    python3 - <<'PY_PROC' 2>/dev/null || printf "n/a"
from pathlib import Path

rows = []
skip = {"sleep", "python3", "find", "sort", "awk", "ci_heartbeat.sh"}
for p in Path("/proc").iterdir():
    if not p.name.isdigit():
        continue
    try:
        comm = (p / "comm").read_text(encoding="utf-8", errors="replace").strip()
        if not comm or comm in skip:
            continue
        stat_txt = (p / "stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat_txt.rfind(")")
        if rparen < 0:
            continue
        fields = stat_txt[rparen + 2 :].split()
        if len(fields) < 13:
            continue
        state = fields[0]
        ticks = int(fields[11]) + int(fields[12])
        is_active = 1 if state in ("R", "D") else 0
        rows.append((is_active, ticks, comm, state))
    except OSError:
        continue

rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
picked = [f"{comm}({state})" for _, _, comm, state in rows[:4]]
print(", ".join(picked) if picked else "idle")
PY_PROC
}

_hb_latest_subbuild_log() {
    local watch_dir="${1:-}"
    if [[ -z "$watch_dir" || ! -d "$watch_dir" ]]; then
        return 0
    fi
    local latest=""
    latest="$(find "$watch_dir" -maxdepth 6 -type f \
        \( -name '*-build-out.log' -o -name '*-configure-out.log' -o -name '*-install-out.log' -o -name '*-build-err.log' \) \
        -mmin -15 -printf '%T@ %p\n' 2>/dev/null | sort -nr | head -n1 | cut -d' ' -f2-)" || true
    if [[ -z "$latest" || ! -f "$latest" ]]; then
        return 0
    fi
    python3 - "$latest" <<'PY_LOG' 2>/dev/null || true
import os
import re
import sys
from pathlib import Path

p = Path(sys.argv[1])
try:
    size = p.stat().st_size
    with p.open("rb") as fh:
        if size > 8192:
            fh.seek(-8192, os.SEEK_END)
        chunk = fh.read().decode("utf-8", errors="replace")
except OSError:
    raise SystemExit(0)

ansi_re = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
lines = [ansi_re.sub("", part).strip() for part in re.split(r"[\r\n]+", chunk)]
lines = [" ".join(ln.split()) for ln in lines if ln.strip()]
if not lines:
    raise SystemExit(0)
msg = lines[-1]
if len(msg) > 120:
    msg = msg[:117] + "..."
print(f" | log({p.name}): {msg}")
PY_LOG
}

ci_heartbeat_sample() {
    local watch_dir="${1:-/}"
    local label="${2:-build}"
    local now_epoch="" ts="" elapsed_m="0" load="" cpus="" mem="" peak_ram="" max_rss="" disk="" top="" log_tail=""
    local usage="" avg_cpus="" progress="" sample="" helper=""
    now_epoch="$(date +%s)"
    usage="$(_hb_cpu_usage_usec)"
    avg_cpus="$(_hb_avg_cpus "$CI_HB_LAST_USAGE" "$usage" "$((now_epoch - CI_HB_LAST_TIME))")"
    CI_HB_LAST_USAGE="$usage"
    CI_HB_LAST_TIME="$now_epoch"
    if [[ -n "${CI_HEARTBEAT_START_EPOCH:-}" ]]; then
        elapsed_m="$(( (now_epoch - CI_HEARTBEAT_START_EPOCH) / 60 ))"
    fi
    ts="$(date -u +%H:%M:%SZ)"
    load="$(awk '{printf "%s/%s/%s", $1, $2, $3}' /proc/loadavg 2>/dev/null || echo 'n/a')"
    cpus="$(nproc 2>/dev/null || echo '?')"
    mem="$(_hb_mem_summary)"
    peak_ram="$(_hb_cgroup_peak_ram)"
    max_rss="$(_hb_max_rss_summary)"
    disk="$(_hb_disk_summary "$watch_dir")"
    top="$(_hb_top_summary)"
    log_tail="$(_hb_latest_subbuild_log "$watch_dir")"
    if [[ "$label" == tc:* && -n "${TOOLCHAIN_ACTIVE_NINJA:-}" ]]; then
        helper="$(dirname "${BASH_SOURCE[0]}")/ci_ninja_progress.py"
        if [[ -f "$helper" ]] && sample="$(python3 -B "$helper" "$TOOLCHAIN_ACTIVE_NINJA" "${CI_HB_NINJA_STATE:-}" 2>/dev/null)" &&
                [[ "$sample" == *$'\t'* ]]; then
            CI_HB_NINJA_STATE="${sample%%$'\t'*}"
            progress=" | ${sample#*$'\t'}"
        else
            CI_HB_NINJA_STATE=""
        fi
    fi

    printf '[monitor %s +%sm | %s] load=%s (%sc) | interval_avg_cpus=%s | %s | peak_ram=%s | max_rss=%s | Disk %s | top: %s%s%s\n' \
        "$ts" "$elapsed_m" "$label" "$load" "$cpus" "$avg_cpus" "$mem" "$peak_ram" "$max_rss" "$disk" "$top" "$progress" "$log_tail"
}

stop_ci_heartbeat() {
    if [[ -n "${CI_HEARTBEAT_PID:-}" ]]; then
        kill "$CI_HEARTBEAT_PID" 2>/dev/null || true
        wait "$CI_HEARTBEAT_PID" 2>/dev/null || true
        CI_HEARTBEAT_PID=""
    fi
}

start_ci_heartbeat() {
    local watch_dir="${1:-/}"
    local interval="${2:-90}"
    local label="${3:-build}"
    # The monitor subshell inherits the first sample. Never span two Ninja phases.
    local CI_HB_LAST_USAGE="" CI_HB_LAST_TIME=0 CI_HB_NINJA_STATE=""
    stop_ci_heartbeat
    if ! [[ "$interval" =~ ^[0-9]+$ ]] || [[ "$interval" -le 0 ]]; then
        return 0
    fi
    CI_HEARTBEAT_START_EPOCH="$(date +%s)"
    ci_heartbeat_sample "$watch_dir" "${label}:start" || true
    (
        SLEEP_PID=""
        trap '[[ -n "$SLEEP_PID" ]] && kill "$SLEEP_PID" 2>/dev/null || true; exit 0' TERM INT
        while true; do
            sleep "$interval" &
            SLEEP_PID=$!
            wait "$SLEEP_PID" || exit 0
            SLEEP_PID=""
            ci_heartbeat_sample "$watch_dir" "$label" || true
        done
    ) &
    CI_HEARTBEAT_PID=$!
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    set -euo pipefail
    if [[ "${1:-}" == "--once" ]]; then
        CI_HEARTBEAT_START_EPOCH="$(date +%s)"
        ci_heartbeat_sample "${2:-/}" "${3:-manual}"
    else
        echo "Usage: source scripts/ci_heartbeat.sh | bash scripts/ci_heartbeat.sh --once <watch_dir> [label]" >&2
        exit 2
    fi
fi
