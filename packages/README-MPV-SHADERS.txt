The player starts with no GLSL shaders enabled. Nothing here changes mpv.conf.
Keep this default on battery power or when decoding already uses most of the GPU.

Try one preset at a time. Start playback with the optional input template

    mpv.com --input-conf="~~/input-shaders.conf" "video.mkv"

Ctrl+0 clears all active GLSL shaders. Ctrl+1 through Ctrl+4 replace the chain.

    Ctrl+1  Integrated GPU       CfL Lite and CAS for light chroma and sharpening
    Ctrl+2  Midrange GPU         FSRCNNX, CfL, SSim and adaptive sharpening for live action
    Ctrl+3  Fast iGPU or better  Anime4K Mode A and CfL Lite for animation
    Ctrl+4  High-end GPU         ArtCNN, CfL and SSim for demanding scaling

For the named presets, use --include="~~/mpv-shaders-presets.conf" and one of
--profile=shader-igpu, shader-liveaction, shader-anime or shader-highend.
The live-action and high-end profiles also set linear-downscaling=no.
The recommendations are unbenchmarked. Check frame drops with Shift+I.
Use a lighter chain or Ctrl+0 if rendering cannot maintain the source frame rate.

Alt+g and live parameter controls depend on input_plus.lua and gpu-next.
The script is not included. Those bindings are commented out in the public pack.
Read portable_config/SHADERS_CATALOG.md for sources and LICENSES/shaders/
for the individual terms. Sync-MpvShaders.ps1 -Mode Official -SkipInputPlus
keeps the curated selection. Local updates change the shipped checksums.
