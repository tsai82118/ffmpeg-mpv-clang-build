#!/usr/bin/env bash
set -euo pipefail
[[ "$LICENSE" == nonfree && "$PROFILE" == full && -n "$LOCAL_PRODUCT" ]] || exit 2
source "$SCRIPT_DIR/cross-build.sh"

case "$PKG_NAME" in
    fdk-aac)
        cross_cmake -DBUILD_PROGRAMS=OFF -DFDK_AAC_INSTALL_PKGCONFIG_MODULE=ON
        "$TARGET_ARCH-pkg-config" --exists fdk-aac fdk-xhe-aac
        ;;
    mpeghdec)
        # Keep the upstream collision-prefix header when statically linking FDK AAC.
        cross_cmake -Dmpeghdec_BUILD_BINARIES=OFF -Dmpeghdec_BUILD_DOC=OFF \
            -Dmpeghdec_SYMBOL_PREFIX=ON
        # Upstream's .pc omits the switch disabling dllimport for static MinGW consumers.
        sed -i '/^Cflags:/ s/$/ -DMPEGHDEC_STATIC/' "$PREFIX/share/pkgconfig/mpeghdec.pc"
        "$TARGET_ARCH-pkg-config" --cflags mpeghdec | grep -qw -- -DMPEGHDEC_STATIC
        ;;
    *) exit 2 ;;
esac
