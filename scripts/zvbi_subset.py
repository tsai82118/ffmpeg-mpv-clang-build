"""Build-time edits for the pinned ZVBI archive. Never run on a developer checkout."""
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys

ARCHIVE = "e993da38cd10519e0f04b9b2d7ea39893078cc17459684b4fa01d8d19fff883a"
INPUT = "143a4b10273abd16da0aafc87dcb1faef99cc68514e1702e44c09620600b82d0"
OUTPUT = "200ec456c3d5403f53557b5fc47b06193b14ceb635a7801ede71a257525f673c"
OBJECTS = "f480dc7447dfe914c318334efeb49f4403ea03331ace80a2d7ae57b2089a7cab"
TERMS = "6d679539253897582d38fcd1eabfa670c01c0ece73d8cd3dc97869fcf723f106"
EXCLUDED = ("packet-830.c", "packet-830.h", "pdc.c", "pdc.h")
# Inclusive spans in the exact hashed inputs. Never search/replace a new release.
# Preserve VPS CNI, ordinary page links and broadcast service data parsing.
EDITS = {
    "Makefile.am": [(106, 106), (108, 108), (178, 178), (193, 193, "\tinout.h \\"), (203, 203), (223, 227)],
    "packet.c": [(47, 47), (1186, 1188), (1217, 1243), (2143, 2181, "\tif (vbi->event_mask & (designation < 2 ? VBI_EVENT_LOCAL_TIME : VBI_EVENT_PROG_ID)) return FALSE;")],
    "event.h": [(28, 28, '#include "network.h"'), (661, 664), (756, 756)],
    "vbi.h": [(39, 39), (86, 86)],
    "vbi.c": [(168, 169)],
    "vps.h": [(29, 29), (50, 77)],
    "vps.c": [(82, 178), (210, 305)],
    "io-sim.c": [(2107, 2130)],
    "io-sim.h": [(34, 34), (87, 89)],
    "cache-priv.h": [(98, 99)],
    "cache.c": [(267, 272), (472, 477), (531, 531), (536, 537)],
}
BAD = re.compile(r"packet-830|(?<!\w)pdc\.[ch]\b|vbi_(?:decode_teletext_830|program_id|pil\b|pid_|(?:decode|encode)_(?:vps|dvb)_pdc|pdc_)|VBI_PIL\b", re.I)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return sha256(data).hexdigest()


def hashes(src):
    return {f.name: digest(f.read_bytes()) for f in sorted(src.iterdir())
            if f.suffix in (".c", ".h") or f.name == "Makefile.am"}


def prepare(root, work):
    src = root / "src"
    require(root.resolve() == work.resolve() / "src/zvbi" and not src.is_symlink()
            and not (root / ".git").exists(), "expected extracted work tree")
    require(not any(f.is_symlink() for f in src.iterdir()), "unexpected symlink")
    before = hashes(src)
    require(digest(json.dumps(before, sort_keys=True).encode()) == INPUT, "unreviewed ZVBI input")
    license_data = (root / "COPYING.md").read_bytes()
    require(digest(license_data) == TERMS, "unexpected ZVBI terms")
    require(not (src / "Makefile.in").exists() and not (root / "configure").exists(),
            "unexpected preconfigured sources")
    for name in EXCLUDED:
        require(b"General Public License version 2 as" in (src / name).read_bytes()[:512], name)
    for name in (*EXCLUDED, "libzvbi.h"):
        (src / name).unlink()
        require(not (src / name).exists(), name)
    for name, changes in EDITS.items():
        path = src / name
        lines = path.read_bytes().splitlines(keepends=True)
        for start, end, *replacement in reversed(changes):
            require(len(lines[start-1:end]) == end-start+1, name)
            lines[start-1:end] = [(s + "\n").encode() for s in replacement]
        path.write_bytes(b"".join(lines))
    # Upstream release ships a combined header. Its regeneration is normally
    # hidden under MAINTAINER_MODE alongside unrelated network/table rules.
    make = (src / "Makefile.am").read_text()
    require(make.count("LIBZVBI_HDRS =") == make.count("libzvbi.h: version.h") == 1, "header rule")
    rule = make[make.index("LIBZVBI_HDRS ="):make.index("_videodev.h: Makefile.am")]
    subprocess.run(["make", "-s", "-f", "-", "SHELL=/bin/bash", "srcdir=.", "libzvbi.h"],
                   input=rule, text=True, cwd=src, check=True)
    header = (src / "libzvbi.h").read_text()
    require("vbi_decoder_new" in header and "vbi_fetch_vt_page" in header and not BAD.search(header),
            "invalid public header")
    after = hashes(src)
    require(set(before) - set(after) == set(EXCLUDED), "wrong removed files")
    require({k for k in after if before[k] != after[k]} == {*EDITS, "libzvbi.h"}, "wrong edits")
    require(digest(json.dumps(after, sort_keys=True).encode()) == OUTPUT, "unexpected transformed source")
    proof = dict(change="2027-01-02: remove PDC and packet 8/30 modules and callers, regenerate public header",
                 archive=ARCHIVE, recipe=digest(Path(__file__).read_bytes()), before=before, after=after,
                 license=digest(license_data))
    (root / "NOTICE-teletext.json").write_text(json.dumps(proof, indent=2) + "\n")


