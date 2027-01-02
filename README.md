# FFmpeg + mpv Windows x64 Clean-Room Monorepo (LLVM/Clang + Host PGO + ThinLTO + BOLT + GUARD_CF)

版本無關的 **Clean-Room MIT Monorepo**（遠端 Git 採 **SHA-256 object format**，64 碼 commit SHA），以 **零外部第三方建置配方倉依賴** 的方式持續追蹤 **latest stable** 工具鏈：**LLVM/Clang（Host IR PGO + ThinLTO + BOLT + mimalloc）＋ MinGW-w64 雙架構 sysroots（`x86-64-v3` 與 `x86-64`，全鏈路 `GUARD_CF`）＋ 預編 `libclang_rt.profile` ＋ Rust stable / `cargo-c` ＋ `sccache`**，並以宣告式 **Shell stages（`scripts.d/*.sh` + `packages/manifest.json`）** 建置可公開分發之 **GNU GPL-3.0-or-later** `ffmpeg.exe` / `mpv.exe`。

> Version-agnostic clean-room MIT monorepo (Git **SHA-256** object format) continuously tracking **latest stable** **LLVM/Clang (Host IR PGO + ThinLTO + BOLT + mimalloc)**, **MinGW-w64**, **Rust stable**, **cargo-c**, and **sccache** to publish a GHCR container image, version-free `.tar.zst` archives, pre-trained Host Clang IR PGO profile (`clang-host-pgo.profdata`), and (starting in M1) declarative Shell-stage GPLv3 Windows x64 builds of **FFmpeg** and **mpv**.

---

## 目前里程碑狀態 / Milestone Roadmap

