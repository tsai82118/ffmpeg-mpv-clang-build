# M3 Windows 播放器與 libvpx 局部驗收

兩個架構的播放器概念驗證已通過。下列測試分開使用兩套輸入，沒有混用靜態庫，也沒有重新編譯 FFmpeg 或發佈產品。

## Windows 播放器

在隔離目錄沿用各架構原有的 stable PGO FFmpeg 靜態庫、標頭、pkg-config、授權及對應的舊工具鏈。FFmpeg 上游提交為 `74e4393595cf2b5857f0da925c4e0dd74ea306e5`，mpv 為 `b0841e8c4d156b8403dc1876c4cbd9011eb583f3`。此次僅新增播放器所需依賴、重建 mpv 及 libmpv。相容性測試 ZIP 以 `LOCAL-TEST.txt` 及 `verification_complete=false` 標記，不能通過正式發佈關卡。

| 驗收項目 | x86-64-v3 | x86-64 |
|---|---|---|
| mpv 與同版 FFmpeg 視訊／音訊解碼器名稱逐項比對 | 303／228，差集為空 | 303／228，差集為空 |
| Windows 合成 H.264／AAC 短片 | VO 與 AO 均有輸出 | VO 與 AO 均有輸出 |
| Wine 和原生 Windows 腳本 | MuJS、Lua 條件設定通過 | MuJS、Lua 條件設定通過 |
| 用隨包標頭與匯入庫編譯的客戶端 | libmpv API 2.6 初始化通過 | libmpv API 2.6 初始化通過 |
| PE、GUARD_CF、SHA-256、SDK、GPL 與著色器 | 通過 | 通過 |

兩包各列出 63 個編譯功能。相較舊專案的 Windows 播放器功能清單，新增 SDL2 音訊和視訊，另附 libmpv DLL、匯入庫及 C 標頭。保留正式最佳化設定，未開 debug。現有 Vulkan Shim 無法連結直接顯示所需的 `vkCreateDisplayPlaneSurfaceKHR`，因此沒有強制宣告 `vk-khr-display`。Win32 視窗 Vulkan 輸出已實測。解碼器註冊核對不涵蓋每種格式的實際檔案、光碟或各廠牌硬體解碼。

### 腳本與圖形輸出

上游 [auto_profiles.lua](https://github.com/mpv-player/mpv/blob/b0841e8c4d156b8403dc1876c4cbd9011eb583f3/player/lua/auto_profiles.lua#L196-L207) 在預設 auto 模式且無條件設定時結束。[command.c](https://github.com/mpv-player/mpv/blob/b0841e8c4d156b8403dc1876c4cbd9011eb583f3/player/command.c#L234-L240) 清除已離開客戶端的掛鉤時記錄詳細訊息。兩架構均在詳細模式重現四筆移除訊息，一般模式、強制載入或加入有效條件時均為零。測試條件將音量屬性設為 37，Lua 在載入後讀回 37。測試使用 null 輸出，沒有改動使用者設定。

AMD Radeon 內顯以隱藏視窗播放 320×180 合成短片，每次三幀。兩架構均確認 gpu-next 輸出、掛鉤註冊、無 shader 編譯錯誤及正常結束。D3D11 的內顯、寫實、動畫、高階組合依序註冊 5、23、29、16 個掛鉤，Vulkan 的高階組合也註冊 16 個。掛鉤數不代表每一幀執行的 pass 數。ArtCNN 首次 D3D11 測試超過 50 秒等待上限，延長等待後完成。這些結果只驗證相容性，不代表能即時播放。

預設保持 shader 關閉。內顯建議先試 CfL Lite 加 CAS，神經網路組合留給效能充足的 GPU。兩包各保留 25 個 GLSL、25 筆 SPDX 資料和 15 份授權文字。快捷鍵與完整來源見[使用指南](../packages/README-MPV-SHADERS.txt)。

## 新版 M0 的 libvpx

[失敗的四路 CI](https://github.com/tsai82118/ffmpeg-mpv-clang-build/actions/runs/52803308033) 鎖定 libvpx `6df3ec34557879fff673706f4a1d9fbd0f3a6f0e`。CI 只列出編譯目標。本機以鎖定映像 `sha256:9b9402627fe629bc898100839f35546a9bd11822a5fc5564a5b8da557faaa2d0` 重現編譯命令與前處理結果。兩個目標的 sysroot 都有 errno.h，但原先 SRWLOCK 分支保留未展開的 EBUSY。僅在需要且尚未引入時加入該標頭。

| 靜態庫位元組數 | x86-64-v3 | x86-64 |
|---|---:|---:|
| ThinLTO | 7,221,378 | 7,084,434 |
| ThinLTO 加 PGO 插樁 | 9,892,228 | 9,758,344 |

四次局部建置均保留 `-O3 -mguard=cf -flto=thin`、相應的 `-march`、`HAVE_PTHREAD_H=0`、`CONFIG_MULTITHREAD=1`。兩份插樁 IR 都有 worker 計數器。容器 oom 與 oom_kill 均為零。這項檢查未產生或回用新產品 profile。
