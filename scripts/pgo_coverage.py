"""Join positive IR counters to symbols defined by the target static libraries."""
from pathlib import Path
import re
import subprocess

LIBRARIES = {
    "dav1d": ("libdav1d.a", "dav1d_"),
    "freetype": ("libfreetype.a", "FT_"),
    "harfbuzz": ("libharfbuzz.a", "hb_"),
    "lame": ("libmp3lame.a", "lame_"),
    "libwebp": ("libwebp.a", "WebP"),
    "libplacebo": ("libplacebo.a", "pl_"),
    "x265": ("libx265.a", "x265_"),
    "vpx": ("libvpx.a", "vpx_"),
}
STEPS = {9: ("harfbuzz", "freetype"), 11: ("dav1d",), 18: ("dav1d",),
         19: ("x265",), 20: ("vpx",), 21: ("lame",), 22: ("libwebp",)}


def definitions(nm, archive, prefix):
    lines = subprocess.check_output([nm, "-A", "--defined-only", "--extern-only", archive],
                                    text=True, errors="replace")
    found = {}
    for line in lines.splitlines():
        # LLVM COFF and ThinLTO members: archive:member: address T symbol
        match = re.match(r"^(.+):\s+[-a-fA-F0-9]+\s+[TW]\s+(\S+)$", line)
        if match and match[2].startswith(prefix):
            found[match[2]] = match[1].removeprefix(str(archive) + ":")
    if not found:
        raise ValueError(f"No {prefix} definitions in {archive.name}")
    return found


def active(tool, profile, names):
    result = {}
    with subprocess.Popen([tool, "show", "--all-functions", "--counts", profile],
                          stdout=subprocess.PIPE, text=True, errors="replace") as proc:
        name = None
        for line in proc.stdout:
            if line.endswith(":\n") and line.startswith("  "):
                name = line.strip()[:-1]
            elif name in names and line.startswith("    Block counts: ["):
                maximum = max(map(int, re.findall(r"\d+", line)), default=0)
                if maximum:
                    result[name] = maximum
                name = None
        if proc.wait():
            raise ValueError("unreadable counters")
    return result


def audit(tool, libdir, merged, raw, has_vmaf):
    owners = {key: definitions(tool.with_name("llvm-nm"), libdir / lib, prefix)
              for key, (lib, prefix) in LIBRARIES.items()}
    evidence = {}
    for step, targets in [(0, tuple(owners)), *STEPS.items()]:
        index = step - int(not has_vmaf and step >= 18)
        files = [merged] if not step else sorted(raw.glob(f"step-{index:02d}-*.profraw"))
        counters = {}
        wanted = {name for key in targets for name in owners[key]}
        for path in files:
            counters.update(active(tool, path, wanted))
        for key in targets:
            matches = counters.keys() & owners[key].keys()
            if not matches:
                raise ValueError(f"No nonzero IR counters attributable to {key}, step {index}")
            sample = max(sorted(matches), key=counters.get)
            row = dict(functions=len(matches), example=sample, max_block=counters[sample],
                       archive=LIBRARIES[key][0], member=owners[key][sample])
            evidence[f"{step}:{key}"] = row
            print("[PGO coverage]", step or "merged", key, row)
    return evidence


def verify(rows):
    expected = {f"{i}:{key}" for i, keys in [(0, LIBRARIES), *STEPS.items()] for key in keys}
    if not isinstance(rows, dict) or set(rows) != expected:
        raise ValueError("incomplete PGO coverage")
    for label, item in rows.items():
        library, prefix = LIBRARIES[label.split(":")[1]]
        if (item["archive"] != library or not item["example"].startswith(prefix)
                or not item["member"] or not all(type(item[k]) is int and item[k] > 0
                                                  for k in ("functions", "max_block"))):
            raise ValueError(f"unverified PGO counters {label}")
