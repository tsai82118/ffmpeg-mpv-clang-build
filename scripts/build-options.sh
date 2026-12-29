#!/usr/bin/env bash
# Sourced by the engine. Resolve the planner's vocabulary against the selected DAG.
stage_names() {
    local package result="" input
    local -a candidates
    IFS=, read -ra candidates <<< "$1"
    for input in "${candidates[@]}"; do
        case "$input" in
            soxr|zimg|openjpeg) package="lib$input" ;;
            freetype2) package=freetype ;;
            openapv) package=oapv ;;
            svtav1) package=svt-av1 ;;
            svtjpegxs) package=svt-jpeg-xs ;;
            *) package="$input" ;;
        esac
        if awk -F '\t' -v n="$package" '$1 == n { found=1 } END { exit !found }' "$WORK_DIR/stages.tsv"; then
            result="${result:+$result,}$package"
        fi
    done
    printf '%s' "$result"
}

# Copy only regular upstream files, including notices in source subdirectories.
collect_notices() (
    local pkg="$1" src="$2" dest="$3" notice nested="" name=""
    mkdir -p "$dest"
    shopt -s nocaseglob
    for notice in "$src"/{LICENSE*,LICENCE*,COPYING*,COPYRIGHT*,NOTICE*,PATENTS*}; do
        if [[ -s "$notice" && -f "$notice" && ! -L "$notice" ]]; then
            cp "$notice" "$dest/"
        fi
    done
    case "$pkg" in
        avisynth) nested=distrib/docs/english/source/avisynthdoc/license.rst; name=LICENSE.rst ;;
        glib) nested=LICENSES/LGPL-2.1-or-later.txt; name=LICENSE-LGPL-2.1-or-later.txt ;;
        liblensfun) nested=docs/lgpl-3.0.txt; name=LICENSE-lgpl-3.0.txt ;;
        ladspa) nested=doc/COPYING; name=COPYING ;;
    esac
    if [[ -n "$nested" ]]; then
        [[ -s "$src/$nested" && -f "$src/$nested" && ! -L "$src/$nested" ]] || {
            echo "Missing upstream notice for $pkg: $nested" >&2
            exit 1
        }
        cp "$src/$nested" "$dest/$name"
    fi
)

stage_options() {
    local name="$1"
    export FULL_LTO_PROMOTE=0 FULL_LTO_RUST=0 CI_PGO_CLANG_FLAGS=""
    if [[ ",$FULL_C," == *",$name,"* ]]; then export FULL_LTO_PROMOTE=1; fi
    if [[ ",$FULL_RUST," == *",$name,"* ]]; then export FULL_LTO_RUST=1; fi
    case "$name" in
        x265|vmaf|libplacebo|ffmpeg|mpv) export CI_PGO_CLANG_FLAGS="$PGO_FLAG" ;;
    esac
    case "$name" in
        ffmpeg|mpv)
            export CI_THINLTO_TARGET="$name" CI_THINLTO_TRACE="$ENGINE_ACTIVE_LINK_TRACE"
            export CI_BUILD_BUDGET_LOCK="$WORK_DIR/build.lock" CI_LLD_LOCK_FILE="$WORK_DIR/lld.lock"
            export CI_BUILD_PHASE=main
            if [[ "$DYNAMIC_LINK" == 1 ]]; then export CI_THINLTO_HELPER=1; else unset CI_THINLTO_HELPER; fi
            ;;
    esac
}
