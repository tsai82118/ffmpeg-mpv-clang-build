#!/usr/bin/env python3
"""Instrument the PGO hot set of a Linux LLVM driver, then lay it out with BOLT."""

import argparse
import json
import os
from pathlib import Path
import re
import resource
import shutil
import subprocess


def run(*cmd, **kwargs):
    print("[host-bolt]", *cmd[:3], flush=True)
    subprocess.run(cmd, check=True, **kwargs)


def limits():
    # Bound BOLT before it can exhaust the runner. Keep space for the OS,
    # Actions and the profile merge. No compiler jobs run during these passes.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        if Path(path).is_file():
            value = Path(path).read_text().strip()
            if value.isdecimal():
                ram = min(ram, int(value))
    cap = min(13 << 30, ram * 4 // 5)
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    if hard != resource.RLIM_INFINITY:
        cap = min(cap, hard)
    resource.setrlimit(resource.RLIMIT_AS, (cap, hard))


def frequencies(profile):
    # llvm-profdata merge --text uses a name followed by the function hash
    # and a vector of IR counters. Local names can carry a source prefix.
    counts = {}
    lines = iter(profile.read_text(errors="replace").splitlines())
    previous = ""
    for line in lines:
        if line.startswith("# Func Hash:"):
            next(lines)
            if not next(lines).startswith("# Num Counters:"):
                raise ValueError("unrecognized IR counter count")
            size = int(next(lines))
            if not next(lines).startswith("# Counter Values:"):
                raise ValueError("unrecognized IR counters")
            count = max(int(next(lines)) for _ in range(size))
            name = re.split("[;:]", previous)[-1]
            counts[name] = max(counts.get(name, 0), count)
        previous = line
    if not counts:
        raise ValueError("missing IR profile counters")
    return counts


def select_symbols(binary, counts, budget):
    # Limit by bytes of x86 machine code, not just symbol count. Include the
    # linker and archiver even when front-end compilation dominates the run.
    output = subprocess.check_output(["nm", "-S", "--defined-only", binary], text=True, errors="replace")
    ranked = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) != 4 or fields[2] not in ("t", "T", "W"):
            continue
        name, size = fields[3], int(fields[1], 16)
        key = name.split(".llvm.")[0]
        heat = counts.get(key, 0)
        if not heat or not size:
            continue
        priority = any(s in key for s in ("3lld", "ThinLTO", "llvm_ar_main", "ArchiveWriter"))
        ranked.append((priority, heat, name, size))
    used = 0
    names = []
    for _, _, name, size in sorted(ranked, reverse=True):
        if used + size <= budget:
            names.append(name)
            used += size
    if not names:
        raise ValueError(f"No IR profile matches for {binary}")
    print(f"[host-bolt] {binary.name}: selected {len(names)} functions, {used} bytes", flush=True)
    return names


def instrument(args, drivers):
    text = args.work / "ir.txt"
    run(args.profdata_tool, "merge", "--text", args.profile, "-o", text)
    counts = frequencies(text)
    for binary in drivers:
        relocs = subprocess.check_output(["readelf", "-SW", binary], text=True)
        if ".rela.text" not in relocs:
            raise ValueError(f"Missing ELF code relocations in {binary}")
        original = args.work / binary.name
        shutil.copy2(binary, original)
        output = binary.with_name(binary.name + ".instrumented")
        selection = args.work / (binary.name + ".functions")
        for mib in (20, 8):
            names = select_symbols(original, counts, mib << 20)
            selection.write_text("\n".join(names) + "\n")
            try:
                run(args.bolt, original, "--instrument", "--no-threads",
                    f"--funcs-file-no-regex={selection}", "--instrumentation-file-append-pid",
                    f"--instrumentation-file={original}.fdata", "-o", output, preexec_fn=limits)
                break
            except subprocess.CalledProcessError:
                if mib == 8:
                    raise
                print("[host-bolt] retrying with a smaller instrumentation set", flush=True)
        output.chmod(0o755)
        output.replace(binary)


def optimize(args, drivers):
    details = {}
    for binary, tools in drivers.items():
        original = args.work / binary.name
        data = sorted(p for p in args.work.glob(binary.name + ".fdata*") if p.stat().st_size)
        if not data:
            raise ValueError(f"No instrumentation data for {tools}")
        merged = args.work / (binary.name + ".merged")
        with merged.open("wb") as stream:
            run(args.merge, *data, stdout=stream, preexec_fn=limits)
        if not merged.stat().st_size:
            raise ValueError(f"Empty BOLT profile for {tools}")
        # Always optimize the original ELF. Never ship the instrumented copy.
        output = binary.with_name(binary.name + ".optimized")
        run(args.bolt, original, "--no-threads", "--lite", f"--data={merged}",
            "--reorder-blocks=ext-tsp", "--reorder-functions=cdsort", "--split-functions",
            "--split-all-cold", "--dyno-stats", "-o", output, preexec_fn=limits)
        output.chmod(0o755)
        output.replace(binary)
        details[binary.name] = {"tools": tools, "samples": len(data), "fdata_bytes": merged.stat().st_size}
    print("[host-bolt]", details)
    (args.bin_dir.parent / "host-optimization.json").write_text(json.dumps({
        "ir_pgo": True, "lto": "thin", "allocator": "mimalloc", "bolt": "instrumentation",
        "drivers": details, "workloads": ["C17", "C++20", "llvm-ar", "MinGW COFF", "ThinLTO", "GUARD_CF"],
    }, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("instrument", "optimize"))
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--profdata-tool", required=True)
    parser.add_argument("--bolt", required=True)
    parser.add_argument("--merge", required=True)
    parser.add_argument("--tools", nargs="+", default=["clang", "clang++", "ld.lld", "llvm-ar"])
    args = parser.parse_args()
    args.work.mkdir(exist_ok=True, parents=True)
    drivers = {}
    for name in args.tools:
        binary = (args.bin_dir / name).resolve(strict=True)
        with binary.open("rb") as stream:
            magic = stream.read(4)
        if binary.parent != args.bin_dir.resolve() or magic != b"\x7fELF":
            raise ValueError(f"Expected an installed ELF driver at {binary}")
        drivers.setdefault(binary, []).append(name)
    if args.action == "instrument":
        instrument(args, drivers)
    else:
        optimize(args, drivers)


if __name__ == "__main__":
    main()
