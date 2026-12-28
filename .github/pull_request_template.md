# Pull Request

## 1. 變更摘要 / Summary

<!-- 請簡述此 PR 解決的建置、工具鏈、CI 或腳本問題，以及主要變更內容。 -->

## 2. 變更類型 / Type of Change

- [ ] 工具鏈／編譯與連結參數調整（LLVM/Clang / 2-stage Host PGO / `GUARD_CF` / `sccache` / sysroot）
- [ ] Clean-room Shell-stage 套件配方（`scripts.d/` / `packages/manifest.json`）
- [ ] GitHub Actions CI / Docker / 建置與驗證腳本改進
- [ ] 授權合規、第三方聲明或著色器清單更新
- [ ] 文件或其他維護工作

## 3. 提交前檢查 / Pre-submission Checklist

- [ ] 遵守 clean-room 原則（未引入無頂層授權之第三方建置配方倉或程式碼）。
- [ ] 本機已通過離線回歸測試：`python3 tests/test_offline.py`（或 `python.exe .\tests\test_offline.py`）。
- [ ] 預設公開發行模式（`gpl`）未引入 `non-free`、`GPL-2.0-only`、`SSPL`、`AGPL`、`CC-NC` 或 `UNLICENSED` 元件。
- [ ] 確認 `x86-64-v3` 先建、`x86-64` 後建的雙架構 sysroot 隔離未被破壞。
- [ ] 若更動 `docker/Dockerfile.toolchain` 或 `scripts/build-toolchain.sh`，確認已知悉需重建並更新 `toolchain.lock.json`。
