> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Development quickstart

**2026-10-13 prerequisite:** run `Simulation/tools/Check-WindowsRuntime.ps1` before long native dependency work, and follow [Windows block diagnosis](WINDOWS_BLOCKS.md). The user switched SAC off; dependency imports and the current project/glTFRuntime Editor classes now load successfully. `Verify-WindowsEditor.ps1` provides the read-only native class gate. Confirmed 3077 rejection should stop identical rebuild/install attempts.

**2026-10-12 limitation:** the new project Editor DLL compiles but its load is blocked by Code Integrity Event 3077 (GetLastError 4551). Earlier MCP persistence evidence remains historical. The Shipping static RGB/mask proof passes; see [RUNTIME_PROOF.md](RUNTIME_PROOF.md). Do not assume rebuilding makes Editor launch usable.

## 已驗證環境

Windows 11、UE 5.8.3 build 58210709、Visual Studio Build Tools 2026、SDK 10.0.26100、.NET Framework 4.8 Developer Pack、PowerShell 7、Git LFS。詳見 [ENVIRONMENT.md](ENVIRONMENT.md)。克隆後執行 `git lfs pull`。

從 repo 根目錄執行：

1. **編譯 Editor target**（本機增量編譯約 7 秒；首次全編譯另計）：

   ```powershell
   .\Simulation\tools\Build-UnrealEditor.ps1
   ```

2. **開啟專案**：`Simulation/BastionSim/BastionSim.uproject`。若 Windows 要求選擇應用程式，以 `C:\Program Files\Epic Games\UE_5.8\Engine\Binaries\Win64\UnrealEditor.exe` 開啟該專案。

3. **啟動 MCP**：在 Unreal console 輸入 `ModelContextProtocol.StartServer`，保持 Editor 開啟。端點為 `http://127.0.0.1:8000/mcp`；瀏覽器地址列無法驗證 MCP handshake。

4. **驗證保存與磁碟讀取**（本機約 30 秒）：

   ```powershell
   .\Simulation\tools\Verify-UnrealFoundation.ps1
   ```

   建立或更新專案自有的 `/Game/Validation/MPC_BastionFoundationValidation`，保存 metadata，再啟動隱藏的 UE Python commandlet 讀回。只接受 exit code 0 且報告 passed。結果位於 `Simulation/BastionSim/Saved/Logs/McpFoundation/<run-id>/report.json`。每次重跑更新測試標記及 asset hash。

5. **查看資產**：Unreal Content Browser → Content → Validation → `MPC_BastionFoundationValidation`。它是空的 Material Parameter Collection，只有驗證標記；不會在 3D 場景顯示衛星。

## Protocol client and limits

`Invoke-UnrealMcp.ps1` 初始化 session、送 initialized notification、執行 request，最後 DELETE session。處理目前 UE 的 JSON response，尚未實作一般 SSE client。需要本機 socket 權限；Codex sandbox 可能阻擋 localhost。

編譯腳本可設定 `-EngineDir`，驗證腳本可設定 `-EditorCmd` 與 `-ProjectDir`。commandlet 使用引擎內建 Python。首次 commandlet 因 GameFeatureData AssetManager rule 缺失而 exit 1；`Config/DefaultGame.ini` 已加入引擎建議規則。較新 MSVC 與缺少 VS SDK 的警告仍存在，Editor 編譯成功。

**Project-validated:** 本機編譯與磁碟讀回通過。[驗證摘要](../validation/phase1-foundation.json)。

**Source-supported:** MCP 見 [來源紀錄](research-unreal-mcp-startup.md)。GameFeatureData 規則來自本機 UE 5.8.3 `Engine/Plugins/Runtime/GameFeatures/Source/GameFeaturesEditor/Private/GameFeaturesEditorModule.cpp` 的 `AddDefaultGameDataRule`。

**Inference:** 這是開發保存驗證；尚未證明 Shipping、GLB 載入、渲染或資料集輸出。Basilisk Code Integrity 阻擋與 FFmpeg 缺口仍待處理。
