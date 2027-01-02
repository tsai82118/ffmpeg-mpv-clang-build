#!/usr/bin/env bash
# Run only the pinned image and mount only the source and build directories.
set -Eeuo pipefail
image="$(jq -er .image_repo toolchain.lock.json)"
digest="$(jq -er .image_digest toolchain.lock.json)"
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
mkdir -p /tmp/{work,out,full-cache/{ccache,sccache,cargo}}
args=()
limits=()
if [[ "${M3_MEASURE:-false}" == true || "${M3_FULL:-false}" == true ]]; then
    # Leave 2 GiB for the host. Limit the container to 6 GiB additional swap.
    ram_mib=$(awk '/^MemTotal:/ {print int($2/1024)-2048}' /proc/meminfo)
    (( ram_mib >= 8192 )) || { echo "Insufficient RAM for full PGO measurement" >&2; exit 1; }
    limits+=(--memory "${ram_mib}m" --memory-swap "$((ram_mib + 6144))m")
    echo "[m3] memory limit ${ram_mib} MiB + 6144 MiB swap"
fi
if [[ "${TRAIN:-false}" == true ]]; then
    args+=(--pgo-train)
elif [[ "${M3_FULL:-false}" == true && "${PGO_MODE:-}" == off ]]; then
    echo "[M3] manual ThinLTO only"
elif [[ -f /tmp/pins/profiles/pgo-metadata.json ]]; then
    args+=(--pgo-dir /pins/profiles)
elif [[ "${M3_FULL:-false}" == true ]]; then
    echo "Missing required PGO pair" >&2
    exit 1
fi
python3 -u scripts/build_diagnostics.py run "full-$ARCH" \
    docker run --rm "${limits[@]}" \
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
