# Windows GPL full 功能與驗收

本頁涵蓋 stable 與 nightly 共用的 full 配方。兩個頻道各自鎖定 FFmpeg、mpv 與 libplacebo。測試時用相同頻道、FFmpeg commit、架構和授權比對成品，另記錄工具鏈 digest、來源收據與執行檔 SHA-256。跨版本的差異僅作調查線索。

| 範圍 | 實作與驗收 |
|---|---|
| M2d-1 共用依賴 | DVDread、DVDnav、UDF、Blu-ray、Rubber Band、OpenAL、libva 在 FFmpeg 前建置。Fontconfig、LCMS2、XML2、CUVID、Media Foundation 與 Win32 VA-API 由 configure 及功能清單核對。OpenAL 靜態連結包含 COM 和 GUID，檢查擷取裝置註冊即可，無須開啟麥克風。 |
| M2d-2 影像 | WebP 靜態與動畫、Theora、Xvid、AVS2 編解碼、AVS3 解碼、ASTC 編解碼。Theora 採 C 路徑，避開 Win64 首幀崩潰。ASTC 分別使用 SSE2 和 AVX2。 |
| M2d-3 傳輸與壓縮 | SRT、SFTP、BZip2、LZMA。libssh 的內部 sha1_init 單獨改名以避免 ZeroMQ 靜態符號衝突。 |
| M2d-4 音訊 | AMR-NB/WB、GSM、OpenMPT、ModPlug、GME、BS2B、MySOFA。sofalizer 的實際處理另需相容的 SOFA 檔。 |
| M2d-5 網路與其他格式 | Snappy 支援 Hap。check-curl.c 直接連結目標靜態庫，驗證 HTTP(S)、HTTP/2、HTTP/3、OpenSSL、PSL、SSPI、IDN、zlib、Brotli 與 Zstd。另檢查 Windows 原生 CA 設定。此離線測試不連線至外部伺服器。 |
| M2d-6 來源與授權 | manifest 記錄來源、版本、授權及依賴。build-options.sh 收集原文，bundle_licenses.py 和 verify_build.py 核對必要聲明。另保留 GPLv3、SDK 及著色器驗證。 |
| M2d-7 成品 | Wine 讀取 10 組 FFmpeg 清單及 buildconf。full_build.py 核對兩架構及 mpv 的音訊、視訊解碼器清單。Windows 可另外對受信任的本專案 ZIP 執行下列驗收。 |

## 109 項對照與 ZVBI 局部驗收

先前 stable n9.1 的 x86-64-v3 完整建置有 106 項直接對應啟用的 CONFIG 欄位。新增 ZVBI 後預期為 107 項，仍待完整產品確認。另兩項如下。

* Zstd 由 curl 使用。FFmpeg 沒有對應的直接 configure 開關。
* TLS 採 OpenSSL，curl 使用 Windows 原生 CA。FFmpeg 的 Schannel 後端保持停用。

### DVB Teletext 字幕

GPL full 限用 [ZVBI 0.2.47 原始封存](https://deb.debian.org/debian/pool/main/z/zvbi/zvbi_0.2.47.orig.tar.gz) 的裁剪版。以該封存的 COPYING.md 和各檔案聲明為準。專案通則 GPL-2+ 允許後續版本，src 通則為 LGPL-2+。另列的 DVB 標頭與 strptime 為 LGPL-2.1+，ure 為 MIT，videodev2k.h 為 GPL-2+ 或 BSD-3-Clause。packet-830 與 pdc 的四個檔案另限 GPL-2，禁止納入本套 GPLv3 產品。

* 77-zvbi.sh 驗證封存收據。zvbi_subset.py 僅在臨時解包樹內依已審核雜湊裁剪，移除上述四檔及連帶引用，重建 libzvbi.h，再執行 autoreconf。保留一般頁面、網路識別及 VPS CNI。此私用靜態庫不提供 PDC 排程、8/30 本地時間事件或完整上游 SDK。
* CI 核對建置清單、來源、產生標頭、43 個封存物件及其編譯依賴、定義和未定義符號。只安裝 libzvbi.a、libzvbi.h 和 zvbi-0.2.pc。套件內 LICENSES/third-party 保留 zvbi-COPYING.md 及 zvbi-NOTICE-teletext.json。依 revisions.json 的上游 URL、SHA-256 與建置 commit 可重現修改。MIT 僅適用於自研腳本，上游授權保持不變。
* 本機兩架構以 n9.1 精簡 FFmpeg 通過靜態連結、CONFIG_LIBZVBI、CONFIG_LIBZVBI_TELETEXT_DECODER 及 libzvbi_teletextdec 註冊檢查。Wine 和 Windows 原生均將自製 MPEG-TS 中交替的第 100、101 頁解出七段指定文字與時間碼。此測試涵蓋 DVB Teletext 文字字幕，不涵蓋廣播接收設備或全部語系。

### Vulkan 與 SPIR-V

FFmpeg 可在找不到合適 GLSL 編譯器時仍然啟用 Vulkan。為防止漏掉編碼器與濾鏡，shaderc 階段使用固定 DEPS 的 glslang 原始碼，限制 Linux 主機編譯最多兩個工作，並將 SPIR-V 標頭安裝到目標 prefix。FFmpeg 明確指定主機工具。驗收檢查三個 Vulkan 編碼器與十九個濾鏡，實際運作仍取決於驅動。

## Windows 本機操作

使用已驗證來源、外部 SHA-256 和授權的 ZIP。下列 inventory 命令會執行封裝內的 FFmpeg。內部雜湊可檢查一致性，不能單獨證明來源可信。

```powershell
python scripts/ffmpeg_inventory.py previous.zip before.json
python scripts/ffmpeg_inventory.py candidate.zip after.json --against before.json --require-suite
python scripts/remux_smoke.py .\unpacked --suite
python scripts/remux_smoke.py .\unpacked --long-path
```

請讓 unpacked 直接包含同一份 ZIP 的 ffmpeg.exe、ffprobe.exe。對每個架構單獨執行。比對器會保留 buildconf 和各組增減清單，來源或架構不符、缺少必要功能或既有註冊消失均會令嚴格檢查失敗。執行裝置清單不代表驅動可用。硬體加速、實體光碟、外部伺服器與個別濾鏡素材需分開驗收。

短片使用本機合成訊號，涵蓋 HLS/AAC 封包數、VP9 時間戳、FLV 內 HEVC、WebVTT、章節與 Unicode。長路徑獨立執行，保留實際路徑長度和錯誤。沒有引入 yt-dlp fork 的發行檔或歷史修補。測試不評量速度。

## 已知限制

* 在 n9.1 的 libxavs2 以預設 B 幀寫入短 AVS2 位元流時，曾出現非單調 DTS 訊息，即使程序回傳 0。案例使用 `-bf 0` 並檢查 libdavs2 解出的 8 幀。未變更產品預設，也未證實預設 B 幀的時間戳正確。上游介面另有 FrameRate 參數棄用提示。
* 本機 Windows 曾間歇出現長路徑 Invalid argument，或 FFmpeg 可讀取輸出但 Python 未見該檔案。測試保留主機檔案可見性、影格數與 WebP 位元內容檢查，長路徑結果請以各次紀錄為準。
