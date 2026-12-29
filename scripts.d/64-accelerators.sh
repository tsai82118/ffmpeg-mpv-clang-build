#!/usr/bin/env bash
set -euo pipefail
source "$SCRIPT_DIR/cross-build.sh"

case "$PKG_NAME" in
    avisynth)
        # VersionGen calls git describe even for HEADERS_ONLY. The pinned
        # shallow checkout has no names. Fetch just its tag, never a new HEAD.
        tag="refs/tags/$PKG_REF"
        git -C "$SRC_DIR" check-ref-format "$tag"
        git -C "$SRC_DIR" fetch --no-tags --depth=1 origin "$tag:$tag"
        if [[ "$(git -C "$SRC_DIR" rev-parse "$tag^{commit}")" != "$(git -C "$SRC_DIR" rev-parse HEAD)" ]]; then
            echo "AviSynth tag differs from pinned commit" >&2
            exit 1
        fi
        cross_cmake -DHEADERS_ONLY=ON
        ;;
    vapoursynth)
        # Both consumers load the runtime on demand. Never supply an import library.
        install -D -t "$PREFIX/include/vapoursynth" -m 644 "$SRC_DIR"/include/*.h
        static_pc vapoursynth "${PKG_REF#R}" \
            "" "-I$PREFIX/include/vapoursynth"
        ;;
    amf)
        mkdir -p "$PREFIX/include/AMF"
        cp -R "$SRC_DIR/amf/public/include/." "$PREFIX/include/AMF/"
        ;;
    libvpl) cross_cmake -DBUILD_EXAMPLES=OFF -DBUILD_TESTS=OFF -DBUILD_TOOLS=OFF ;;
    vmaf)
        SRC_DIR="$SRC_DIR/libvmaf"
        # A global libsvm swap overload collides with libc++ via argument-dependent lookup.
        sed -i 's/^template <class T> static inline void swap(T\& x, T\& y) { T t=x; x=y; y=t; }$/using std::swap;/' "$SRC_DIR/src/svm.cpp"
        cross_meson -Denable_tests=false -Denable_docs=false -Denable_tools=false \
            -Dbuilt_in_models=true -Denable_float=true
        ;;
    *) echo "Unexpected package: $PKG_NAME" >&2; exit 2 ;;
esac
