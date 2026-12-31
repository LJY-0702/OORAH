> 歷史入口快照：現行工作前依根目錄 01／02／03。

# BASTION 衛星影片資料集工具

## Windows 實驗室研究 alpha

[下載 Windows x64 ZIP](https://github.com/LJY-0702/BASTION/releases/download/v0.1.0-alpha.1/BASTION-Windows-x64-alpha.zip)

1. 下載並完整解壓 ZIP。私人 repo 需先登入有存取權的 GitHub 帳戶。
2. 雙擊 `Start-BASTION.cmd`。第一次需連網下載固定版本 FFmpeg（核對雜湊）；缺少合適的 Microsoft C++ 執行階段時會開啟已驗證微軟簽章的官方安裝程式，可能需要管理員確認。
3. 在解壓資料夾開啟終端機，執行：

```powershell
.\BastionSim.exe --scenario .\Simulation\scenarios\occlusion-reappearance-alpha.json --output .\datasets\occlusion
```

不需安裝 Unreal Editor、MCP 或系統 Python。Windows x64，需能運行 Unreal D3D12；解壓與首次設定請預留至少 4 GB，生成資料另需磁碟空間。首次設定後可不下載，真正第二台／離線驗收尚未完成。

## 目前已完成

五情境：旋轉、相似物交錯、部分遮擋、完全遮擋再出現、離開視野再進入。開發機七支影片、2100 幀，10 秒／30 FPS／1024² 通過資料一致性驗收。輸出 RGB、可見 mask、逐幀物理／相機真值、MP4 與 manifest。必要載入或編碼失敗不能標成功。

## 限制與來源

此為研究 alpha，非正式完成版。RGB 陰影／抗鋸齒停用、地球雲層／海洋與曝光簡化，不能宣稱等同真實太空摄影或校準感測器。未簽章的入口可能受實驗室 Windows 政策限制；受管理電腦請由管理員按當地政策處理。

ESA Hipparcos 資料保留 **CC BY-NC 3.0 IGO／非商業** 限制；NASA、Kenney、Epic、glTFRuntime、Python／天文套件 credit 與原文 notices 隨包附帶。FFmpeg 從原作者直接下載，不包含在這份 ZIP。

詳細：[操作與包裝](../PORTABLE_BUNDLE.md)、[資料驗收](../LOCAL_ALPHA.md)、[畫質缺口](../RENDERING_LIMITS.md)、[來源 credit](../../SOURCE_CREDITS.md)。
