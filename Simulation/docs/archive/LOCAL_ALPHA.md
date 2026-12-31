> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# M18–M20：本機功能 alpha

Current module: Decide. Already complete: Checkpoint D／M18–M20 本機功能 alpha。Missing: M21–M24 可移機發行與第二台 Windows 證據。Next action: M21 整理獨立執行包入口與依賴。

## 執行

```powershell
& Simulation/tools/Generate-AlphaSuite.ps1 -Output Simulation/outputs/my-alpha -TimeoutSeconds 1800
```

輸出路徑必須尚未存在。現有開發環境使用已打包 Unreal Shipping、附帶 Python、FFmpeg 與 Pillow；尚未交付 M21–M24 的可移機發行包。缺少遮罩解碼依賴時執行 `Simulation/tools/Setup-MaskDecoder.ps1`。

| 情境 | 觀測者 | 必要結果 |
|---|---:|---|
| rotation-alpha | 3 | 同一真值與時間戳，旋轉姿態改變 |
| crossing-alpha | 1 | 兩個物體影像交錯，世界 ID 穩定 |
| partial-occlusion-alpha | 1 | 可見像素下降但持續非零 |
| occlusion-reappearance-alpha | 1 | 至少連續 10 幀不可見，再出現仍為原 ID |
| fov-return-alpha | 1 | 觀測者實際旋轉使目標離開視野，再進入仍為原 ID |

各情境 10 秒、30 FPS、1024²，每視角 300 幀；合計 2100 個觀測影格。逐幀 PNG、實例遮罩、JSONL 真值／標註、MP4、來源 notices 與 manifest 同批保存。部分／完全遮擋使用既有原創 CC0 方塊；它也是具有獨立 ID 的物體。場景是合成初始條件，不是命名天體的實際軌道。

## 證據界線

**Source-supported:** 沿用 `SOURCE_CREDITS.md` 的 NASA 模型／地球影像、ESA Hipparcos、DE440s、Astropy、Epic、glTFRuntime 來源。Pillow 僅解碼 PNG；精確版本、雜湊與原文條款保存在依賴 lock／notices。

**Inference:** `visibility_reason_basis=frustum_and_mask_inference` 表示「包圍盒在視錐內但可見遮罩為零」推論遮擋；不等於精確的完整未遮擋輪廓。跨視野包圍盒的模糊情況保留 unknown。距離、速度、姿態與物體存在是模擬真值，不能據此宣稱受訓模型已能估計它們。

**Project-validated:** `validation/alpha-failures.json` 記錄缺模型、壞 JSON、缺編碼器、編碼失敗、注入缺幀，以及既有輸出保護；失敗批次不標成功，後續有效批次繼續。完整影格一致性以生成後的 `validation/local-alpha.json` 為準。

## 本輪效能與修正

20 幀完全遮擋 pilot 的每視角 replay 從 107.549 秒降為 33.82 秒；可見像素、框與真值逐筆一致。使用容量 16 的靜態 mesh 快取及 Pillow 原生 PNG 解碼，沒有快取物體姿態。快取檢查檔案大小／修改時間，場景資產在單次批次中視為固定。

首次完整批次在第 97 幀失敗：等待 RGB 擷取時，弱引用的 label 材質被引擎回收。改成跨擷取期間的強引用，重新編譯 77.74 秒；保留舊失敗批次，另建 `local-alpha-m18-m20-v2`。

## 已完成驗收（2026-10-13）

**Project-validated:** 新批次五情境全部 completed，七支 MP4／2100 觀測影格通過 `verify_alpha_suite.py`。成功批次耗時 2912.725 秒（48 分 33 秒）。執行檔 SHA-256 `3f8fc5581d3e2bf26ed8c06303fededdc9490adf82facd9d11c4b5ee8f107de0`；完整結果見 `validation/local-alpha.json`。

部分遮擋可見像素 2931→1378，全程非零；完全遮擋連續 33 幀不可見後同 ID 再出現；視野離開連續 247 幀不可見後同 ID 返回。已查看完全遮擋中段／再出現及視野返回的實際 RGB。三視角共享世界真值；各視角時間、物體 ID、mask、標註與可解碼影片幀数一致。

資料存於 `Simulation/outputs/local-alpha-m18-m20-v2`，大型輸出依既有規則未加入 Git；實作、來源、操作與驗收報告加入 Git。移機、第二台 Windows 與正式發布仍是 M21–M24；相機光度／地球材質校準留在後續迭代。
