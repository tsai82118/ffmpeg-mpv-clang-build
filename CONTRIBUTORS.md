# Contributors / 貢獻者名單

## Project Maintainer / 專案作者與維護者

- **Peter Tsai ([`@tsai82118`](https://github.com/tsai82118))**
  - Project originator, architecture decisions, hardware/runtime testing, GitHub repository & CI operations

## AI Co-Author & Engineering Assistant / AI 共同開發者

- **Antigravity (Google DeepMind)**
  - M0 clean-room monorepo bootstrap, 2-stage Host Clang IR PGO split workflow (`resolve-inputs` -> `train-host-clang-pgo` -> `build-toolchain`), pinned `sccache v0.23.0` integration, OCI container packaging, clean-room script refactoring, and offline test suite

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
