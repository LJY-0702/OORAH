> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# BASTION roadmap

Current module: Decide. Already complete: M01–M20 / Checkpoint D local functional alpha. Missing: M21–M24 portable deployment/release evidence. Next action: M21 portable entry and dependency packaging.

**後續執行順序以 [NEXT_MILESTONES.md](NEXT_MILESTONES.md) 為準：M01–M24 完成原初版，M25 為後續迭代。M18–M20 的操作與證據見 [LOCAL_ALPHA.md](LOCAL_ALPHA.md)；完整初版仍需移機與第二台 Windows 驗收。**

## 中長期目標

先做出可迭代的衛星影片資料集生成工具：輸入場景設定，輸出同步影像、實例遮罩、逐影格真值、預覽影片與可追溯 manifest。發行版目標為 Windows 離線執行，不需要 Editor 或系統 Python。

## 四項必要架構規則

| 規則（project requirement） | 實作邊界 | 未來驗收方式 |
|---|---|---|
| 核心精簡 | RunCoordinator 只調度；各模組封裝實作 | 核心只依賴穩定介面 |
| 模型獨立套件 | manifest、GLB、物理參數等由模型套件提供 | 新增套件與場景引用，核心零修改 |
| 場景配置獨立 | 模型定義與位置、初始狀態、時間、相機設定分離 | 同一模型供不同場景重用 |
| 失敗可定位 | 錯誤含 package ID、設定位置、原因及批次狀態 | 必要模型缺失批次必為 failed；服務可繼續接受有效批次 |

## 五個階段

1. **開發基礎**：Editor 編譯、MCP 保存與獨立程序讀取。UE/MCP 通過；動力學與影片依賴仍有缺口。
2. **發行版可行性**：靜態打包程式新增外部 GLB、RGB/可見遮罩已通過；動力學部署及第二台離線搬移仍待驗收。
3. **資料契約與真值**：版本化 schema、套件驗證、動力學及座標誤差界線。
4. **初版工具**：五種可重現情境，對齊 PNG、mask、JSONL、MP4；必要模型失敗不能標成功。
5. **可攜式發行**：第二台相容 Windows 離線驗收，版本與依賴通知完整。

## Decision record

**Source-supported:** 原先選擇記錄在 [ADR-0001](ADR-0001-platform-and-runtime.md)，MCP 來源在 [研究紀錄](research-unreal-mcp-startup.md)。

**Project-validated:** 已完成 [UE/MCP 基礎驗證](../validation/phase1-foundation.json) 與 [靜態 Shipping proof](../validation/runtime-proof.json)。模型／場景分離、打包後新增套件、逐像素遮擋、必要模型失敗、後續批次繼續與退出碼均通過。影片序列、動力學與真實天體精度尚未完成。

給定真值的 [三影格回放](SEQUENCE_REPLAY.md) 亦已通過；輸出有順序的 RGB／mask／truth JSONL／序列 manifest。連續動力學、影片編碼與真實天體精度仍未完成。

**Inference:** 先驗證打包後外部模型載入與遮罩，可提早發現編輯器功能帶入發行版的限制。

**Recommended next action:** M01–M13 已交付；下一小階段 M14–M15 補齊地球／星空與可辨識模型。第一段物理影片見 [PHYSICAL_RENDER.md](PHYSICAL_RENDER.md)；原物理門檻保持並已通過。關閉 SAC 後原生依賴與 Editor 載入恢復；[ADR-0002](ADR-0002-dynamics-worker.md) 的已驗證 worker 繼續使用。
