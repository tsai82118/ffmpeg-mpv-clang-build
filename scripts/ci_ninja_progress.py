#!/usr/bin/env python3
"""Read-only, per-Ninja-phase progress for the existing toolchain heartbeat."""

import json
import os
from pathlib import Path
import re
import sys


def snapshot(directory, proc=Path("/proc")):
    root = directory.resolve()
    ticks = os.sysconf("SC_CLK_TCK")
    uptime = float((proc / "uptime").read_text().split()[0])
    state = {"outputs": None, "tasks": {}, "oldest_compile": 0, "oldest_link": 0}
    try:
        # Multi-output edges can write several rows. Report outputs, not jobs.
        with (root / ".ninja_log").open("rb") as stream:
            state["outputs"] = sum(line.count(b"\t") >= 4 and line.endswith(b"\n") for line in stream)
    except OSError:
        pass
    for p in proc.iterdir():
        if not p.name.isdigit():
            continue
        try:
            name = (p / "comm").read_text().strip()
            if re.fullmatch(r"(ld(?:\.lld)?|lld|lld-link)(?:-\d+)?", name):
                kind = "link"
            elif re.fullmatch(r"(?:clang(?:\+\+)?|(?:clang|llvm)-tblgen|cc1plus|g\+\+)(?:-\d+)?", name):
                kind = "compile"
            elif name == "ninja":
                kind = "ninja"
            else:
                continue
            if not (p / "cwd").resolve(strict=True).is_relative_to(root):
                continue
            fields = (p / "stat").read_text().rsplit(")", 1)[1].split()
            born = int(fields[19])
            cpu = int(fields[11]) + int(fields[12])
            if kind != "ninja":
                key = "oldest_" + kind
                state[key] = max(state[key], int(uptime - born / ticks))
            key = f"{p.name}-{born}"
            state["tasks"][key] = [cpu, None]
            io = dict(line.split(": ", 1) for line in (p / "io").read_text().splitlines())
            state["tasks"][key][1] = int(io["rchar"]) + int(io["wchar"])
        except (OSError, ValueError, IndexError, KeyError):
            continue  # Short-lived processes can finish during a sample.
    return state


def summarize(prev, cur, ticks):
    outputs = cur["outputs"]
    previous = prev.get("outputs")
    delta = outputs - previous if None not in (outputs, previous) and outputs >= previous else None
    tasks = cur["tasks"]
    before = prev.get("tasks", {})
    shared = tasks.keys() & before.keys()
    cpu = io = None
    if shared:
        cpu = sum(tasks[k][0] - before[k][0] for k in shared)
        if all(None not in (tasks[k][1], before[k][1]) for k in shared):
            io = sum(tasks[k][1] - before[k][1] for k in shared)
    quiet = bool(tasks) and tasks.keys() == before.keys() and delta == cpu == io == 0
    cur["quiet"] = prev.get("quiet", 0) + 1 if quiet else 0
    fields = [f"ninja_outputs={outputs if outputs is not None else 'n/a'}",
              f"delta={delta if delta is not None else 'n/a'}",
              f"oldest_compile_s={cur['oldest_compile']}", f"oldest_link_s={cur['oldest_link']}",
              "active_cpu_delta_s=" + (f"{cpu / ticks:.2f}" if cpu is not None else "n/a"),
              f"active_io_delta_B={io if io is not None else 'n/a'}"]
    if cur["quiet"] >= 3:
        fields.append(f"NOTICE: no output, CPU or I/O progress for {cur['quiet']} intervals (observing only)")
    return " ".join(fields)


if __name__ == "__main__":
    sample = snapshot(Path(sys.argv[1]))
    message = summarize(json.loads(sys.argv[2] or "{}"), sample, os.sysconf("SC_CLK_TCK"))
    print(json.dumps(sample, separators=(",", ":")), message, sep="\t")
