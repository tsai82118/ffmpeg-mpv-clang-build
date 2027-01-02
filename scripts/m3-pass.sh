#!/usr/bin/env bash
set -Eeuo pipefail
stale() {
    echo "::warning::Incompatible PGO pair, retraining both architectures once"
    mkdir /tmp/out/handoff
    echo "stale=true" >> "$GITHUB_OUTPUT"
    echo "$1" > /tmp/out/handoff/stale
}
# Reject unreadable or wrong-format IR before compilation. Infrastructure
# failures (including Docker startup/OOM) are not profile diagnostics.
if [[ "$PHASE" == reuse ]]; then
    image=$(jq -er '.image_repo + "@" + .image_digest' toolchain.lock.json)
    mkdir -p /tmp/out
    rc=0
    docker run --rm --network none --memory 2g -v /tmp/pins/profiles:/profiles:ro "$image" \
        /opt/toolchain/clang_root/bin/llvm-profdata show "/profiles/pgo-clang-$ARCH.profdata" \
        > /tmp/profile-header 2>/tmp/profile-error || rc=$?
    if (( rc != 0 )); then
        cat /tmp/profile-error >&2
        if (( rc == 1 )) && grep -Eiq 'bad magic|profile|malformed|unsupported version' /tmp/profile-error; then
            stale "invalid profile"
            exit 0
        fi
        exit "$rc"
    fi
    if ! grep -q '^Instrumentation level: IR' /tmp/profile-header; then
        stale "not an IR profile"
        exit 0
    fi
fi
rc=0
bash scripts/ci-full.sh 2>&1 | python3 -u scripts/pgo_diagnostics.py collect "$ARCH" || rc=$?
decision=$(python3 scripts/pgo_diagnostics.py decide "$rc" "$PHASE")
case "$decision" in
    failure) (( rc != 0 )) || rc=1; exit "$rc" ;;
    retrain) stale "LLVM diagnostic"; exit 0 ;;
    accept) ;;
    *) exit 1 ;;
esac
cd /tmp/out
if [[ "$TRAIN" == true ]]; then
    mkdir handoff
    cp "pgo-clang-$ARCH.profdata" "pgo-arch-$ARCH.json" revisions.json handoff/
else
    python3 "$GITHUB_WORKSPACE/scripts/full_build.py" --root /tmp/out --arch "$ARCH" --stamp "$STAMP" --stage-native
    if [[ "$PGO_MODE" == off ]]; then expected=default; else expected=pgo; fi
    if [[ "$expected" == pgo ]]; then
        (cd /tmp/pins/profiles && sha256sum pgo-metadata.json "pgo-clang-$ARCH.profdata") > handoff/profile-use.txt
    fi
    jq -e --arg opt "$expected" '.optimization == $opt' handoff/summary.json
fi
