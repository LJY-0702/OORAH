> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# M21 本機開發執行包

Current module: Decide. Already complete: 單一入口與本機依賴組裝實作。Missing: 搬移／離線執行證據、正式再散布依賴材料。Next action: M22 在含空白路徑的新位置執行小樣本。

## 使用

在 `Simulation/dist/local-alpha-portable` 開啟終端機：

```powershell
.\BastionSim.exe --scenario .\Simulation\scenarios\occlusion-reappearance-alpha.json --output .\datasets\occlusion
```

預設 timeout 為每觀測者 1800 秒；`--observer observer-1` 可限制觀測者，省略則全部生成。輸出路徑必須尚未存在。完整 300 幀單觀測者在本機先前量測約 7 分鐘，此包的搬移速度尚未量測。

## 結構與界線

原創 Windows launcher 從自身位置找到附帶 Python，直接啟動 `adapter/portable_entry.py`，不經 shell。Python 入口從包內 `portable-tools.json` 找 Unreal Shipping 與 FFmpeg；相對場景／輸出路徑依使用者目前工作目錄解析。保留既有物理／渲染／輸出模組，不新增另一套核心。

附帶 Unreal、Python、fastjsonschema、Pillow、天文依賴、模型、環境資料、版本 lock 与 notices。使用者於 2026-10-13 明確選擇首次啟動可連網；GitHub alpha ZIP 不包含 FFmpeg binary，`--setup` 從原作者下載固定 ZIP，核對 ZIP／exe SHA-256，保留其 license。設定完成後生成流程可不下載；真正離線實跑仍待 M22／M23。

同日使用者明確授權：缺少／版本不足的 Microsoft C++ central runtime 可從微軟直接下載、驗證有效 Microsoft 簽章後開啟安裝程式。正常 UAC 由使用者／管理員處理；取消或需要重開機時不標為 setup_completed。這不是安裝 Unreal Editor 或系統 Python。

建置工具在 `tools/Build-PortableBundle.ps1`；`-OnlineEncoder` 排除 FFmpeg，建立新的輸出目录，拒絕覆盖既有包。`bundle-manifest.json` 記錄檔案大小與 SHA-256。

**Source-supported:** 來源、API 使用與條款見 `SOURCE_CREDITS.md` 和各 lock／notices；沿用 ESA Hipparcos 的非商業限制。

**Inference:** 從自身位置解析依賴是可移機的必要實作，不能據此斷言已通過另一位置、離線或第二台 Windows。目前複製附帶 Python 的完整已安裝環境；進一步裁減應由實際需要決定，避免刪除必要資料。

**Project-validated:** 本輪只記錄本機組裝與入口編譯；沒有執行搬移／离線／第二台驗收。M18–M20 的完整資料驗收仍來自先前開發路徑。

此為研究 alpha，第二台電腦未驗收，M24 正式初版尚未完成。GitHub 版本採上游直接下載 FFmpeg，沒有在 BASTION Release 再散布該 binary；若以後要求首次啟動也完全離線，需另完成編碼器來源／建置再散布材料。原本包含 FFmpeg 的本機開發包仍保留 `redistribution_ready=false`。

畫質狀態見 `RENDERING_LIMITS.md`：RGB 陰影和抗鋸齒停用、地球貼圖／海洋／雲層簡化、感測器光度未校準。本機包保留目前設定。
