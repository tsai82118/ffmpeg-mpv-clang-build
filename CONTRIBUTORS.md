# Contributors / 貢獻者名單

## Project Maintainer / 專案作者與維護者

- **Peter Tsai ([`@tsai82118`](https://github.com/tsai82118))**
  - Project originator, architecture decisions, hardware/runtime testing, GitHub repository & CI operations

## AI Co-Authors & Engineering Assistants / AI 共同開發者

- **Antigravity (Google DeepMind)**
  - M0 clean-room monorepo bootstrap, 2-stage Host Clang IR PGO split workflow (`resolve-inputs` -> `train-host-clang-pgo` -> `build-toolchain`), pinned `sccache v0.23.0` integration, OCI container packaging, clean-room script refactoring, and offline test suite

- **OpenAI Codex**
  - **M3** — Added dual-architecture PGO training and reuse, isolated profile generations, native Teletext rendering checks, LLVM mismatch diagnostics and archive-backed workload coverage.
  - **M0** — Optimized the LLVM host tools with ThinLTO, BOLT and mimalloc, verified LLD profile coverage for COFF and ThinLTO, and added recovery for interrupted toolchain releases.
  - **M2** — Implemented full GPL builds for stable and nightly, verified source mirrors and package contents, and added CI checks for uploads and retention.
  - **M2d** — Built and tested a [DVB Teletext subset of ZVBI](docs/m2d.md) that excludes the GPL-2.0-only modules. Switched the static zlib provider to zlib-ng compatibility mode and verified CPU dispatch and compression on both Windows targets.
  - **Product hardening** — Enabled zero initialization for eligible C and C++ automatic variables up to 64 bytes, checked the boundary in LLVM IR, and added PGO compatibility checks for the compiler flags and zlib-ng source.
  - **M3** — [Compared LTO configurations](docs/m3-lto.md), tuned ThinLTO imports, expanded synthetic PGO training for both CPU targets, and [extended Windows mpv support](docs/m3-player.md) with MuJS, libmpv and playback checks.
  - **WSL2** — Added [local nonfree build scripts](docs/wsl-nonfree.md) with product selection and PGO validation, and tested FDK-AAC, xHE-AAC and MPEG-H codec registration on both targets.

> **Attribution Note:** AI-assisted commits may include the trailer matching the tool actually executing the session (e.g., `Co-authored-by: Antigravity (Google DeepMind) <noreply@google.com>`).

## Upstream Foundations & Reference Patterns

- **LLVM / Clang / LLD / compiler-rt / libc++ / libunwind** (`Apache-2.0 WITH LLVM-exception`) — https://github.com/llvm/llvm-project
- **MinGW-w64** (`ZPL-2.1 AND MIT` / Public Domain) — https://github.com/mingw-w64/mingw-w64
- **Rust / Cargo** (`MIT OR Apache-2.0`) — https://github.com/rust-lang/rust
- **cargo-c** (`MIT`) — https://github.com/lu-zero/cargo-c
- **Mozilla sccache** (`Apache-2.0`) — https://github.com/mozilla/sccache
- **Microsoft C++/WinRT** (`MIT`) — https://github.com/microsoft/cppwinrt
- **Microsoft windows-rs (`Windows.winmd`)** (`Apache-2.0`) — https://github.com/microsoft/windows-rs
- **Microsoft mimalloc** (`MIT`) — https://github.com/microsoft/mimalloc
- **FFmpeg** & **mpv** and all upstream open-source codec & GLSL shader authors
- **Clean-room build-stage pattern reference:** `FFmpeg-Builds/FFmpeg-Builds` (`MIT`) and `mpv-player/mpv` official `ci/build-mingw64-full.sh`
