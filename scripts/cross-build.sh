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
    # Both staticlibs carry Rust std. Cross-crate ThinLTO in just one archive
    # creates incompatible copies of the runtime when linking the two together.
    export CARGO_PROFILE_RELEASE_LTO=off CARGO_PROFILE_RELEASE_DEBUG=0
    if [[ "${FULL_LTO_RUST:-0}" == 1 ]]; then
        CARGO_TARGET_X86_64_PC_WINDOWS_GNU_RUSTFLAGS+=" -C linker-plugin-lto"
    fi
    export RUSTC_WRAPPER=sccache CARGO_INCREMENTAL=0
    export PKG_CONFIG_x86_64_pc_windows_gnu="$TARGET_ARCH-pkg-config" PKG_CONFIG_ALLOW_CROSS=1
    export PKG_CONFIG_ALL_STATIC=1
    cd "$SRC_DIR"
    cargo cinstall --locked --release --jobs "$JOBS" --target "$RUST_TARGET_TRIPLE" \
        --library-type staticlib --prefix "$PREFIX" --libdir "$PREFIX/lib" "$@"
    if [[ "${FULL_LTO_RUST:-0}" == 1 ]]; then
        local crate
        case "$PKG_NAME" in
            rav1e) crate=rav1e ;;
            librsvg) crate=rsvg_2 ;;
            *) echo "Unsupported Rust staticlib: $PKG_NAME" >&2; exit 1 ;;
        esac
        promote_rust_crate "$crate"
    fi
}

# rustc emits ThinLTO summaries with linker-plugin-lto. Re-emit just the
# selected crate's IR as Full LTO, leaving std and shared dependencies alone.
promote_rust_crate() (
    local crate="$1" library="$PREFIX/lib/lib$1.a" obj
    mkdir -p "$BUILD_DIR/ir"
    cd "$BUILD_DIR/ir"
    local -a members
    mapfile -t members < <("$TARGET_ARCH-ar" t "$library" | grep -E "^$crate-[a-f0-9]+\\.$crate\\.[a-f0-9]+-cgu\\.[0-9]+\\.rcgu\\.o$")
    if (( ${#members[@]} == 0 )); then echo "Missing Rust IR for $crate" >&2; exit 1; fi
    for obj in "${members[@]}"; do
        "$TARGET_ARCH-ar" p "$library" "$obj" > crate.bc
        "$TARGET_ARCH-clang" -flto=full -x ir -c crate.bc -o "$obj"
    done
    "$TARGET_ARCH-ar" rcs "$library" "${members[@]}"
)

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
