#!/usr/bin/env bash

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
        fdk-aac) nested=xhe-aac/NOTICE; name=NOTICE-xhe-aac ;;
        shaderc)
            for notice in glslang/LICENSE.txt spirv-headers/LICENSE spirv-tools/LICENSE; do
                nested="third_party/$notice"
                [[ -s "$src/$nested" && -f "$src/$nested" && ! -L "$src/$nested" ]] || exit 1
                cp "$src/$nested" "$dest/LICENSE-${notice%%/*}.txt"
            done
            nested=""
            ;;
        libpsl) nested=src/LICENSE.chromium; name=LICENSE.chromium ;;
        libopenmpt)
            for notice in "$src"/src/mpt/LICENSE.{BSD-3-Clause,BSL-1.0}.txt; do
                [[ -s "$notice" && -f "$notice" && ! -L "$notice" ]] || exit 1
                cp "$notice" "$dest/"
            done
            ;;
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
    export CI_PGO_CLANG_FLAGS=""
    if [[ -n "$PGO_FLAG" && ",$PGO_PACKAGES," == *",$name,"* ]]; then
        export CI_PGO_CLANG_FLAGS="$PGO_FLAG" CI_PGO_STAGE="$name"
    fi
    case "$name" in
        ffmpeg|mpv)
            export CI_THINLTO_TARGET="$name" CI_THINLTO_TRACE="$ENGINE_ACTIVE_LINK_TRACE"
            export CI_BUILD_BUDGET_LOCK="$WORK_DIR/build.lock" CI_LLD_LOCK_FILE="$WORK_DIR/lld.lock"
            export CI_BUILD_PHASE=main
            if [[ "$DYNAMIC_LINK" == 1 ]]; then export CI_THINLTO_HELPER=1; else unset CI_THINLTO_HELPER; fi
            ;;
    esac
}