def check_objects(members, symbols):
    require(digest(("\n".join(sorted(members)) + "\n").encode()) == OBJECTS, "unexpected archive members")
    require(not BAD.search(symbols) and not re.search(r"(?i)pdc|packet[-_]830", symbols),
            "excluded symbol or object")
    for api in ("vbi_decoder_new", "vbi_fetch_vt_page", "vbi_decode"):
        require(re.search(rf" T {api}$", symbols, re.M), f"missing {api}")


def audit(root):
    src = root / "src"
    receipt = root / "NOTICE-teletext.json"
    proof = json.loads(receipt.read_bytes())
    for name in EXCLUDED:
        require(not (src / name).exists(), name)
    for name, value in proof["after"].items():
        data = (src / name).read_bytes()
        require(digest(data) == value and b"General Public License version 2 as" not in data[:1024], name)
        require(not BAD.search("\n".join(re.findall(r"^\s*#\s*include.*", data.decode(errors="replace"), re.M))), name)
    for name in ("Makefile.am", "Makefile.in", "Makefile", "libzvbi.h"):
        require(not BAD.search((src / name).read_text()), name)
    archive = src / ".libs/libzvbi.a"
    members = subprocess.check_output(["llvm-ar", "t", archive], text=True).splitlines()
    symbols = subprocess.check_output(["llvm-nm", archive], text=True)
    check_objects(members, symbols)
    deps = {}
    for dep in (src / ".deps").iterdir():
        require(not BAD.search(dep.name + "\n" + dep.read_text()), dep.name)
    for obj in members:
        stem = Path(obj).stem
        unit = stem.removeprefix("libzvbiinline_la-") + ".c"
        dep = src / ".deps" / (stem + ".Plo")
        data = dep.read_text()
        require(data.split()[:2] == [f"{stem}.lo:", unit] and unit in proof["after"], dep.name)
        for token in data.split():
            if token.endswith((".h", ".c", ".xbm")) and not token.startswith("/"):
                require(token in proof["after"] or token in (
                    "../site_def.h", "../config.h", "ccfont2.xbm", "wstfont2.xbm",
                    "../../../prefix/include/iconv.h"), token)
        deps[obj] = digest(dep.read_bytes())
    proof.update(dependencies=deps, nm=digest(symbols.encode()), library=digest(archive.read_bytes()))
    receipt.write_text(json.dumps(proof, indent=2) + "\n")
    verify(receipt, root / "COPYING.md", ARCHIVE)
    print(f"ZVBI checked {len(members)} objects and depfiles, symbols and public header")


def verify(receipt, copying, revision):
    proof = json.loads(receipt.read_bytes())
    require(proof["archive"] == revision == ARCHIVE, "wrong ZVBI archive")
    require(proof["license"] == digest(copying.read_bytes()) == TERMS, "wrong ZVBI license")
    require(proof["recipe"] == digest(Path(__file__).read_bytes()), "unreviewed ZVBI transformation")
    for key, expected in (("before", INPUT), ("after", OUTPUT)):
        require(digest(json.dumps(proof[key], sort_keys=True).encode()) == expected, key)
    deps = proof["dependencies"]
    require(digest(("\n".join(sorted(deps)) + "\n").encode()) == OBJECTS, "incomplete ZVBI dependencies")
    for value in (proof["nm"], proof["library"], *deps.values()):
        require(re.fullmatch("[0-9a-f]{64}", value), "invalid ZVBI digest")


if __name__ == "__main__":
    if sys.argv[1] == "audit":
        audit(Path(sys.argv[2]))
    else:
        prepare(Path(sys.argv[1]), Path(sys.argv[2]))
