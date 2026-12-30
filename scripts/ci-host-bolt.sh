#!/usr/bin/env bash
# CI-only bootstrap and end-to-end ELF probe, before starting either LLVM build.
set -euo pipefail

major="$(clang -dumpversion | cut -d. -f1)"
bolt="$(apt-cache pkgnames | grep -E '^bolt-[0-9]+$' | sort -V | tail -n1)"
[[ "$major" =~ ^[0-9]+$ && "$bolt" =~ ^bolt-[0-9]+$ ]]
sudo apt-get install -y --no-install-recommends \
    "libclang-rt-${major}-dev" "llvm-${major}" "$bolt" "libbolt-${bolt#bolt-}-dev"
bolt_bin="/usr/lib/llvm-${bolt#bolt-}/bin"
for tool in llvm-bolt merge-fdata; do
    sudo ln -sf "$bolt_bin/$tool" "/usr/local/bin/$tool"
done
profdata="$(command -v "llvm-profdata-$major")"
sudo ln -sf "$(realpath "$profdata")" /usr/local/bin/llvm-profdata
llvm-bolt --version
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
mkdir "$scratch/bin"
cat > "$scratch/driver.c" <<'PROBE'
#include <stdlib.h>
__attribute__((noinline)) int check(int x) { return x < 1 ? 1 : 0; }
int main(int argc, char **argv) { return check(argc); }
PROBE
flags=(-O2 -fuse-ld=lld -Wl,--emit-relocs,--push-state,--no-as-needed -lmimalloc -Wl,--pop-state)
clang "${flags[@]}" -fprofile-generate "$scratch/driver.c" -o "$scratch/train"
LLVM_PROFILE_FILE="$scratch/train.profraw" "$scratch/train"
"$profdata" merge -sparse "$scratch/train.profraw" -o "$scratch/ir.profdata"
clang "${flags[@]}" -flto=thin -fprofile-use="$scratch/ir.profdata" "$scratch/driver.c" -o "$scratch/bin/driver"
args=(--tools driver --bin-dir "$scratch/bin" --work "$scratch/bolt" --profile "$scratch/ir.profdata"
    --profdata-tool "$profdata" --bolt "$bolt_bin/llvm-bolt" --merge "$bolt_bin/merge-fdata")
python3 -B scripts/host_bolt.py instrument "${args[@]}"
"$scratch/bin/driver"
python3 -B scripts/host_bolt.py optimize "${args[@]}"
"$scratch/bin/driver"
