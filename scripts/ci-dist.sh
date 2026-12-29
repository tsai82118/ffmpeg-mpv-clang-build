#!/usr/bin/env bash
# The publish job downloads its own copy and repeats all cross-architecture checks.
set -euo pipefail
case "$1" in
    verify|publish) ;;
    *) exit 2 ;;
esac
if [[ "$TRAIN" == true ]]; then
    exec python3 scripts/ci_pgo.py "$1"
fi
args=()
if [[ "$PUBLISH" == true ]]; then args+=(--publish); fi
channels=$(jq -er '.[]' <<< "$CHANNELS")
for channel in $channels; do
    case "$channel" in nightly|stable) ;; *) exit 2 ;; esac
    root="/tmp/dist/$channel"
    pin="/tmp/dist/pinned-manifest/$channel.json"
    mkdir "$root"
    for arch in x86-64-v3 x86-64; do
        mv "/tmp/dist/build-$channel-$arch" "$root/$arch"
    done
    if [[ "$1" == publish ]]; then
        python3 scripts/publish_release.py --root "$root" --pin "$pin" --stamp "$STAMP"
    else
        python3 scripts/full_build.py --root "$root" --stamp "$STAMP" \
            --pin "$pin" --builder "$GITHUB_SHA" "${args[@]}"
    fi
done
