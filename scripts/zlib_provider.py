"""Validate the single static zlib-compatible provider before downstream builds."""
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys


def require(ok, message):
    if not ok:
        raise ValueError(f"zlib-ng: {message}")


def artifacts(prefix, clean=False):
    for directory in ("lib", "lib/pkgconfig", "bin", "include", "lib/cmake"):
        for path in (prefix / directory).glob("*"):
            name = path.name.lower()
            if re.fullmatch(r"(?:lib)?(?:z|zs|zlib|zconf|zlib_name_mangling)(?:[-_]?ng(?:_name_mangling)?|static|[0-9]+)?"
                            r"(?:\.dll\.a|\.a|\.lib|\.dll|\.h|\.pc)?", name):
                allowed = {"lib/libz.a", "include/zlib.h", "include/zconf.h", "include/zlib_name_mangling.h",
                           "lib/pkgconfig/zlib.pc", "lib/cmake/ZLIB"}
                require(not clean and path.relative_to(prefix).as_posix() in allowed and not path.is_symlink(),
                        f"unexpected provider artifact {path}")


def run(*cmd):
    return subprocess.check_output(cmd, text=True).strip()


def installed(prefix, build, pkg, src, receipt):
    artifacts(prefix)
    base = json.loads(receipt.read_bytes())
    spec = base["package"]
    pin = spec["sha256"]
    require(pin == base["receipts"]["zlib"]["head"], "archive differs from verified input")
    header = (prefix / "include/zlib.h").read_text()
    versions = dict(re.findall(r'^#define (ZLIB(?:NG)?_VERSION) "([^"]+)"', header, re.M))
    upstream = versions["ZLIBNG_VERSION"]
    compat = versions["ZLIB_VERSION"]
    require(spec["url"].endswith("/refs/tags/" + upstream), "unexpected upstream version")
    require(run(pkg, "--static", "--modversion", "zlib") == compat, "compatibility version mismatch")
    require(Path(run(pkg, "--variable=pcfiledir", "zlib")) == prefix / "lib/pkgconfig", "foreign zlib.pc")
    require("-lz" in run(pkg, "--static", "--libs", "zlib").split(), "missing -lz")
    cache = (build / "CMakeCache.txt").read_text()
    for key, value in (("BUILD_TESTING", "OFF"), ("WITH_GTEST", "OFF"), ("BUILD_SHARED_LIBS", "OFF"),
                       ("ZLIB_COMPAT", "ON"), ("WITH_NATIVE_INSTRUCTIONS", "OFF"),
                       ("WITH_RUNTIME_CPU_DETECTION", "ON"), ("WITH_CRC32_CHORBA", "ON")):
        require(re.search(rf"^{key}:(BOOL|INTERNAL)={value}$", cache, re.M), key)
    rows = json.loads((build / "compile_commands.json").read_bytes())
    for row in rows:
        flags = shlex.split(row["command"])
        require(not any(f.startswith(("-march=native", "-flto", "-DDISABLE_RUNTIME_CPU_DETECTION"))
                        for f in flags), row["file"])
        if "/arch/x86/" not in row["file"]:
            require(not any(f.startswith(("-mavx", "-mpclmul", "-mvpclmul")) for f in flags), row["file"])
    lib = prefix / "lib/libz.a"
    count = len(run("llvm-ar", "t", lib).splitlines())
    formats = re.findall(r"^Format: (.+)$", run("llvm-readobj", "--file-headers", lib), re.M)
    require(count == len(rows) and count > 0 and formats == ["COFF-x86-64"] * count, "non-native objects")
    symbols = run("llvm-nm", "--defined-only", lib)
    for symbol in ("cpu_check_features", "crc32_chorba", "crc32_pclmulqdq", "zlibVersion", "gzopen"):
        require(re.search(rf" T {symbol}$", symbols, re.M), symbol)
    proof = dict(provider="zlib-ng", upstream=upstream, compat=compat, archive=pin,
                 native_objects=count, library_sha256=hashlib.sha256(lib.read_bytes()).hexdigest())
    (src / "NOTICE-zlib-ng.json").write_text(json.dumps(proof, indent=2) + "\n")
    print(json.dumps(proof))


if __name__ == "__main__":
    prefix, build = map(Path, sys.argv[2:4])
    if sys.argv[1] == "clean":
        artifacts(prefix, clean=True)
        require(not any(build.iterdir()), "build directory must be empty")
    elif sys.argv[1] == "installed":
        installed(prefix, build, sys.argv[4], Path(sys.argv[5]), Path(sys.argv[6]))
    else:
        raise SystemExit("unknown provider check")
