# M3 產品端 PGO

使用 Full Windows build。手動指定 channel 為 stable、nightly 或 both，預設 publish=false。測試分支的 [verify-full] 提交會以 stable 強制訓練並驗收。force_pgo_retrain 只控制重訓。手動 pgo_mode=off 僅做 ThinLTO 驗證，不能發布。

## 讀取與失效

| 來源 | 接受條件 | 保留 |
| --- | --- | --- |
| pgo-latest | nightly，未滿七天。只允許 FFmpeg、mpv 各自向前至多 32 個 commit，GitHub compare 必須確認原 SHA 為共同祖先 | 當前及前一代 |
| pgo-stable | stable，無時間期限。版本組合和來源必須一致 | current 與 previous 是同一索引下的具名版本，previous 即邏輯上的 stable-1 |

從 FFmpeg n9.1 開始，第一次沒有 previous。同一 FFmpeg 版號重訓或更新 mpv 不會擠掉上一個 FFmpeg 版本。切換版本時僅保留上一個真實支援組合。回用上一版本時使用對應版本的建置來源與鎖檔。兩個頻道不互相借用，未來時間戳一律拒絕。

CI 與 [WSL](wsl-nonfree.md) 都由 profile_store.py 一次取得索引，使用同一代前綴下載兩份 profdata、metadata、revisions 和 SHA256SUMS。逐檔比對索引雜湊，再核對兩架構、大小、來源、GPL 合成訓練、鎖定映像、目標列表、工作負載與建置配方摘要、ThinLTO 匯入參數、zlib-ng 供應者及 64 bytes 自動初始化策略。可信根為本專案的 GitHub Release。索引本身沒有獨立簽章。

單一請求最多嘗試三次，404 直接視為缺失。CI 自動模式在下載失敗、資料過期、損毀或不相容時，使用當輪固定來源重訓兩架構。回用前以鎖定的 llvm-profdata 查驗 IR 格式，損毀則當輪重訓。若舊資料觸發下列高風險失配，雙架構最多重訓一次。新訓練失敗會停止。WSL 不訓練，也不回傳本機 nonfree 資料。

## 驗收及寫入邊界

每個頻道只解析一次來源。訓練 runner 只交接各自的 profdata、架構描述和 revisions。配對成功後，另外兩個 runner 取回同一份候選資料，驗證完整性及編譯參數，執行完整 GPL 建置、Wine 及 ZIP 檢查。Windows runner 先比對 ZIP SHA-256，再檢查 PE、套件及 shader。FFmpeg 要解出七段正確文字，mpv 要在相同 TS 加入黑色影像後選取第 100 頁，在字幕時段比對同一幀的原始影像和字幕合成影像。此測試不衡量 GPU 速度。工作流結束會清理當輪交接，artifact 最長一天。原始計數檔和插樁產品不交接。

只有本倉預設 main 排程或明確 publish=true 的 main 手動執行可發布。排程只處理 nightly。測試分支及外部 PR 沒有發布路徑。訓練和建置僅有讀取權限，清理工作獨立使用 actions:write。正式部署前建議在 GitHub 設定只允許 main 的發布 environment。測試分支不變更倉庫設定。

產品驗收和產品發布成功後，獨立的 PGO job 重新驗證同輪來源、builder、run、架構與 SHA。main 工作流以 concurrency 序列化。候選檔名含版本和唯一 run stamp，逐檔上傳，不覆寫在用檔案。複核 GitHub digest 和匿名實際下載後，只更新一次 Release body 的 JSON 索引。舊 reader 沿用原先的檔名前綴，不會拼接兩代。確認新索引及檔案後才刪除超出保留範圍的已知舊代。中斷時可能留下未被索引的候選檔，讀者會忽略它們。重試使用新的 run，已發布或較舊的 run 不得取代現有版本。此機制依賴正式寫入者遵守同一併發群組，不能防止外部人工同時改寫 Release。

## 失配判定與計數證據

Clang IR PGO 在單函式控制流程改變時只提供該函式最多被丟棄的計數，缺乏按架構和套件計算失配率的可靠分母。CI 紀錄套件、架構、訊息數、未知上限數、最大單一上限和函式例子。單一上限達 100,000 時先保守視為可能影響熱路徑，只在舊資料試用成功後觸發成對重訓。這是初始決策值，不代表真的丟失這麼多執行次數。低於門檻或未提供數值的單函式警告僅紀錄。編譯、連結、容器及 OOM 的非零退出碼一律保留；實際建置失敗不以警告抵銷。新訓練不會再次循環重訓。

在鎖定的 Linux 映像執行 bash tests/pgo-driver.sh 可核對兩架構跨庫連結與實際 Clang 診斷。非插樁的 Windows 連結只補 profile runtime，編譯探測不產生正式訓練資料。僅合併隔離資料夾中的 step 計數。Rust、組語及 zlib-ng 的執行期 ISA 分派保留各自的建置設定。

22 項工作負載保留 10-bit x265 和 realtime VP9，新增短 8-bit x265、good VP9、MP3 及靜態 WebP。第 9 項使用鎖定映像內的 DejaVu Sans，查驗 Bitstream Vera 授權、字形和 libass 實際選字，不散布字型。第 11 項同時解 AAC、Opus、FLAC 和四種視訊。第 11、18 項明確使用 libdav1d。

訓練以 llvm-nm 對應目標靜態庫的定義與物件，再核對 llvm-profdata 的非零區塊計數。metadata 保存新增目標、x265、vpx 的逐步證據、合併後的樣本和各步秒數。libplacebo 只要求合併後有實際 pl_ 計數，歷史資料只見色彩與 HDR 輔助函式，沒有 GPU 渲染主路徑的證據。編譯參數紀錄只能證明送入編譯器的選項，不代表每個函式都曾執行。
