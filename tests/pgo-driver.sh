#!/usr/bin/env bash
# Run in the pinned Linux image. Compile the exact generated product driver.
set -euo pipefail
repo=$(pwd)
CLANG_ROOT=/opt/toolchain/clang_root
export PATH="$CLANG_ROOT/bin:$PATH" WINEDEBUG=-all PYTHONPATH="$repo/scripts"
TARGET_ARCH=x86_64-w64-mingw32
RUST_TARGET_TRIPLE=x86_64-pc-windows-gnu
CCACHE_BIN=""
for GCC_ARCH in x86-64-v3 x86-64; do
    WORK_DIR=$(mktemp -d)
    cd "$WORK_DIR"
    BIN_DIR=$WORK_DIR
    PREFIX=$WORK_DIR
    SYSROOT_DIR="/opt/toolchain/sysroot-$GCC_ARCH"
    ln -s "$CLANG_ROOT/bin/ld.lld" "$BIN_DIR/$TARGET_ARCH-ld"
    awk '/^AUTO_INIT_FLAGS=/{emit=1} emit {print} /^CC_EOF$/{end=1} end && /^done$/{exit}' "$repo/scripts/build-engine.sh" > generate.sh
    source ./generate.sh
    cc="$BIN_DIR/$TARGET_ARCH-clang"
    unset CI_PGO_CLANG_FLAGS CI_PGO_STAGE
    export CI_PGO_TRAIN=1
    echo 'int lib(int x) {return x+1;}' > lib.c
    echo 'int lib(int); int main(void){return lib(1)!=2;}' > consumer.c
    CI_PGO_CLANG_FLAGS=-fprofile-generate "$cc" -c lib.c
    llvm-ar rcs libtest.a lib.o
    "$cc" -c consumer.c
    llvm-nm consumer.o > consumer.nm
    ! grep -q __llvm_profile consumer.nm || exit 1
    for flags in '-c' '-E' '-S' '-fsyntax-only' '--version' '-nodefaultlibs' '-nostdlib'; do
        bash -x "$cc" "$flags" consumer.c -o tmpfile > /dev/null 2> trace || :
        if grep -F 'TARGET_OPTS+=(-lclang_rt.profile)' trace; then exit 1; fi
    done
    CONF=1 CI_PGO_CLANG_FLAGS=-fprofile-generate "$cc" consumer.c libtest.a -o probe.exe
    "$cc" consumer.o libtest.a -o consumer.exe
    LLVM_PROFILE_FILE=consumer.profraw wine consumer.exe
    llvm-profdata show --all-functions --counts consumer.profraw > counts
    grep -F '  lib:' counts
    grep -F 'Block counts: [1]' counts
    if grep -F '  main:' counts; then exit 1; fi
    CI_PGO_TRAIN=0 "$cc" -### consumer.o 2> link
    if grep -q 'clang_rt.profile' link; then exit 1; fi
    python3 -B - <<'PY'
from pathlib import Path
import pgo_coverage as cov
symbols = cov.definitions("llvm-nm", Path("libtest.a"), "lib")
assert symbols["lib"] == "lib.o", symbols
assert cov.active("llvm-profdata", Path("consumer.profraw"), symbols) == {"lib": 1}
PY
    echo "runtime-only link passed $GCC_ARCH"
    export CI_PGO_TRAIN=0
    cat > p.c <<'EOF'
volatile unsigned z;
__attribute__((noinline)) unsigned cold(unsigned x) {
#ifdef COLD
 if (x==10) z++;
#endif
 return x+z;}
__attribute__((noinline)) unsigned hot(unsigned x) {
#ifdef HOT
 if (x==10) z++;
#endif
 return x+z;}
int main(void){for(unsigned i=0;i<100000;i++) z=hot(i); z=cold(z);return 0;}
EOF
    "$cc" -fprofile-generate p.c -o p.exe
    LLVM_PROFILE_FILE=p.profraw wine p.exe
    llvm-profdata merge -sparse p.profraw -o p.profdata
    export CI_PGO_CLANG_FLAGS="-fprofile-use=$WORK_DIR/p.profdata" CI_PGO_STAGE=fixture
    for variant in SAME COLD HOT; do
        "$cc" "-D$variant" -c p.c -o use.o 2> "$variant"
    done
    "$cc" use.o -o use.exe
    llvm-nm use.o > use.nm
    if grep -q __llvm_profile use.nm; then exit 1; fi
    echo broken > bad
    if CI_PGO_CLANG_FLAGS=-fprofile-use=bad "$cc" -c p.c 2> BAD; then exit 1; fi
    echo '#error genuine compile failure' > error.c
    if "$cc" -c error.c 2> ERROR; then exit 1; fi
    python3 -B - "$GCC_ARCH" <<'PY'
from pathlib import Path
import pgo_diagnostics as diag
import sys
for name, decision in (("SAME","accept"),("COLD","accept"),("HOT","retrain"),("BAD","failure"),("HOT ERROR","failure")):
    lines = "".join(Path(x).read_text() for x in name.split()).splitlines()
    info = diag.inspect(lines, sys.argv[1])
    print(name, info)
    assert diag.decide(int(name in ("BAD", "HOT ERROR")), "reuse", info) == decision
    if name == "COLD": assert info["stages"]["unknown"]["max_discard_bound"] == 1
    if name == "BAD": assert info["invalid"]
PY
done
