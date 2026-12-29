#!/usr/bin/env bash
# Run only the pinned image and mount only the source and build directories.
set -Eeuo pipefail
image="$(jq -er .image_repo toolchain.lock.json)"
digest="$(jq -er .image_digest toolchain.lock.json)"
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
mkdir -p /tmp/{work,out,full-cache/{ccache,sccache,cargo}}
args=(--full-lto-tier "${FULL_LTO_TIER:-off}")
if [[ "${TRAIN:-false}" == true ]]; then
    args+=(--pgo-train)
elif [[ -f /tmp/pins/profiles/pgo-metadata.json ]]; then
    args+=(--pgo-dir /pins/profiles)
fi
python3 -u scripts/build_diagnostics.py run "full-$ARCH" \
    docker run --rm \
        -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
        -e CCACHE_DIR=/cache/ccache -e CCACHE_MAXSIZE=600M \
        -e SCCACHE_DIR=/cache/sccache -e SCCACHE_CACHE_SIZE=160M -e CARGO_HOME=/cache/cargo \
        -v "$GITHUB_WORKSPACE:/src:ro" -v /tmp/pins:/pins:ro \
        -v /tmp/work:/work -v /tmp/full-cache:/cache -v /tmp/out:/out \
        "$image@$digest" bash /src/scripts/build-engine.sh \
        --channel "$CHANNEL" --profile full --license gpl --arch "$ARCH" \
        --pinned-manifest "/pins/$CHANNEL.json" --stamp "$STAMP" \
        --repo-url "$GITHUB_SERVER_URL/$GITHUB_REPOSITORY" --repo-sha "$GITHUB_SHA" \
        --toolchain-digest "$digest" --require-smoke "${args[@]}"
