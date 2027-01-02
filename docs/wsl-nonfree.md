# 在 WSL2 本機編譯 Windows nonfree 版

**僅供本機自用。請勿上傳或散布產生的程式、DLL、ZIP 或整個輸出目錄。** 本專案分享建置腳本，公開產品維持 GPL 隔離。這條路徑會額外編入 FDK-AAC、FDK xHE-AAC 和 MPEG-H 解碼器。各元件條款見本機產物的 `LICENSE.txt`、`LICENSES/` 及 `THIRD_PARTY_LICENSES.md`。

目前兩種架構都已用精簡版 FFmpeg 在 Wine 核對 FDK-AAC 編解碼、xHE-AAC 編碼和 MPEG-H 解碼的註冊。完整 nonfree 產品和正式 PGO 回用仍待端到端驗收。

## 第一次執行

在 x86-64 的 WSL2 Linux 發行版中準備 Bash、Python 3.10+、支援 SHA-256 儲存庫的 Git 和可連線到 Linux Docker 引擎的 Docker CLI。Docker 至少需要 8 GiB 記憶體，建議預留更多記憶體與數十 GiB 磁碟空間。建議在 Linux 家目錄操作，使用 Git checkout 以便記錄建置來源。

```bash
cd ~
git clone --branch ci/m2-m3 --single-branch https://github.com/tsai82118/ffmpeg-mpv-clang-build.git
cd ffmpeg-mpv-clang-build
bash scripts/build-nonfree.sh --dry-run
bash scripts/build-nonfree.sh --check
```

`--dry-run` 離線檢查清單與選項。`--check` 會按 `toolchain.lock.json` 的 digest 使用或拉取本專案的 M0 映像、解析上游版本並檢查 PGO，不會編譯產品。正式執行會重新鎖定當次來源，避免重用舊的建置目錄。

## 選一種建置方式

```bash
# 穩定版，通用 CPU，FFmpeg 與 mpv 各一份 ZIP（預設值）
bash scripts/build-nonfree.sh

# 穩定版，僅 FFmpeg、ffprobe、ffplay
bash scripts/build-nonfree.sh --channel stable --product ffmpeg

# 每日版，僅 mpv 套件
bash scripts/build-nonfree.sh --channel daily --product mpv

# 每日版，兩套產品，限支援 x86-64-v3 的電腦
bash scripts/build-nonfree.sh --channel nightly --product both --arch x86-64-v3
```

- `stable` 使用清單指定的 FFmpeg 與 mpv 穩定標籤。`daily` 和 `nightly` 同義，採用各自開發分支當次解析的 commit。
- `ffmpeg` 會跳過 FFmpeg 之後的播放器階段。`mpv` 仍會從原始碼建置同一架構的 FFmpeg 靜態庫，略過三個命令列程式。`both` 共用一次依賴建置。
- mpv 包含 libmpv、MuJS、Lua 與 25 個授權記錄齊全的 GLSL，預設關閉 shader。選用建議見 [播放器說明](../packages/README-MPV-SHADERS.txt)。
- `--arch x86-64` 是通用預設。選 v3 時，建置機也須能在 Wine 中執行該架構程式。請依序執行多次建置，以免各容器爭用記憶體。
- 腳本保留 2 GiB 給容器外使用，限制 CPU 和記憶體，沿用引擎的平行度調整與連結鎖。這無法保證在其他程式同時占用大量 RAM 時不會 OOM。

## 預訓練資料與快取

`--pgo auto` 依頻道讀取 [M3 雙架構資料](m3-profiles.md)。stable 只回用相同穩定版本與相符來源，不按時間過期。nightly 或 daily 僅接受未滿七天的相容資料。網路失敗、資料缺失、過期、相容性或 SHA-256 驗證失敗時，auto 會警告並使用純 ThinLTO。`--pgo required` 會停止，`--pgo off` 不下載。

M0 映像和按架構與映像識別碼隔離的 Docker 快取可省去重複工作。目標端 PGO 用於最佳化成品，腳本不會自行訓練，也不保證縮短編譯時間。只會回用共用目標的合成訓練資料，沒有針對新增 nonfree 庫的訓練。

## 確認結果

每次執行建立獨立的 `out/nonfree/<頻道>/<架構>/<產品>-<隨機碼>/`。完整建置通過 Wine、PE、授權及 ZIP 校驗後會印出 `Verified local packages in`。進入該目錄執行 `sha256sum -c SHA256SUMS.txt` 可再檢查 ZIP。`plan.json` 記錄實際 PGO 選擇，`pinned.json` 記錄來源，`revisions.json` 記錄建置時核對的版本。`--check` 只留下預檢資料。若過程中斷，請勿把殘留 ZIP 視為通過驗收。
