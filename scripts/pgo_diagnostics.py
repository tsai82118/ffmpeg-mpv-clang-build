"""Classify actual LLVM IR diagnostics, without inferring an overlap percentage."""
import json
from pathlib import Path
import re
import sys

# A per-function upper bound, not a sum, execution count or coverage percentage.
HIGH_DISCARD = 100_000
DISCARD = re.compile(r"function control flow change detected \(hash mismatch\) (.*?) Hash = \d+ up to (\d+) counts? discarded")
BAD_PROFILE = re.compile(r"error in reading profile|invalid instrumentation profile|unsupported instrumentation profile|"
                         r"malformed instrumentation profile|profile data file.*(?:corrupt|invalid|incompatible)", re.I)


def inspect(lines, arch, echo=False):
    stage = "unknown"
    result = {"arch": arch, "stages": {}, "invalid": False, "high": False}
    for line in lines:
        if echo:
            print(line, end="", flush=True)
        if match := re.search(r"==> \[engine:[^]]+\] Stage: ([\w-]+)", line):
            stage = match[1]
        if not re.search(r"(?:error|warning):", line, re.I):
            continue
        if BAD_PROFILE.search(line):
            result["invalid"] = True
        match = DISCARD.search(line)
        if not match and not re.search(r"profile data (?:may be |is )?out of date|\[-Wprofile-instr-out-of-date\]", line):
            continue
        row = result["stages"].setdefault(stage, {"messages": 0, "unknown": 0, "max_discard_bound": 0})
        row["messages"] += 1
        if not match:
            row["unknown"] += 1
            continue
        count = int(match[2])
        if count > row["max_discard_bound"]:
            row.update(max_discard_bound=count, example=match[1][:120])
        if count >= HIGH_DISCARD:
            result["high"] = True
    return result


def decide(rc, phase, info):
    if rc:
        return "failure"
    if phase == "reuse" and (info["invalid"] or info["high"]):
        return "retrain"
    return "failure" if info["invalid"] else "accept"


if __name__ == "__main__":
    path = Path("/tmp/llvm-profile.json")
    if sys.argv[1] == "collect":
        info = inspect(sys.stdin, sys.argv[2], echo=True)
        path.write_text(json.dumps(info))
        print("[PGO diagnostics]", json.dumps(info))
    else:
        print(decide(int(sys.argv[2]), sys.argv[3], json.loads(path.read_bytes())))