**概念驗證已通過。** [完整 CI #4](https://github.com/tsai82118/ffmpeg-mpv-clang-build/actions/runs/52501306838) 已驗證 stable 與 nightly 在 x86-64-v3、x86-64 的 FFmpeg 和 mpv 完整產品。stable 另在本機通過雙架構 Tier 0 合成 PGO 訓練、回用和 Windows 原生驗收。這些結果來自測試分支，尚未合併 main 或發佈產品 Release。

| Milestone | Scope | Status |
|---|---|---|
| **M0** | Repository scaffold (SHA-256 Git), standalone MIT toolchain builder (latest stable), **Host IR PGO + ThinLTO + BOLT + mimalloc** (3-job split workflow), dynamic latest-stable `sccache` (`.sha256` verified), GHCR container image, version-free `toolchain-latest` `.tar.zst` release, compliance/verification/PGO utilities, offline test suite | [Rolling toolchain](../../releases/tag/toolchain-latest) and GHCR, pinned by `toolchain.lock.json` |
| **M1** | Clean-room Shell-stage build engine (`scripts.d/*.sh` + `packages/manifest.json`) with minimal `ffmpeg.exe` + `mpv.exe` passing dual-arch `GUARD_CF` verification | **Minimal verified on nightly and stable, both architectures** |
| **M2** | Full codec/filter parity (Wave 1/1b/2/VMAF/Wave 3), 25 curated license-audited GLSL shaders, and declarative update watcher | [Full CI passed on nightly and stable, both architectures](https://github.com/tsai82118/ffmpeg-mpv-clang-build/actions/runs/52501306838) |
| **M3** | ThinLTO with tuned imports, target-side GPLv3 synthetic `lavfi` PGO, resource auto-tuning & cache hygiene | [Previous benchmark passed all 20 jobs](https://github.com/tsai82118/ffmpeg-mpv-clang-build/actions/runs/52607235384). [Windows player proof of concept and isolated libvpx checks passed on both architectures](docs/m3-player.md). |

### M3 雙架構建置設定

**`x86-64-v3` 與通用 `x86-64` 統一使用 ThinLTO、常用庫 PGO 和相同的匯入門檻。** 完整 GPL 建置將目標端 C/C++、LuaJIT 的 C 程式碼和 Rust crate 交給 LLD 做 ThinLTO。組合語言與預編執行庫保留原生機器碼，Linux 主機工具由 M0 獨立最佳化。兩個架構各用一份 `pgo-clang-<arch>.profdata`，選單和 CI 不再區分 Full LTO 等級。

FFmpeg、ffprobe、ffplay 和 mpv 在最終連結時採用 `-import-instr-limit=40`、`-import-hot-multiplier=50` 和 `-import-cold-multiplier=0.0`。一般直接呼叫的匯入預算是 40 條 LLVM IR 指令，熱呼叫是 2,000 條，冷呼叫是 0 條。[LLVM 的匯入規則](https://github.com/llvm/llvm-project/blob/main/llvm/lib/Transforms/IPO/FunctionImport.cpp) 仍允許 `alwaysinline` 等例外。這組設定旨在限制程式碼膨脹並保留熱路徑的最佳化空間。

目標端 PGO 涵蓋 **19 個建置階段**，包括 SVT-AV1、libaom、libvpx、x265、x264、libjxl、libopus、libass、zimg、libsoxr、VMAF、libplacebo、dav1d、HarfBuzz、FreeType、LAME、libwebp、FFmpeg 和 mpv。FFmpeg 內的 libavfilter、libavcodec、libswscale 和 libswresample 共用 FFmpeg 的來源版本。22 個合成案例涵蓋軟體編解碼、重度 CPU 濾鏡、ASS 繪製、縮放、音訊重取樣、探測及播放。每個案例都須成功並產生非空計數檔，才能合併該架構的資料。

**新版 M0 的完整產品 PGO 尚待驗收。** [M3 回用及刷新流程](docs/m3-profiles.md) 先驗證完整雙架構資料，失效時在同一輪重訓。nightly 用未滿七天的 `pgo-latest`，stable 用版本與來源完全匹配的 `pgo-stable`。手動指定不相容的 `--pgo-dir` 會報錯。[歷史實測報告](docs/m3-lto.md) 保留原先 15 組冷建置、30 個 ZIP 與同機編解碼量測，尚無新配置的效能或體積數據。

### WSL2 本機 nonfree 建置（實驗性）

在 WSL2 使用 `bash scripts/build-nonfree.sh --dry-run` 預覽，移除 `--dry-run` 即以鎖定的 M0 映像建置。可選 stable、nightly 或 daily，並指定 FFmpeg、mpv 或兩者。**腳本可分享，nonfree 產物只供本機自用，請勿散布。** [建置範例、PGO 回用與驗收狀態](docs/wsl-nonfree.md)

### Windows 播放器與來源驗證

完整 GPL 配置在 FFmpeg 之前先建置共用的光碟、Rubber Band、OpenAL 和 Win32 VA-API 依賴，再安裝播放器專用依賴。詳見 [M2d 功能範圍與驗收方式](docs/m2d.md)。mpv.exe 靜態連結 FFmpeg，另附可供其他程式嵌入的 libmpv DLL、MinGW 匯入庫和公開標頭。Windows 版啟用 Win32 threads、WASAPI、D3D11、Vulkan、OpenGL、ANGLE、VA-API Win32、CUDA 互通、SDL2、OpenAL、MuJS、LuaJIT、subrandr、VapourSynth、壓縮檔、CDDA、DVD-Audio、DVD 導覽與 Blu-ray。解碼器清單由本次 FFmpeg 提供，硬體加速仍取決於驅動與裝置。最小配置不需要這組附加庫。

[著色器指南](packages/README-MPV-SHADERS.txt) 說明 25 個 GLSL 檔案的使用方式。預設不載入濾鏡。內顯先試 Ctrl+1，中階寫實影片試 Ctrl+2，動畫試 Ctrl+3，高階 GPU 試 Ctrl+4。Ctrl+0 可清空濾鏡。這些快捷鍵需自行載入範本，發行包不含 input_plus.lua，Alt+g 維持註解。授權檔與各別來源保留在 LICENSES/shaders。

兩架構的 [mpv 概念驗證](docs/m3-player.md) 已通過。這次沿用同架構的既有 FFmpeg 靜態庫，驗證播放器、嵌入介面、腳本與 GPU 短片。新 M0 的 libvpx 已獨立通過 ThinLTO 和 PGO 插樁編譯。完整產品重訓及回用仍待另行驗收。

| 階段 | 驗證內容 |
|---|---|
| A　保存來源 | 每輪解析建立獨立識別碼。stage 外保存實際 checkout、來源與重試次數，補丁前後分開記錄。清理前重驗工作版本、補丁及 gitlink。產品與訓練資料跨架構核對相同來源及補丁摘要。 |
| B　核准鏡像 | dav1d、libvpx、MuJS 的候選必須與原站相同 ref 的完整提交一致。x264 只用 VideoLAN。暫時性失敗才重試，包含延遲下載的 checkout，同一 Git 套件共用 720 秒上限，最多三次嘗試。 |
| C　官方 API | 原站 Git 暫時失敗時，對有明確分支或標籤且受支援的 GitLab、Gitiles、Codeberg 專案查詢原站 API。無法核實版本即停止。鏡像不決定版本。 |

訓練第 1 項產生 48 kHz 雙聲道，第 12 項將合成畫面轉換成 10-bit BT.2020 PQ，保留 4K HEVC 並實際縮放至 1080p FFV1。ffprobe 分別檢查這三個檔案，檢查本身的計數不會加入訓練。


---

## M0 核心設計亮點 / Key M0 Capabilities

**2026-12-30 工具鏈已公開驗證。** [M0 建置 #5](https://github.com/tsai82118/ffmpeg-mpv-clang-build/actions/runs/52701852118) 完成兩階段編譯、BOLT 和固定映像的離線測試。切換 Release 標籤時遇到 HTTP 403，原工作流因此仍顯示失敗。後續沿用同一批成品完成切換，從 [toolchain-latest](https://github.com/tsai82118/ffmpeg-mpv-clang-build/releases/tag/toolchain-latest) 匿名下載九個檔案並逐一核對 SHA-256。[鎖檔](toolchain.lock.json) 記錄原始建置提交、映像 digest 和校驗清單雜湊。

1. **獨立 MIT 工具鏈建置器（`scripts/build-toolchain.sh`，全元件預設 latest stable）**：
   - 僅拉取授權明確之上游原始碼並動態解析最新穩定版：`llvm/llvm-project`（最新 `llvmorg-X.Y.Z`，`Apache-2.0 WITH LLVM-exception`）、`mingw-w64/mingw-w64`（最新 `vX.Y.Z`，`ZPL-2.1 AND MIT` / `Public Domain`）、`microsoft/cppwinrt`（`MIT`）、`microsoft/windows-rs` `Windows.winmd`（`Apache-2.0`）、Rust / Cargo（`stable`，鎖定至實測 `X.Y.Z`，`MIT OR Apache-2.0`）、`lu-zero/cargo-c`（`releases/latest`，`MIT`）、`mozilla/sccache`（最新 `vX.Y.Z` 並核對官方 `.sha256`，`Apache-2.0`）。
   - **版本無關命名**：安裝路徑固定為 `clang_root/`，GHCR tags 為 `:latest` 與 `:YYYYMMDD`，`.tar.zst` 與 `pgo-latest` 檔名皆不含寫死版號；實際精確版本記錄於 `toolchain.lock.json` 與 `toolchain-metadata.json`。
   - **雙架構嚴格隔離**：先編 `x86-64-v3`，後編基準 `x86-64`，確保共用 `libclang_rt.builtins.a` 與 `libclang_rt.profile` 相容所有 64 位元 x86 CPU。
   - **全鏈路 `GUARD_CF`**：`mingw-w64-crt --enable-cfguard`、cross wrappers 強制 `-mguard=cf` / `--guard-cf`，並通過 `smoke-{c,cpp,pgo}.exe` 煙霧測試。
   - **預編 `libclang_rt.profile`**：同時安裝至 `lib/windows/libclang_rt.profile-x86_64.a` 與 `lib/x86_64-pc-windows-gnu/libclang_rt.profile.a`，為 M1/M3 目標端 `pgo-latest` 就緒。
   - **完整 SHA-256 Git 支援**：所有腳本與驗證器皆同時相容 40 碼 SHA-1（部分上游 repo）與 64 碼 SHA-256（本倉庫）。
   - **Host 編譯器路徑隔離**：於 `PATH` 前置 `$CLANG_ROOT/bin` 前即鎖定 Linux 主機 `HOST_CC`/`HOST_CXX`，避免 `gendef`/`widl`/`cppwinrt` 誤抓新建置之 MinGW 預設 Clang。
2. **Linux 主機工具採用 IR PGO、ThinLTO、BOLT 和 mimalloc**
   - `resolve-inputs`：驗證輸入並一次解析最新穩定版不可變 commit SHA，確保 Stage 1 與 Stage 2 完全同源。
   - `train-host-clang-pgo`：使用 Ubuntu 24.04 `clang` + `libclang-rt-<N>-dev` + `llvm-<N>` 建置 `-DLLVM_BUILD_INSTRUMENTED=IR`（`-DLLVM_VP_COUNTERS_PER_SITE=8`，排除 build-time `tblgen` 雜訊），以 `x86-64-v3` sysroot 與內建 C17 DSP / C++20 STL / ThinLTO + Full LTO + `ld.lld` 語料進行訓練，產出驗證過的 `clang-host-pgo.profdata` 與 `host-clang-pgo-metadata.json`。
   - 第二階段以 IR profile 和 ThinLTO 建置 Clang、LLD 與 LLVM 工具，保留 ELF relocation，隨附 mimalloc。BOLT 依照 IR 計數選取熱點插樁，重跑 C17、C++20、llvm-ar 與 MinGW COFF 連結，再對原始 ELF 重排函式、區塊並分離冷路徑。完成後重新執行兩種架構的冷快取連結。
   - 同時只允許一個 LLVM 連結，每次最多兩個 ThinLTO 後端。BOLT 單執行緒處理，位址空間受主機與 cgroup 記憶體限制。CI 另配置 8 GiB swap。失敗時停止發佈。
   - Windows 端依序建置 v3 與通用 sysroot。MinGW CRT、compiler-rt builtins 和 profile runtime 禁用 LTO。libc++、libc++abi、libunwind 使用對應架構的原生最佳化，不加 PGO。
   - FFmpeg 選用 Win32 threads。libaom 和 libvpx 使用各自的 Windows 同步實作，建置時檢查多執行緒仍開啟。x264 檢查 Win32 後端，x265、SVT-AV1 和 dav1d 延用上游 Windows 路徑。需要 POSIX API 的其他套件仍可連結靜態 winpthreads。
   - 每次更新先驗證固定 digest 的 GHCR 映像，再公開獨立候選版並匿名下載，核對九個資產的 SHA-256。切換標籤後再次下載驗證，確認鎖檔與成品相符後才淘汰前版。工具鏈發佈不會觸發產品 PGO 訓練。
3. **預裝最新穩定版 `sccache`**：
   - 官方靜態 `x86_64-unknown-linux-musl` binary（下載時同步核對官方 `.sha256` sidecar），同時收進 `toolchain-rustup.tar.zst`（供 Colab / VM 下載）並安裝至 `docker/Dockerfile.toolchain` 的 `/usr/local/bin/sccache`。 完整產品建置會記錄快取命中率與無法快取的呼叫次數。
4. **兩種預訓練 PGO 釋出邊界**：
   - **Host Clang 編譯器本體 IR PGO**（M0 已實作）：隨 `toolchain-latest` 以 `toolchain-host-pgo.tar.zst` 釋出（含 `clang-host-pgo.profdata` + `host-clang-pgo-metadata.json`）。
   - **目標端 FFmpeg/mpv 合成 `lavfi` PGO（`pgo-latest`）**：M0 已備妥乾淨版 `scripts/pgo_train.py`、`scripts/pgo_release.py`（版本無關檔名 `pgo-clang-<arch>.profdata`）與預編 `libclang_rt.profile`；`build.yml` 的訓練模式會建立及驗證兩個架構的 profile。

---

## 雙軌發佈與保留策略 / Dual-Track Release & Retention Policy (M1+)

本專案自 M1–M3 起採 **方案 A（雙軌解耦發佈）**，`packages/manifest.json` 將底層穩定相依套件（`packages`）與兩個獨立發佈頻道分離：

- **Daily / Nightly 頻道（GitHub `Latest`）**：追蹤 FFmpeg `master` 與 mpv `master`；GitHub Release 的 `Latest` 標記固定指向最新 Daily 建置，保留最新 14 個日常版本，清理流程絕不刪除 `stable`、`toolchain-latest` 或 `pgo-latest`。
- **Stable 頻道（`stable` tag，`--latest=false`）**：各產品獨立追蹤穩定版標籤，現階段手動選擇發佈時機，將 **FFmpeg 穩定版（`nX.Y(.Z)`）** 與 **mpv 穩定版（`vX.Y.Z`）** 的版本分別鎖定，mpv 使用同次建置的 FFmpeg 靜態庫。
- **驗證通過後滾動保留（`stable` + `stable-1`）**：`stable` Release 內固定保留**最新 `stable` 與前一版 `stable-1`**（含對應之 `SHA256SUMS`、`revisions.json` 與 GPLv3 授權合規檔）。只有在新的 `stable` 建置**完整通過驗證且正常完成 Release 發佈之後**，才移除 `stable` Release 內舊的 **`stable-2`** 版本檔案；若建置、驗證或上傳任一步驟失敗，既有 `stable` 與 `stable-1` 維持原狀不刪。

---

## 完整建置、訓練與切換檢核

現階段保留 `m1-build.yml` 作為獨立的 `minimal` 回歸測試。[`build.yml`](.github/workflows/build.yml) 使用 `full` GPL 設定。手動執行時，`channel` 可選 `nightly`、`stable` 或 `both`。測試分支 `ci/m2-m3` 以提交訊息中的 `[verify-full]` 啟動雙軌驗證。兩個架構使用同一份頻道來源清單和唯讀的鎖版工具鏈。

| 項目 | 操作與驗收方式 |
|---|---|
| M2a | 依 manifest 的相依順序建置 Wave 1／1b／2、Rust 和 VMAF。保留 x264 8+10-bit、x265 8+10+12-bit 及 VMAF 內建模型檢查。 |
| M2b | 加入 Wave 3 的 21 項功能。在 Wine 驗證註冊與合成輸出，再重驗 ZIP、PE、授權及雜湊。 |
| M2c | mpv 內附 25 支預設關閉的 GLSL。比對兩個架構的 shader 雜湊與來源。[`check-updates.yml`](.github/workflows/check-updates.yml) 進入預設分支後每日輸出 JSON 和 Markdown，僅報告候選更新。 |
| M3a | 完整產品統一採用 ThinLTO。每包的 `build-report.json` 記錄 `LtoMode`、`ThinLtoImportFlags`、`OptimizationProfile` 和 `PgoPackages`。連結器仍依鎖定與即時記憶體狀況控制併發。 |
| M3b | 兩架構共用同一輪固定來源，限 GPL 合成訓練。手動使用 `force_pgo_retrain` 可略過下載。測試分支僅驗收，不能寫入正式資產。 |
| M3c | 每個頻道與架構的 ccache、sccache 和 Cargo 合計上限 900 MiB。四路分攤 repo 目前用量距 9 GB 的剩餘額度，無法取得用量時跳過儲存。快取寫入成功後只清理同一分支的舊世代。交接 artifact 保留 1 天並在流程結束時清除。 |

預設 `publish=false`，CI 僅交接驗證結果與來源資料。只有在 `main` 手動開啟發佈並通過兩個架構的驗證後，發佈工作才有寫入 Release 的權限。訓練模式只交接 profile 與對應紀錄。Stable 檔名含產品、版本與 UTC 時間戳，兩個產品分別保留最近兩個版本，並在遠端檔案大小與雜湊驗證成功後才清理舊檔。

### 從舊建置切換前

以下紀錄對應 [`43a917d` 的非發佈 CI](https://github.com/tsai82118/ffmpeg-mpv-clang-build/actions/runs/52501306838)。後續版本應依相同項目重新驗收。

- [x] 兩頻道各兩個架構通過完整 CI。每路通過 17 項 Wine 合成測試與 ZIP 複驗，跨架構比對來源紀錄和 25 支 shader 的雜湊。
- [x] 在 Windows 原生環境驗收本機 stable 的 v3 ThinLTO 版，以及 v3 和 baseline 的 Tier 0 PGO 版，共 6 個 ZIP。Nightly 的兩路驗收使用 CI Wine。
- [x] 本機 stable 的兩個架構各完成 14 項合成訓練。核對兩份 `pgo-clang-<arch>.profdata`、`SHA256SUMS-pgo.txt`、`pgo-metadata.json` 與 `revisions-pgo.json`，再用各自的 profile 重編五個訓練目標並驗證兩種產品。
- [x] 本機比對 GPLv3、第三方文件與來源清單，模擬 stable 每產品 6 個檔案的封裝。離線測試涵蓋 daily 14 版、stable 每產品兩版、保護標籤與上傳失敗時保留舊版。
- [x] 非發佈 CI 完成後，該次執行的 artifact 數量為 0。測試分支只保留四路最新快取，全 repo 用量低於 10 GB。
- [ ] 取得正式切換授權後，再移轉排程與發佈入口。實際發佈時核對遠端檔案雜湊、`Latest` 指向、各產品版本保留及 `pgo-latest` 下載回用結果。

在支援對應指令集的 Windows 主機上，將下列變數設為產品 ZIP 路徑再驗收。

```powershell
.\scripts\Verify-WindowsBuild.ps1 -Target $FfmpegZip -License gpl -Package ffmpeg -Profile full
.\scripts\Verify-WindowsBuild.ps1 -Target $MpvZip -License gpl -Package mpv -Profile full -ExpectCuratedShaders
```

---

## Console 診斷、效能識別與心跳統計 / Console-Only CI Telemetry

所有建置診斷、效能與心跳統計皆**僅直接輸出至 GitHub Actions console（`stdout`），不另存任何額外 artifact 或快取**，暫存追蹤檔皆於階段結束與退出時自動清除：

- **`[runner]`**：核對 Runner CPU 型號、執行緒拓撲、映像版本、根裝置分類 `root` 與檔案系統 `fs`（白名單欄位，交叉檢查 `findmnt` 與 `df`）。
- **`[cleanup]`**：`Free runner disk space` 以最多 2 個 worker 清除工具目錄，分列各路徑耗時與結束碼，再獨立計算 `docker image prune -af` 耗時。
- **`[monitor ...]`**：分階段重置心跳以確保 `interval_avg_cpus` 不橫跨不同 Ninja 階段，並透過 `/proc/self/cgroup`（相容 host systemd cgroup v2 與容器）回報 `peak_ram=`（`memory.peak`）與 `max_rss=`（單一最大 RSS 程序）。
- 工具鏈預設每 90 秒回報一次。Ninja 階段另列完成的輸出項目增量、最長在途編譯與連結秒數，以及相同執行中程序的 CPU 秒數與讀寫位元組增量。只有連續三個區間程序相同、三種進度皆為零才會提醒。指標缺失時顯示 `n/a`，監控不會終止建置。
- `[host-warnings]` 逐檔統計主機 LLVM 產生表格的 `-Wdeprecated-enum-enum-conversion`，每檔保留第一則完整診斷。其他警告、錯誤、PGO、BOLT 和連結紀錄照常輸出。
- **`[build-perf]` / `[compile-stats]`**：每階段牆上時間、平均 CPU、cgroup 限流 / OOM 增量、`memory.peak` / `memory.swap.peak`，以及從 `.ninja_log` 合併重疊區間計算之編譯/連結目標數與最慢目標耗時。
- **`[link-perf]` / `[link-summary]`**：透過獨立子行程測量每次連結（LLVM 主建置 launcher、cross `ld.lld` wrapper）之牆上時間、CPU 秒數與 `max_rss_mib`（略過 CMake/configure probe）。
- **`[toolchain-phase]` / `[toolchain-phases]`**：結束時彙整所有工具鏈階段耗時、峰值記憶體與連結統計；M1+ 另提供 `[terminal-compile]`、`[thinlto-perf]`、`[thinlto-summary]` 與 `[ccache]` delta。

---

## M1 潔淨室建置引擎 / M1 Clean-Room Build Engine

M1 以 [`packages/manifest.json`](./packages/manifest.json)（支援 **方案 A** `channels.nightly` / `channels.stable` 雙軌設定）搭配 [`scripts/manifest_tool.py`](./scripts/manifest_tool.py)、[`scripts/build-engine.sh`](./scripts/build-engine.sh) 與 17 支自寫 MIT 階段腳本（`scripts.d/*.sh`）建置最小可驗證之 GPLv3 **FFmpeg**（`ffmpeg.exe` / `ffprobe.exe` / `ffplay.exe`）與 **Portable mpv**（`mpv.exe` / `mpv.com`）：

```powershell
# PowerShell: 觸發雙架構 M1 建置與 Wine64 驗證 CI（使用已鎖定之 toolchain.lock.json）
gh workflow run m1-build.yml --repo tsai82118/ffmpeg-mpv-clang-build --ref main `
  -f channel=nightly `
  -f archs=both

# PowerShell: 於 Windows 本機驗收 M1 產出壓縮包（維持 PE32+ / GUARD_CF / 零非系統 DLL / GPLv3 檢查）
.\scripts\Verify-WindowsBuild.ps1 -Target ".\ffmpeg-gpl-win64-clang-x86-64-v3-cfg-XXXX.zip" -Package ffmpeg -Profile minimal
.\scripts\Verify-WindowsBuild.ps1 -Target ".\mpv-gpl-win64-clang-x86-64-v3-cfg-XXXX.zip" -Package mpv -Profile minimal
```

---

## 首次啟動工具鏈 CI 與 GHCR 容器影像 / First-Time Toolchain CI

```powershell
# PowerShell: 以預設 latest stable 觸發 3-job 2-stage Host PGO 工具鏈建置
gh workflow run toolchain.yml --repo tsai82118/ffmpeg-mpv-clang-build --ref main `
  -f track_upstream=true `
  -f host_pgo=true `
  -f repackage_only=false `
  -f update_lockfile=true
```

> **重要提醒（首次推送 GHCR）：** 全新 repository 第一次推送 `ghcr.io/tsai82118/ffmpeg-mpv-clang-build/toolchain` 時，GitHub Packages 預設可能為 **Private**；首次 `toolchain.yml` 成功後，請至 **GitHub → Packages → `toolchain` → Package settings → Change visibility → Public** 切換一次，外部 VM / Colab 才可匿名拉取。

### 恢復已公開的工具鏈候選版

若使用鎖檔建置、九個資產已公開且 GHCR 標籤已更新，只有滾動標籤切換中斷，可用 [recover_toolchain.py](scripts/recover_toolchain.py) 完成同一版。保留建置用 Git 提交和候選標籤，在原始儲存庫設定 `GITHUB_REPOSITORY`，下載原版九個檔案至獨立目錄。使用 `--help` 查看必要參數。

1. 預設的 `--action verify` 不寫入遠端。以 CI 記錄的 Release ID、提交、校驗清單雜湊與映像 digest 核對公開下載，從建置當時的輸入鎖檔與 Git 物件產生 `verified-toolchain.lock.json` 預覽。日期標籤及 latest 必須指向同一 digest。
2. 使用相同參數及 `--action promote` 恢復切換。先保留舊版對應標籤，只把 Release 綁到已存在的 Git 標籤，滾動標籤僅允許快轉。可在中斷後重試，無需重編、重新封裝或擴大權限。
3. 確認 `toolchain-latest` 九個檔案均可下載並再次核對 SHA-256，才將預覽套用至 `toolchain.lock.json`。稽核、提交並推送鎖檔後，`--action retire` 會重新核對分支、鎖檔、公開下載及 Release ID，僅淘汰已被取代的舊工具鏈。未推送鎖檔時保留舊版。

### 下載預編譯工具鏈與 Host Clang PGO（Ubuntu 24.04+，`glibc >= 2.39`）

```bash
# 僅下載 x86-64-v3 工具鏈 + Rust + cargo-c + sccache
bash scripts/fetch-toolchain.sh --arch x86-64-v3 --out-dir /opt/toolchain

# 一併下載預訓練 Host Clang IR PGO (.profdata) 與雙架構 sysroot
bash scripts/fetch-toolchain.sh --arch both --with-host-pgo --out-dir /opt/toolchain

# 或直接拉取 GHCR 容器影像
docker pull ghcr.io/tsai82118/ffmpeg-mpv-clang-build/toolchain:latest
```

### 散佈檔案清單（Release Tag: `toolchain-latest`，設為 `--latest=false`）
- `toolchain-host.tar.zst`：Host LLVM/Clang、`lld`、`llvm-ar` 與 MinGW 包裝腳本（`clang_root/`）
- `toolchain-sysroot-x86-64-v3.tar.zst`：`-march=x86-64-v3` MinGW-w64 + `libc++` + `compiler-rt` sysroot（`GUARD_CF`）
- `toolchain-sysroot-x86-64.tar.zst`：基準 `x86-64` MinGW-w64 + `libc++` + `compiler-rt` sysroot（`GUARD_CF`）
- `toolchain-rustup.tar.zst`：Rust stable（`x86_64-pc-windows-gnu`、`x86_64-pc-windows-gnullvm`）、`cargo-c` 與最新穩定版 `sccache`
- `toolchain-host-pgo.tar.zst`：預訓練 Host Clang Stage 1 IR PGO profile（`clang-host-pgo.profdata` + `host-clang-pgo-metadata.json`）
- `toolchain-licenses.tar.zst` & `TOOLCHAIN_LICENSES.md`：完整上游授權全文與 NOTICE（亦內嵌於各壓縮包 `LICENSES-toolchain/`）
- `SHA256SUMS-toolchain.txt` & `toolchain-metadata.json`：校驗雜湊與完整版本清單

---

## 授權邊界 / Licensing Boundaries

- **本倉庫建置腳本與 CI 工作流程**：根目錄 [`LICENSE`](./LICENSE)（**MIT**）。
- **工具鏈散佈（`toolchain-latest` 與 GHCR 容器）**：維持各上游授權（LLVM `Apache-2.0 WITH LLVM-exception`、MinGW-w64 `ZPL-2.1 AND MIT` / Public Domain、Rust `MIT OR Apache-2.0`、`cargo-c` `MIT`、`sccache` `Apache-2.0`、`cppwinrt` `MIT`、`windows-rs` `Apache-2.0`、`mimalloc` `MIT`），**不因本專案散佈而重授權為 MIT 或 GPL-3.0**。
- **二進位發行包（M1+ FFmpeg / mpv）**：固定封裝 [`licenses/GPL-3.0.txt`](./licenses/GPL-3.0.txt) 作為 `LICENSE.txt`（絕不誤封裝根目錄 MIT `LICENSE`），嚴格隔離 `--license gpl` / `--license nonfree`，排除 `libfdk-aac`、`libmpeghdec`、`libnpp`、`decklink`、`libndi-newtek`、`GPL-2.0-only`、`SSPL`、`AGPL`、`CC-NC` 與 `UNLICENSED`。
- **mpv 精選 25 支 GLSL 著色器**：依 GNU GPLv3 §5 視為執行期獨立載入之聚合資源，保留上游 `MIT` / `BSD-2-Clause` / `LGPL-3.0-or-later` 授權，且預設 `portable_config/mpv.conf` 不掛載 `glsl-shaders=`。

---

## 本機離線測試 / Local Verification

```powershell
# Windows PowerShell
python.exe .\tests\test_offline.py
```

```bash
# Linux / WSL2
python3 tests/test_offline.py
```
