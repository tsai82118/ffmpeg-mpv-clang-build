#!/usr/bin/env bash
set -euo pipefail

HEADERS_BUILD="$BUILD_DIR/.headers-build"
rm -rf "$HEADERS_BUILD"
cmake -S "$SRC_DIR/Vulkan-Headers" -B "$HEADERS_BUILD" -G Ninja \
    -DCMAKE_TOOLCHAIN_FILE="$CMAKE_TOOLCHAIN_FILE" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DVULKAN_HEADERS_ENABLE_TESTS=OFF \
    -DVULKAN_HEADERS_ENABLE_INSTALL=ON
ninja -C "$HEADERS_BUILD" install
rm -rf "$HEADERS_BUILD"

cmake -S "$SRC_DIR" -B "$BUILD_DIR" -G Ninja \
    -DCMAKE_TOOLCHAIN_FILE="$CMAKE_TOOLCHAIN_FILE" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DVULKAN_SHIM_IMPERSONATE=ON

ninja -C "$BUILD_DIR" -j "$JOBS"
ninja -C "$BUILD_DIR" install

if [[ ! -f "$PREFIX/share/vulkan/registry/vk.xml" && -f "$SRC_DIR/Vulkan-Headers/registry/vk.xml" ]]; then
    mkdir -p "$PREFIX/share/vulkan/registry"
    cp -f "$SRC_DIR/Vulkan-Headers/registry/vk.xml" "$PREFIX/share/vulkan/registry/vk.xml"
fi
for req in \
    "$PREFIX/include/vulkan/vulkan.h" \
    "$PREFIX/include/vulkan/vulkan_core.h" \
    "$PREFIX/include/vk_video/vulkan_video_codec_h264std.h" \
    "$PREFIX/share/vulkan/registry/vk.xml" \
    "$PREFIX/lib/libvulkan-1.a" \
    "$PREFIX/lib/pkgconfig/vulkan.pc"; do
    if [[ ! -s "$req" ]]; then
        echo "ERROR: Expected Vulkan artifact missing: $req" >&2
        exit 1
    fi
done
