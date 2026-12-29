#!/usr/bin/env bash
set -euo pipefail
source "$SCRIPT_DIR/cross-build.sh"

case "$PKG_NAME" in
    libxml2)
        cross_cmake -DLIBXML2_WITH_PYTHON=OFF -DLIBXML2_WITH_TESTS=OFF \
            -DLIBXML2_WITH_PROGRAMS=OFF -DLIBXML2_WITH_LZMA=OFF -DLIBXML2_WITH_ICONV=ON
        ;;
    expat)
        SRC_DIR="$SRC_DIR/expat"
        cross_cmake -DEXPAT_SHARED_LIBS=OFF -DEXPAT_BUILD_TOOLS=OFF \
            -DEXPAT_BUILD_TESTS=OFF -DEXPAT_BUILD_EXAMPLES=OFF -DEXPAT_BUILD_DOCS=OFF
        ;;
    libffi) cross_autotools --disable-docs ;;
    libpcre2)
        cross_cmake -DPCRE2_BUILD_TESTS=OFF -DPCRE2_BUILD_PCRE2GREP=OFF -DPCRE2_SUPPORT_UNICODE=ON
        ;;
    glib)
        WRAP_MODE=nodownload cross_meson -Dtests=false -Dinstalled_tests=false -Dnls=disabled -Dintrospection=disabled \
            -Dlibmount=disabled -Dselinux=disabled -Ddocumentation=false -Dman-pages=disabled
        ;;
    pixman) cross_meson -Dtests=disabled -Ddemos=disabled -Dgtk=disabled ;;
    fontconfig)
        cross_meson -Ddoc=disabled -Dtests=disabled -Dnls=disabled -Dtools=disabled -Dcache-build=disabled
        ;;
    cairo)
        cross_meson -Dtests=disabled -Dgtk_doc=false -Dglib=enabled -Dfontconfig=enabled \
            -Dfreetype=enabled -Dpng=enabled -Dxlib=disabled -Dxcb=disabled
        sed -i '/^Libs:/s/$/ -lole32 -lc++ -lc++abi/; /^Cflags:/s/$/ -DCAIRO_WIN32_STATIC_BUILD/' "$PREFIX/lib/pkgconfig/cairo.pc"
        ;;
    liblensfun)
        cross_cmake -DBUILD_STATIC=ON -DBUILD_TESTS=OFF -DBUILD_LENSTOOL=OFF -DINSTALL_HELPER_SCRIPTS=OFF
        sed -i '/^Cflags:/s/$/ -DCONF_LENSFUN_STATIC/' "$PREFIX/lib/pkgconfig/lensfun.pc"
        ;;
    pango)
        cross_meson -Dintrospection=disabled -Dbuild-testsuite=false -Dbuild-examples=false \
            -Dcairo=enabled -Dfontconfig=enabled -Dfreetype=enabled -Dlibthai=disabled
        ;;
    libjpeg-turbo)
        cross_cmake -DENABLE_SHARED=OFF -DENABLE_STATIC=ON -DWITH_TOOLS=OFF -DWITH_TESTS=OFF
        ;;
    gdk-pixbuf)
        cross_meson -Dintrospection=disabled -Dtests=false -Dinstalled_tests=false \
            -Dglycin=disabled -Dtiff=disabled -Dpng=enabled -Djpeg=enabled -Dbuiltin_loaders=all
        ;;
    librsvg)
        cross_cargo -p librsvg-c --features capi,pixbuf
        dest="$PREFIX/include/librsvg-2.0/librsvg"
        mkdir -p "$dest"
        cd "$SRC_DIR/include/librsvg"
        install -m 644 ./*.h "$dest/"
        IFS=. read -r major minor micro <<< "$PKG_REF"
        sed "s/@LIBRSVG_MAJOR_VERSION@/$major/g;s/@LIBRSVG_MINOR_VERSION@/$minor/g;s/@LIBRSVG_MICRO_VERSION@/$micro/g;s/@PACKAGE_VERSION@/$PKG_REF/g" \
            rsvg-version.h.in > "$dest/rsvg-version.h"
        sed 's/@LIBRSVG_HAVE_PIXBUF@/1/g' rsvg-features.h.in > "$dest/rsvg-features.h"
        # Cargo's winapi alias points to the same system import library as MinGW.
        sed -i 's/-lwinapi_kernel32/-lkernel32/g' "$PREFIX/lib/pkgconfig/librsvg_c.pc"
        static_pc librsvg-2.0 "$PKG_REF" "-lrsvg_2" \
            "-I$PREFIX/include/librsvg-2.0"
        echo 'Requires: librsvg_c cairo pangocairo gdk-pixbuf-2.0 libxml-2.0' >> "$PREFIX/lib/pkgconfig/librsvg-2.0.pc"
        ;;
    *) echo "Unexpected package: $PKG_NAME" >&2; exit 2 ;;
esac
