#!/usr/bin/env python3
"""Read-only, console-only telemetry for runner, Ninja builds, and link invocations."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

try:
    import resource
except ImportError:  # Windows host compatibility for offline tests.
    resource = None  # type: ignore[assignment]

NA = "n/a"
DEFAULT_CGROUP = Path("/sys/fs/cgroup")
CACHE_KEYS = ("direct_cache_hit", "preprocessed_cache_hit", "cache_miss")
EXTRA_KEYS = ("local_storage_write", "cleanups_performed", "compile_failed", "internal_error")
STAMP = re.compile(rb"(?:^|/)(ffmpeg|mpv)-stamp/\1-build$")

COMPILE_EXTS = (".o", ".obj", ".lo", ".pcm", ".gch")
LINK_EXTS = (".exe", ".dll", ".so", ".a", ".lib")
PROBE_TARGET_RE = re.compile(
    r"(?:cmTC_|CompilerId|conftest|^a\.out$|testCCompiler|testCXXCompiler)",
    re.IGNORECASE,
)
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._+-]+")
SAFE_PHASE_RE = re.compile(r"[^A-Za-z0-9._:-]+")

REASON = r"available|limited|pressure|oom|swap|unknown|fixed"
SECONDS = r"([0-9]{1,12}\.[0-9]{1,6})"
LINK = re.compile(
    rf"link (ffmpeg|mpv) ([0-9]{{1,9}}) ({REASON}) {SECONDS} {SECONDS} "
    rf"([0-9]{{1,15}}) {SECONDS} ([0-9]{{1,3}})"
)
BUILD = re.compile(
    rf"build (ffmpeg|mpv) ([0-9]{{1,9}}) ({REASON}|busy|config) {SECONDS} "
    r"(na|[0-9]{1,20}) (na|[0-9]{1,20}) ([0-9]{1,3})"
)
COMPILE = re.compile(rf"cc (ffmpeg|mpv) {SECONDS} {SECONDS} {SECONDS} {SECONDS}")
LINK_MEAS = re.compile(
    rf"link_meas ([A-Za-z0-9._:-]{{1,64}}) ([A-Za-z0-9._+-]{{1,80}}) "
    rf"{SECONDS} {SECONDS} ([0-9]{{1,15}}) ([0-9]{{1,3}})"
)
PHASE_LINE = re.compile(
    r"phase ([A-Za-z0-9._:-]{1,64}) (n/a|[0-9]{1,12}\.[0-9]{2}) "
    r"(n/a|[0-9]{1,6}\.[0-9]{2}) (n/a|[0-9]{1,15}) "
    r"(n/a|[0-9]{1,12}\.[0-9]{2}) ([0-9]{1,9}) ([0-9]{1,9})"
)


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return ""


def resolve_cgroup_dir(default: Path = DEFAULT_CGROUP) -> Path:
    """Resolve the active cgroup v2 directory via /proc/self/cgroup when available."""
    proc_cg = read(Path("/proc/self/cgroup"))
    if proc_cg:
        for line in proc_cg.splitlines():
            if line.startswith("0::"):
                rel = line[3:].strip().lstrip("/")
                if rel and ".." not in Path(rel).parts:
                    cand = default / rel
                    if cand.is_dir() and ((cand / "cpu.stat").is_file() or (cand / "memory.events").is_file()):
                        return cand
                break
    return default


def probe(*command: str) -> str:
    try:
        return subprocess.check_output(
            command,
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""


def number(value: str) -> int | None:
    return int(value) if re.fullmatch(r"[0-9]{1,20}", value) else None


def safe_phase(phase: str) -> str:
    cleaned = SAFE_PHASE_RE.sub("-", phase).strip("-")[:64]
    return cleaned or "build"


def root_disk() -> tuple[str, str]:
    """Prefer known runner aliases. Never emit mount paths, UUIDs, or arbitrary device names."""
    mount = probe("findmnt", "-rn", "-o", "SOURCE,FSTYPE", "/").split()
    lines = probe("df", "-PT", "/").splitlines()
    disk = lines[-1].split() if len(lines) >= 2 else []
    sources = [row[0].partition("[")[0] for row in (mount, disk) if row]
    fs = next(
        (
            row[1]
            for row in (mount, disk)
            if len(row) > 1
            and row[1] in {"ext2", "ext3", "ext4", "xfs", "btrfs", "overlay", "tmpfs", "zfs", "f2fs"}
        ),
        NA,
    )
    if "/dev/mapper/cow-root" in sources:
        return "cow-root", fs
    if "/dev/root" in sources:
        return "root", fs
    for source in sources:
        for pattern, kind in (
            (r"/dev/nvme\d+n\d+(?:p\d+)?", "nvme"),
            (r"/dev/[sv]d[a-z]+\d*", "disk"),
            (r"/dev/(?:dm-\d+|mapper/.+)", "device-mapper"),
            (r"/dev/loop\d+", "loop"),
            (r"overlay", "overlay"),
        ):
            if re.fullmatch(pattern, source):
                return kind, fs
    return "other", fs


def runner() -> None:
    # Allowlist fields. Never print the full environment, host name, or disk identifiers.
    cpu: dict[str, str] = {}
    for line in probe("lscpu").splitlines():
        key, _, value = line.partition(":")
        cpu[key.strip()] = value.strip()
    model = re.sub(r"[^a-zA-Z0-9 .()+@_-]", "", cpu.get("Model name", ""))[:100]
    image = os.environ.get("ImageVersion", "")
    if not re.fullmatch(r"[0-9.]{1,32}", image):
        image = NA
    root, fs = root_disk()
    threads = number(cpu.get("Thread(s) per core", ""))
    print(
        f'[runner] image_version={image} cpu="{model or NA}" logical_cpus={os.cpu_count() or NA} '
        f"threads_per_core={threads if threads is not None else NA} root={root} fs={fs}"
    )


def counters(text: str, keys: tuple[str, ...]) -> dict[str, int | None]:
    result: dict[str, int | None] = {}
    for line in text.splitlines():
        fields = line.split()
        if fields and fields[0] in keys:
            result[fields[0]] = number(fields[1]) if len(fields) == 2 else None
    return result


def snapshot(phase: str, log: Path | None, cgroup: Path | None = None) -> dict:
    cg = cgroup if cgroup is not None else resolve_cgroup_dir()
    data: dict = counters(read(cg / "cpu.stat"), ("usage_usec", "nr_throttled", "throttled_usec"))
    data.update(counters(read(cg / "memory.events"), ("oom", "oom_kill")))
    if phase == "main":
        ccache_raw = probe("ccache", "--print-stats")
        if ccache_raw:
            data["ccache"] = counters(ccache_raw, CACHE_KEYS + EXTRA_KEYS + ("stats_zeroed_timestamp",))
    if log is not None:
        try:
            stat = log.stat()
            data["log"] = [stat.st_ino, stat.st_size]
        except FileNotFoundError:
            data["log"] = [None, 0]
        except OSError:
            pass
    data["time"] = time.monotonic()
    return data


def delta(before: dict, after: dict, key: str) -> int | None:
    a, b = before.get(key), after.get(key)
    return b - a if a is not None and b is not None and b >= a else None


def cache_delta(before: dict, after: dict) -> tuple[tuple[int, int, int] | None, str | None]:
    reset = "stats_zeroed_timestamp"
    if (reset in before or reset in after) and (
        before.get(reset) is None or before[reset] != after.get(reset)
    ):
        return None, "stats reset or unavailable"
    values = tuple(delta(before, after, key) for key in CACHE_KEYS)
    if None in values:
        return None, "missing or decreased counters"
    return values, None  # type: ignore[return-value]


def cache_summary(before: dict, after: dict) -> str:
    values, error = cache_delta(before, after)
    if error or values is None:
        return f"hit_rate=n/a ({error})"
    direct, preprocessed, misses = values
    hits = direct + preprocessed
    calls = hits + misses
    rate = f"{100 * hits / calls:.2f}%" if calls else NA
    parts = [
        (
            f"cacheable={calls} hits={hits} direct={direct} preprocessed={preprocessed} "
            f"misses={misses} hit_rate={rate}"
        )
    ]
    for key in EXTRA_KEYS:
        value = delta(before, after, key)
        if value is not None:
            parts.append(f"{key}={value}")
    return " ".join(parts)


def _merge_interval_wall_s(intervals: list[tuple[int, int]]) -> float:
    if not intervals:
        return 0.0
    intervals.sort()
    end_ms = intervals[0][0]
    total_ms = 0
    for start_ms, finish_ms in intervals:
        if finish_ms <= start_ms:
            continue
        if finish_ms > max(end_ms, start_ms):
            total_ms += finish_ms - max(end_ms, start_ms)
            end_ms = finish_ms
    return total_ms / 1000.0


def ninja_compile_stats(log: Path | None, cursor: list | None) -> dict | None:
    """Summarize new .ninja_log edges after cursor, separating compile and link targets."""
    if log is None or not log.is_file():
        return None
    inode, offset = (cursor[0], cursor[1]) if cursor and len(cursor) == 2 else (None, 0)
    compile_intervals: list[tuple[int, int]] = []
    link_intervals: list[tuple[int, int]] = []
    compile_sum_ms = 0
    max_compile_ms = 0
    max_link_ms = 0
    targets = 0
    try:
        with log.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            if cursor and ((inode is not None and stat.st_ino != inode) or stat.st_size < offset):
                return None
            if offset:
                stream.seek(offset)
            for raw_line in stream:
                if not raw_line or raw_line.startswith(b"#"):
                    continue
                fields = raw_line.split(b"\t", 4)
                if len(fields) != 5:
                    continue
                try:
                    start_ms, end_ms = int(fields[0]), int(fields[1])
                except ValueError:
                    continue
                if start_ms < 0 or end_ms < start_ms:
                    continue
                dur_ms = end_ms - start_ms
                target = fields[3].decode("utf-8", "replace").replace("\\", "/").lower()
                targets += 1
                if target.endswith(COMPILE_EXTS):
                    compile_intervals.append((start_ms, end_ms))
                    compile_sum_ms += dur_ms
                    if dur_ms > max_compile_ms:
                        max_compile_ms = dur_ms
                elif target.endswith(LINK_EXTS) or target.startswith("bin/") or "/bin/" in target:
                    link_intervals.append((start_ms, end_ms))
                    if dur_ms > max_link_ms:
                        max_link_ms = dur_ms
    except OSError:
        return None
    if targets == 0:
        return None
    return {
        "targets": targets,
        "compile_targets": len(compile_intervals),
        "compile_wall_s": _merge_interval_wall_s(compile_intervals),
        "compile_edge_sum_s": compile_sum_ms / 1000.0,
        "max_compile_s": max_compile_ms / 1000.0,
        "link_targets": len(link_intervals),
        "link_wall_s": _merge_interval_wall_s(link_intervals),
        "max_link_s": max_link_ms / 1000.0,
    }


def build_times(log: Path | None, cursor: list | None) -> dict[str, str]:
    """ExternalProject build edges include linking. Ignore old and compacted logs."""
    times: dict[str, str] = {}
    if log is None or cursor is None or len(cursor) != 2:
        return times
    inode, offset = cursor
    try:
        with log.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            if (inode is not None and stat.st_ino != inode) or stat.st_size < offset:
                return times
            stream.seek(offset)
            for line in stream:
                fields = line.split(b"\t", 4)
                if len(fields) != 5 or not (match := STAMP.search(fields[3])):
                    continue
                start, end = int(fields[0]), int(fields[1])
                if 0 <= start <= end:
                    times[match[1].decode()] = f"{(end - start) / 1000:.2f}"
    except (OSError, ValueError):
        return {}
    return times


def _child_rusage() -> tuple[float, int]:
    if resource is None:
        return 0.0, 0
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return float(usage.ru_utime + usage.ru_stime), int(usage.ru_maxrss)


def _extract_link_target(argv: list[str]) -> str:
    raw_out = ""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "-o" and i + 1 < len(argv):
            raw_out = argv[i + 1]
            i += 2
            continue
        if arg.startswith("-o") and len(arg) > 2:
            raw_out = arg[2:]
        elif arg.upper().startswith("/OUT:") and len(arg) > 5:
            raw_out = arg[5:]
        i += 1
    if not raw_out:
        return "unknown"
    base = Path(raw_out.replace("\\", "/")).name
    if PROBE_TARGET_RE.search(base):
        return ""
    cleaned = SAFE_NAME_RE.sub("_", base).strip("_")[:80]
    return cleaned or "unknown"


def measure_link(phase: str, trace_path: Path, argv: list[str]) -> int:
    """Measure a single link subprocess (dedicated child for RUSAGE_CHILDREN accuracy)."""
    if not argv:
        return 2
    target = _extract_link_target(argv)
    started = time.monotonic()
    try:
        rc = subprocess.call(argv)
    except OSError as exc:
        print(f"ERROR: cannot launch link command (errno={exc.errno})", file=sys.stderr)
        return 127 if isinstance(exc, FileNotFoundError) else 126
    elapsed = max(0.0, time.monotonic() - started)
    rc = rc if rc >= 0 else 128 - rc
    if target:
        cpu_s, max_rss_kib = _child_rusage()
        try:
            with trace_path.open("a", encoding="ascii") as stream:
                stream.write(
                    f"link_meas {safe_phase(phase)} {target} "
                    f"{elapsed:.6f} {cpu_s:.6f} {max(0, max_rss_kib)} {rc}\n"
                )
        except OSError:
            pass
    return rc


def link_report(phase: str, lines: list[str]) -> dict:
    """Emit validated per-link and aggregate summary lines without raw trace text."""
    expected_phase = safe_phase(phase)
    entries: list[tuple[int, str, float, float, int, int]] = []
    idx = 0
    for line in lines:
        match = LINK_MEAS.fullmatch(line.strip())
        if not match or match[1] != expected_phase:
            continue
        idx += 1
        target = match[2]
        wall_s = float(match[3])
        cpu_s = float(match[4])
        rss_kib = int(match[5])
        rc = int(match[6])
        entries.append((idx, target, wall_s, cpu_s, rss_kib, rc))

    if not entries:
        return {"links": 0, "total_wall_s": 0.0, "total_cpu_s": 0.0, "max_rss_mib": 0.0, "failed": 0}

    if len(entries) <= 20:
        selected = entries
    else:
        top_ids = {
            e[0]
            for e in sorted(entries, key=lambda e: (e[2], e[4]), reverse=True)[:15]
        }
        chosen_ids = set(top_ids)
        for e in entries:
            if e[5] != 0 or e[2] >= 0.5 or (e[4] / 1024.0) >= 64.0:
                chosen_ids.add(e[0])
        selected = [e for e in entries if e[0] in chosen_ids]
        if len(selected) > 25:
            must = [e for e in selected if e[5] != 0 or e[0] in top_ids]
            rest = [e for e in selected if e not in must]
            keep = must + rest[: max(0, 25 - len(must))]
            selected = sorted(keep, key=lambda e: e[0])

    for i, target, wall_s, cpu_s, rss_kib, rc in selected:
        print(
            f"[link-perf] phase={expected_phase} target={target} link={i} "
            f"wall_s={wall_s:.3f} cpu_s={cpu_s:.3f} max_rss_mib={rss_kib / 1024.0:.2f} exit_code={rc}"
        )

    total_wall_s = sum(e[2] for e in entries)
    total_cpu_s = sum(e[3] for e in entries)
    max_rss_kib = max(e[4] for e in entries)
    slowest = max(entries, key=lambda e: e[2])
    failed = sum(1 for e in entries if e[5] != 0)
    max_rss_mib = max_rss_kib / 1024.0
    print(
        f"[link-summary] phase={expected_phase} links={len(entries)} "
        f"total_wall_s={total_wall_s:.3f} total_cpu_s={total_cpu_s:.3f} "
        f"max_rss_mib={max_rss_mib:.2f} slowest={slowest[1]}:{slowest[2]:.3f}s failed={failed}"
    )
    return {
        "links": len(entries),
        "total_wall_s": total_wall_s,
        "total_cpu_s": total_cpu_s,
        "max_rss_mib": max_rss_mib,
        "slowest_target": slowest[1],
        "slowest_wall_s": slowest[2],
        "failed": failed,
    }


def compile_summary(calls: list[tuple[float, float, float, float]]) -> str:
    """Union of active Clang -c intervals, excluding gaps and link-only time."""
    if not calls:
        return "calls=0 wall_s=n/a span_s=n/a cpu_s=n/a avg_cpus=n/a"
    end = wall = cpu = 0.0
    calls.sort()
    for start, duration, user, system in calls:
        wall += max(0.0, start + duration - max(end, start))
        end = max(end, start + duration)
        cpu += user + system
    cores = f"{cpu / wall:.2f}" if wall else NA
    return (
        f"calls={len(calls)} wall_s={wall:.3f} span_s={end - calls[0][0]:.3f} "
        f"cpu_s={cpu:.3f} avg_cpus={cores}"
    )


def terminal_report(phase: str, lines: list[str]) -> None:
    for target in ("ffmpeg", "mpv"):
        tag = f"phase={phase} target={target}"
        calls: list[tuple[float, float, float, float]] = []
        links = failures = fallbacks = 0
        total = 0.0
        peak = 0
        for line in lines:
            if match := COMPILE.fullmatch(line.replace(",", ".")):
                if match[1] == target:
                    calls.append(tuple(map(float, match.groups()[1:])))  # type: ignore[arg-type]
            elif (match := BUILD.fullmatch(line)) and match[1] == target:
                _, jobs, reason, prepass, hits, misses, rc = match.groups()
                print(
                    f"[terminal-compile] {tag} jobs={jobs if jobs != '0' else NA} reason={reason} "
                    f"scope=clang-c {compile_summary(calls)} object_pass_s={float(prepass):.3f} "
                    f"cache_scope=build-window cache_hits={NA if hits == 'na' else hits} "
                    f"cache_misses={NA if misses == 'na' else misses} build_exit={rc}"
                )
                calls.clear()
            elif (match := LINK.fullmatch(line)) and match[1] == target:
                _, jobs, reason, wall, cpu, rss, wait, rc = match.groups()
                links += 1
                failures += int(rc) != 0
                fallbacks += jobs == "2" and reason != "fixed"
                total += float(wall)
                peak = max(peak, int(rss))
                print(
                    f"[thinlto-perf] {tag} link={links} jobs={jobs} reason={reason} "
                    f"wall_s={wall} cpu_s={cpu} max_rss_mib={int(rss) / 1024:.2f} "
                    f"lock_wait_s={wait} exit_code={rc}"
                )
        if links:
            print(
                f"[thinlto-summary] {tag} links={links} total_wall_s={total:.3f} "
                f"max_rss_mib={peak / 1024:.2f} fallback_count={fallbacks} failed={failures}"
            )


def report(
    phase: str,
    log: Path | None,
    before: dict | None,
    link_trace: Path | None = None,
    phase_log: Path | None = None,
    cgroup: Path | None = None,
) -> None:
    cg = cgroup if cgroup is not None else resolve_cgroup_dir()
    after = snapshot(phase, log, cgroup=cg)
    prev = before if isinstance(before, dict) else {}
    elapsed = (
        max(0.0, float(after["time"]) - float(prev["time"]))
        if isinstance(prev.get("time"), (int, float))
        else None
    )
    usage = delta(prev, after, "usage_usec")
    cores = (
        f"{usage / 1e6 / elapsed:.2f}"
        if usage is not None and elapsed is not None and elapsed > 0
        else NA
    )
    elapsed_s = f"{elapsed:.2f}" if elapsed is not None else NA
    parts = [f"[build-perf] phase={safe_phase(phase)} wall_s={elapsed_s} avg_cpus={cores}"]
    times = build_times(log, prev.get("log"))
    if times or phase in ("main", "pgo-gen"):
        parts.append(f"ffmpeg_build_s={times.get('ffmpeg', NA)} mpv_build_s={times.get('mpv', NA)}")
    for key in ("nr_throttled", "throttled_usec", "oom", "oom_kill"):
        value = delta(prev, after, key)
        parts.append(f"{key}={value if value is not None else NA}")
    peak_ram_mib: int | None = None
    for key in ("memory.peak", "memory.swap.peak"):
        peak = number(read(cg / key))
        mib = peak // (2**20) if peak is not None else None
        if key == "memory.peak":
            peak_ram_mib = mib
        parts.append(f"cgroup_{key}_MiB={mib if mib is not None else NA}")
    print(" ".join(parts))

    compile_targets = 0
    cstats = ninja_compile_stats(log, prev.get("log"))
    if cstats is not None:
        compile_targets = int(cstats["compile_targets"])
        print(
            f"[compile-stats] phase={safe_phase(phase)} targets={cstats['targets']} "
            f"compile_targets={compile_targets} compile_wall_s={cstats['compile_wall_s']:.2f} "
            f"compile_edge_sum_s={cstats['compile_edge_sum_s']:.2f} max_compile_s={cstats['max_compile_s']:.2f} "
            f"link_targets={cstats['link_targets']} link_wall_s={cstats['link_wall_s']:.2f} "
            f"max_link_s={cstats['max_link_s']:.2f}"
        )

    link_stats = {"links": 0, "max_rss_mib": 0.0}
    if link_trace is not None and link_trace.is_file():
        link_lines = read(link_trace).splitlines()
        if link_lines:
            link_stats = link_report(phase, link_lines)

    trace = os.environ.get("CI_THINLTO_TRACE")
    if trace:
        lines = read(Path(trace)).splitlines()
        counts = Counter(line for line in lines if line.startswith(("ffmpeg ", "mpv ")))
        for line, count in sorted(counts.items()):
            if re.fullmatch(r"(ffmpeg|mpv) [23] (available|limited|pressure|oom|swap|unknown)", line):
                package, jobs, reason = line.split()
                print(f"[thinlto] phase={phase} target={package} jobs={jobs} reason={reason} links={count}")
        if not counts and os.environ.get("CI_THINLTO_HELPER"):
            print(f"[thinlto] phase={phase} no eligible links observed")
        terminal_report(phase, lines)

    if phase == "main" and isinstance(prev.get("ccache"), dict) and isinstance(after.get("ccache"), dict):
        print("[ccache] phase=main delta", cache_summary(prev["ccache"], after["ccache"]))

    if phase_log is not None:
        peak_str = str(peak_ram_mib) if peak_ram_mib is not None else NA
        link_rss_str = f"{link_stats['max_rss_mib']:.2f}" if link_stats["links"] else NA
        try:
            with phase_log.open("a", encoding="ascii") as stream:
                stream.write(
                    f"phase {safe_phase(phase)} {elapsed_s} {cores} "
                    f"{peak_str} {link_rss_str} {link_stats['links']} {compile_targets}\n"
                )
        except OSError:
            pass


def phase_summary(phase_log: Path) -> None:
    """Print per-phase and aggregate toolchain telemetry from a temporary phase log."""
    if not phase_log.is_file():
        return
    rows: list[tuple[str, str, str, str, str, int, int]] = []
    for raw in read(phase_log).splitlines():
        match = PHASE_LINE.fullmatch(raw.strip())
        if not match:
            continue
        rows.append(
            (
                match[1],
                match[2],
                match[3],
                match[4],
                match[5],
                int(match[6]),
                int(match[7]),
            )
        )
    if not rows:
        return
    total_wall = 0.0
    max_peak_ram: int | None = None
    max_link_rss: float | None = None
    total_links = 0
    total_compile_targets = 0
    for pname, wall_s, avg_cpus, peak_mib, link_rss_mib, links, compile_targets in rows:
        print(
            f"[toolchain-phase] phase={pname} wall_s={wall_s} avg_cpus={avg_cpus} "
            f"cgroup_peak_mib={peak_mib} link_max_rss_mib={link_rss_mib} "
            f"links={links} compile_targets={compile_targets}"
        )
        if wall_s != NA:
            total_wall += float(wall_s)
        if peak_mib != NA:
            pv = int(peak_mib)
            max_peak_ram = pv if max_peak_ram is None else max(max_peak_ram, pv)
        if link_rss_mib != NA:
            lv = float(link_rss_mib)
            max_link_rss = lv if max_link_rss is None else max(max_link_rss, lv)
        total_links += links
        total_compile_targets += compile_targets

    print(
        f"[toolchain-phases] phases={len(rows)} total_wall_s={total_wall:.2f} "
        f"max_cgroup_peak_mib={max_peak_ram if max_peak_ram is not None else NA} "
        f"max_link_rss_mib={f'{max_link_rss:.2f}' if max_link_rss is not None else NA} "
        f"total_links={total_links} total_compile_targets={total_compile_targets}"
    )


def _ninja_log_path(directory: str | None) -> Path | None:
    if not directory:
        return None
    p = Path(directory)
    return p if p.name == ".ninja_log" else p / ".ninja_log"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["runner"]:
        runner()
        return 0
    if not args:
        print("expected runner, start, finish, measure-link, or phase-summary", file=sys.stderr)
        return 2

    action = args[0]
    if action == "start":
        if len(args) < 2:
            print("usage: build_metrics.py start <phase> [ninja_dir]", file=sys.stderr)
            return 2
        phase = args[1]
        log_path = _ninja_log_path(args[2] if len(args) >= 3 else "")
        print(json.dumps(snapshot(phase, log_path)))
        return 0

    if action == "finish":
        parser = argparse.ArgumentParser(prog="build_metrics.py finish")
        parser.add_argument("phase")
        parser.add_argument("ninja_dir")
        parser.add_argument("snapshot_json")
        parser.add_argument("--link-trace", default="")
        parser.add_argument("--phase-log", default="")
        ns = parser.parse_args(args[1:])
        try:
            before = json.loads(ns.snapshot_json) if ns.snapshot_json else {}
        except json.JSONDecodeError:
            before = {}
        report(
            ns.phase,
            _ninja_log_path(ns.ninja_dir),
            before,
            link_trace=Path(ns.link_trace) if ns.link_trace else None,
            phase_log=Path(ns.phase_log) if ns.phase_log else None,
        )
        return 0

    if action == "measure-link":
        if len(args) < 4:
            print("usage: build_metrics.py measure-link <phase> <trace_path> -- <cmd...>", file=sys.stderr)
            return 2
        phase, trace_path = args[1], Path(args[2])
        cmd = args[4:] if args[3] == "--" else args[3:]
        return measure_link(phase, trace_path, cmd)

    if action == "phase-summary":
        if len(args) != 2:
            print("usage: build_metrics.py phase-summary <phase_log>", file=sys.stderr)
            return 2
        phase_summary(Path(args[1]))
        return 0

    print("expected runner, start, finish, measure-link, or phase-summary", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
