#!/usr/bin/env bash
# Sourced only inside a single target stage. Keep native generators on the host.
# Give version generators a single verified name in the shallow checkout.
fetch_pinned_tag() {
    local tag="refs/tags/$PKG_REF"
    git -C "$SRC_DIR" check-ref-format "$tag"
    git -C "$SRC_DIR" fetch --no-tags --depth=1 origin "$tag:$tag"
    if [[ "$(git -C "$SRC_DIR" rev-parse "$tag^{commit}")" != "$(git -C "$SRC_DIR" rev-parse HEAD)" ]]; then
        echo "$PKG_NAME tag differs from pinned commit" >&2
        return 1
    fi
}

cross_configure() {
    cmake -G Ninja -S "$SRC_DIR" -B "$BUILD_DIR" \
        -DCMAKE_TOOLCHAIN_FILE="$CMAKE_TOOLCHAIN_FILE" \
        -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX" \
        -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
        -DBUILD_SHARED_LIBS=OFF -DBUILD_TESTING=OFF "$@"
}

cross_cmake() {
    cross_configure "$@"
    cmake --build "$BUILD_DIR" -j "$JOBS"
    cmake --install "$BUILD_DIR"
}

cross_meson() {
    meson setup "$BUILD_DIR" "$SRC_DIR" --cross-file "$MESON_CROSS_FILE" \
        --prefix="$PREFIX" --libdir=lib --buildtype=release --default-library=static \
        --wrap-mode="${WRAP_MODE:-nofallback}" --prefer-static "$@"
    ninja -C "$BUILD_DIR" -j "$JOBS" install
}

cross_autotools() {
    if [[ ! -x "$SRC_DIR/configure" ]]; then
        (cd "$SRC_DIR" && autoreconf -fiv)
    fi
    cd "$BUILD_DIR"
    CONF=1 CC="$TARGET_ARCH-clang" CXX="$TARGET_ARCH-clang++" AR="$TARGET_ARCH-ar" \
        RANLIB="$TARGET_ARCH-ranlib" NM="$TARGET_ARCH-nm" STRIP="$TARGET_ARCH-strip" \
        PKG_CONFIG="$TARGET_ARCH-pkg-config" WINDRES="$TARGET_ARCH-windres" \
        "$SRC_DIR/configure" --host="$TARGET_ARCH" --prefix="$PREFIX" \
        --disable-shared --enable-static "$@"
    local make_args=()
    if [[ -n "${MAKE_SUBDIRS:-}" ]]; then make_args+=("SUBDIRS=$MAKE_SUBDIRS" "pkgdoc_DATA="); fi
    if [[ -n "${MAKE_DIR:-}" ]]; then make_args+=(-C "$MAKE_DIR"); fi
    make -j "$JOBS" "${make_args[@]}"
    make install "${make_args[@]}"
}

cross_cargo() {
    export RUSTUP_HOME="$TOOLCHAIN_DIR/rustup/.rustup"
    export PATH="$TOOLCHAIN_DIR/rustup/.cargo/bin:$PATH"
    export CARGO_TARGET_X86_64_PC_WINDOWS_GNU_LINKER="$TARGET_ARCH-clang"
    export CC_x86_64_pc_windows_gnu="$TARGET_ARCH-clang" CXX_x86_64_pc_windows_gnu="$TARGET_ARCH-clang++"
    export AR_x86_64_pc_windows_gnu="$TARGET_ARCH-ar"
    export CARGO_TARGET_X86_64_PC_WINDOWS_GNU_RUSTFLAGS="-C target-cpu=$GCC_ARCH -C control-flow-guard=yes"
    # Let the final LLD link optimize both Rust staticlibs together. Cargo
    # must leave their copies of std compatible and emit ThinLTO summaries.
    export CARGO_PROFILE_RELEASE_LTO=off CARGO_PROFILE_RELEASE_DEBUG=0
    CARGO_TARGET_X86_64_PC_WINDOWS_GNU_RUSTFLAGS+=" -C linker-plugin-lto"
    export RUSTC_WRAPPER=sccache CARGO_INCREMENTAL=0
    export PKG_CONFIG_x86_64_pc_windows_gnu="$TARGET_ARCH-pkg-config" PKG_CONFIG_ALLOW_CROSS=1
    export PKG_CONFIG_ALL_STATIC=1
    cd "$SRC_DIR"
    cargo cinstall --locked --release --jobs "$JOBS" --target "$RUST_TARGET_TRIPLE" \
        --library-type staticlib --prefix "$PREFIX" --libdir "$PREFIX/lib" "$@"
}

# Some projects do not install metadata for their static targets.
static_pc() {
    local module="$1" version="$2" libs="$3" cflags="${4:-}"
    cat > "$PREFIX/lib/pkgconfig/$module.pc" <<EOF
prefix=$PREFIX
libdir=$PREFIX/lib
includedir=$PREFIX/include
Name: $module
Description: $module for MinGW
Version: $version
Libs: -L$PREFIX/lib $libs
Cflags: -I$PREFIX/include $cflags
EOF
}
