#!/usr/bin/env bash
set -Eeuo pipefail
rc=0
bash scripts/ci-full.sh 2>&1 | tee >(grep -Ei 'profile data (may be |is )?out of date|profile-instr-out-of-date|profile data.*(hash mismatch|mismatched)' > /tmp/diagnostics || :) || rc=$?
wait
if [[ "$PHASE" == reuse && -s /tmp/diagnostics ]]; then
    echo "::warning::LLVM rejected previously trained data. Retrain both architectures once."
    mkdir /tmp/out/handoff
    echo "stale=true" >> "$GITHUB_OUTPUT"
    head -c 2048 /tmp/diagnostics > /tmp/out/handoff/stale
    exit 0
fi
(( rc == 0 )) || exit "$rc"
cd /tmp/out
if [[ "$TRAIN" == true ]]; then
    mkdir handoff
    cp "pgo-clang-$ARCH.profdata" "pgo-arch-$ARCH.json" revisions.json handoff/
else
    python3 "$GITHUB_WORKSPACE/scripts/full_build.py" --root /tmp/out --arch "$ARCH" --stamp "$STAMP" --stage-native
    if [[ "$PGO_MODE" == off ]]; then expected=default; else expected=pgo; fi
    jq -e --arg opt "$expected" '.optimization == $opt' handoff/summary.json
fi
