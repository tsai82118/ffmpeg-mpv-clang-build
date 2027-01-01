#!/usr/bin/env bash
set -euo pipefail
source "$SCRIPT_DIR/cross-build.sh"

case "$PKG_NAME" in
    mujs)
        cd "$SRC_DIR"
        make one.c astnames.h opnames.h
        "$TARGET_ARCH-clang" -std=gnu11 -c one.c -o "$BUILD_DIR/mujs.o"
        "$TARGET_ARCH-ar" rcs "$PREFIX/lib/libmujs.a" "$BUILD_DIR/mujs.o"
        install -m 644 mujs.h "$PREFIX/include/"
        version=$(awk '/^#define JS_VERSION_(MAJOR|MINOR|PATCH) / {print $3}' mujs.h | paste -sd.)
        static_pc mujs "$version" "-lmujs"
        ;;
    angle-headers)
        cp -R "$SRC_DIR/include/"{EGL,KHR,GLES2,GLES3} "$PREFIX/include/"
        ;;
    libarchive)
        cross_cmake -DENABLE_TEST=OFF -DENABLE_TAR=OFF -DENABLE_CPIO=OFF \
            -DENABLE_CAT=OFF -DENABLE_UNZIP=OFF -DENABLE_INSTALL=ON \
            -DENABLE_OPENSSL=OFF -DENABLE_LIBXML2=OFF -DENABLE_EXPAT=OFF \
            -DENABLE_WERROR=OFF -DENABLE_ACL=OFF -DENABLE_XATTR=OFF
        grep -q LIBARCHIVE_STATIC "$PREFIX/lib/pkgconfig/libarchive.pc"
        ;;
    uchardet) cross_cmake -DBUILD_BINARY=OFF ;;
    libsixel)
        cd "$BUILD_DIR"
        CONF=1 CC="$TARGET_ARCH-clang" "$SRC_DIR/configure" --host="$TARGET_ARCH" \
            --disable-shared --enable-static --without-libcurl --without-gd --without-png \
            --without-jpeg --without-gdk-pixbuf2
        # Build the library only, without regenerating the distributed autotools files.
        for src in "$SRC_DIR"/src/*.c; do
            [[ "$src" == */tests.c ]] || "$TARGET_ARCH-clang" -I. -Iinclude -I"$SRC_DIR/include" -c "$src"
        done
        "$TARGET_ARCH-ar" rcs "$PREFIX/lib/libsixel.a" ./*.o
        install -m 644 include/sixel.h "$PREFIX/include/"
        static_pc libsixel "${PKG_REF#v}" "-lsixel"
        ;;
    libudfread|libdvdnav) cross_meson ;;
    libdvdread) GIT_DIR="$SRC_DIR/.git" cross_meson -Dlibdvdcss=disabled ;;
    libbluray)
        # This Clang sysroot provides stack protection without GCC's libssp.
        sed -i "/extra_dependencies += cc.find_library('ssp')/d" "$SRC_DIR/meson.build"
        record_source_patch
        cross_meson -Denable_tools=false -Dbdj_jar=disabled -Dembed_udfread=false \
            -Dlibxml2=disabled -Dfreetype=enabled
        ;;
    openal-soft)
        # libc++ exposes overloaded dereference operators. Preserve the reference
        # to each cluster without taking an ambiguous pointer to member.
        sed -i 's/transform(\&ContextBase::EffectSlotCluster::operator\*)/transform([](auto const\& p) -> decltype(auto) { return *p; })/' \
            "$SRC_DIR/alc/alc.cpp"
        record_source_patch
        cross_cmake -DLIBTYPE=STATIC -DCMAKE_CXX_SCAN_FOR_MODULES=OFF -DALSOFT_ENABLE_MODULES=OFF \
            -DALSOFT_EXAMPLES=OFF -DALSOFT_UTILS=OFF \
            -DALSOFT_INSTALL_CONFIG=OFF -DALSOFT_INSTALL_HRTF_DATA=OFF \
            -DALSOFT_INSTALL_AMBDEC_PRESETS=OFF
        # FFmpeg's standalone alGetError probe needs COM and the known-folder GUIDs.
        for lib in ole32 uuid; do
            pc="$PREFIX/lib/pkgconfig/openal.pc"
            if ! grep -Eq "^Libs(\.private)?:.*[[:space:]]-l$lib([[:space:]]|$)" "$pc"; then
                sed -i "/^Libs.private:/s/$/ -l$lib/" "$pc"
            fi
        done
        ;;
    rubberband)
        cross_meson -Dauto_features=disabled -Dfft=builtin -Dresampler=builtin
        ;;
    libva)
        # Meson's Windows targets explicitly request DLLs even in static builds.
        sed -i -e 's/shared_library(/library(/g' -e '/vs_module_defs *:/d' "$SRC_DIR/va/meson.build"
        record_source_patch
        cross_meson -Ddisable_drm=true -Dwith_x11=no -Dwith_glx=no -Dwith_wayland=no -Dwith_win32=yes
        ;;
    subrandr)
        export RUSTUP_HOME="$TOOLCHAIN_DIR/rustup/.rustup"
        export PATH="$TOOLCHAIN_DIR/rustup/.cargo/bin:$PATH"
        export CARGO_TARGET_X86_64_PC_WINDOWS_GNU_RUSTFLAGS="-C target-cpu=$GCC_ARCH -C control-flow-guard=yes -C linker-plugin-lto"
        export CARGO_PROFILE_RELEASE_LTO=off CARGO_INCREMENTAL=0 RUSTC_WRAPPER=sccache
        cd "$SRC_DIR"
        cargo rustc --locked --release --jobs "$JOBS" --target x86_64-pc-windows-gnu \
            --lib --crate-type staticlib
        install -m 644 target/x86_64-pc-windows-gnu/release/libsubrandr.a "$PREFIX/lib/"
        install -D -m 644 -t "$PREFIX/include/subrandr" include/*.h
        [[ "${PKG_REF#v}" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]]
        sed -i -e "s/SUBRANDR_MAJOR_PLACEHOLDER/${BASH_REMATCH[1]}/" \
            -e "s/SUBRANDR_MINOR_PLACEHOLDER/${BASH_REMATCH[2]}/" \
            -e "s/SUBRANDR_PATCH_PLACEHOLDER/${BASH_REMATCH[3]}/" "$PREFIX/include/subrandr/subrandr.h"
        static_pc subrandr "${PKG_REF#v}" "-lsubrandr -ldwrite -lfreetype -lharfbuzz"
        ;;
    *) echo "Unexpected Windows player dependency $PKG_NAME" >&2; exit 1 ;;
esac
