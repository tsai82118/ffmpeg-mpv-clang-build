# Contributing to `ffmpeg-mpv-clang-build`

感謝你對本專案的興趣！在開立 Issue 或提交 Pull Request 前，請先閱讀本文件。

## 1. 維護範圍與 Clean-Room 規則 / Scope & Clean-Room Policy

- 本倉庫維護獨立 **MIT** 工具鏈建置器、Shell-stage 建置配方（`scripts.d/*.sh` + `packages/manifest.json`）、CI/CD 與合規驗證腳本。
- **Strict Clean-Room Rule：** 不得複製或引入無明確授權之第三方建置配方（亦不得於建置期 clone 外部非標準配方倉）。
- 上游 FFmpeg / mpv / LLVM 本身的功能錯誤或解碼問題，請優先回報至對應上游專案：
  - FFmpeg: https://code.ffmpeg.org/FFmpeg/FFmpeg/issues
  - mpv: https://github.com/mpv-player/mpv/issues
  - LLVM: https://github.com/llvm/llvm-project/issues

## 2. Pull Request 規範 / Pull Request Guidelines

1. **維持 GPLv3 公開分發合規：** 預設 `--license gpl` 不得引入 `non-free`、`GPL-2.0-only`、`SSPL`、`AGPL`、`CC-NC` 或 `UNLICENSED` 元件。
2. **維持雙架構隔離：** 不可破壞「先編譯 `x86-64-v3`、後編譯 `x86-64`」的安全順序。
3. **通過離線回歸測試：**
   ```powershell
   python.exe .\tests\test_offline.py
   ```
   ```bash
   python3 tests/test_offline.py
   ```
4. **檔案編碼規範：** `.ps1` 為 UTF-8 with BOM + CRLF；其餘文字檔為 UTF-8 without BOM + LF。
