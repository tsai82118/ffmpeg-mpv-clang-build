#!/usr/bin/env bash
set -Eeuo pipefail
rc=0
# Match real LLVM diagnostics, not flag probes or a shell command echo.
bash scripts/ci-full.sh 2>&1 | awk '
    { print; fflush() }
    /(warning|error):/ && /profile data (may be |is )?out of date|\[-Wprofile-instr-out-of-date\]|profile data.*(hash mismatch|mismatched)/ {
        if (++n <= 8) print substr($0,1,256) > "/tmp/diagnostics"
    }
' || rc=$?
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
    if [[ "$expected" == pgo ]]; then
        (cd /tmp/pins/profiles && sha256sum pgo-metadata.json "pgo-clang-$ARCH.profdata") > handoff/profile-use.txt
    fi
    jq -e --arg opt "$expected" '.optimization == $opt' handoff/summary.json
fi
