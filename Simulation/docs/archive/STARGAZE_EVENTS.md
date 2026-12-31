> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# 50低軌衛星／10未知物的入鏡事件錄影

更新：2026-10-14。Current module: **Decide**。本輪完成：合成LEO星座、10個獨立軌道／速度、50視角共用時間監看、實際入鏡確認後才存片。剩下sensor calibration、image-only detector、長時間與即時GUI之後迭代。下一步：查看本輪事件影片；不要把近距screen-flyby診斷當成這個軌道場景。

## 唯一操作入口

在BASTION根目錄執行：

```powershell
.\Simulation\tools\Start-ConstellationEvents.ps1
```

預設`scenarios/stargaze-inspired-50-10.json`，10秒、30FPS、1024²。每次新建output，不覆寫既有資料。`-Pilot`只錄第一個事件的最多60幀，仍監看整個50衛星世界；不是最終50視角模式。預設不帶Pilot，會處理所有候選視角事件，不把satellite-01硬編碼為唯一可錄影者。

## project-validated：本輪結果

| 項目 | 實際結果 |
|---|---|
| 共同世界 | 300個snapshot，每個都有50衛星與10未知物；只推進一次 |
| 星座 | 5個軌道面，每面10衛星；550km、53°合成Walker-like配置 |
| 衛星速度 | 7585.088535m/s，由軌道狀態決定 |
| 未知物 | 10組不同半長軸／偏心率／軌道面／相位，10種不同軌道速度 |
| 相機監看與存片 | 15,000相機幀檢查；1個事件視角存片，49個無事件視角不存MP4 |

影片：`outputs/stargaze-50-10-events/events/satellite-01-event-001/rendered/satellite-01/preview.mp4`。世界幀17–272，共256幀，8.533秒。首次實際檢出世界幀23（t=0.766667s）才啟動encoder；保留先前6幀作0.2秒pre-roll。10個未知物ID10001–10010都曾被實際mask／亮度確認，不是只有JSON裡宣稱存在。

[完整驗收](../validation/stargaze-50-10-events.json)：RK4與解析Kepler軌道的位置差最大`3.63e-8m`，能量相對誤差`8.94e-15`，50衛星高度保持550km。這是目前二體模型的數值一致性，不等於含J2／拖曳的真实星曆精度。

[無事件控制](../validation/stargaze-no-event-control.json)：對satellite-02實際渲染兩幀，目標未檢出；encoder未建立、MP4數量0。新舊1／3觀測者scenario仍通過contract驗證。

Runtime：`dist/runtime-constellation-events/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe`，SHA256 `f44167b32b36c95eba208cb74c80af55ef28d9626071a1d5e2c8f9af7d8367e8`。相容cached Cook的SkipCook開發build；不是第二台／portable release驗收。

## source-supported／inference：參考方式

[Starlink官方Stargaze文件](https://docs.space-safety.starlink.com/docs/tutorial-basics/stargaze/)的Overview說明利用衛星star trackers光學觀測附近物體。本文採用「在軌衛星相機→物體過境→觀測事件」工作方式；不使用其帳戶API、不宣稱複製其感測器、檢測演算法或真实Starlink星曆。

550km、53°、5×10配置、30°FOV、相機向外radial pointing以及未知物交會時刻都是**synthetic assumptions**，不是官方硬體參數。未知物近地點約552–553.35km，偏心率0.001–0.0154，遠地點約566–770km，速度由各自軌道推得；十個目標的軌道定義在`scenarios/stargaze-orbital-elements.json`。

`tools/build_stargaze_scene.py`只從軌道基底、半長軸、偏心率與相位生成r/v，不從相機pixel或screen offset生成位置。這個可重現例子刻意安排軌道交會，讓10秒能看到事件；不是隨機真實碎片族群的偵測覆蓋率。原NASA Landsat／metre-scale Bennu-shaped模型保留，星座並非真实Starlink 3D模型；來源法線、既有Earthshine與Sun shadows不重做。

## 機制與限制

1. 以同一二體／torque-free worker推進全部60個物體，輸出共用WorldState。
2. 對每個snapshot核對50個相機的pinhole FOV、保守目標bounds及Earth遮擋，投影直徑至少2px才列候選。
3. 候選區間合併成episode，以同一已記錄world snapshots在Unreal持續回放；每個事件只有一次scene初始化，其他49衛星實體也從同一snapshot定位，camera host自身不畫進相機。
4. target-ID mask中至少1個pixel的maxRGB>8才建立encoder；先前candidate frame可作pre-roll，重疊目標共用一段影片。沒有檢出就不產生MP4。
5. 同步保存lossless RGB、instance mask、JSONL真值／annotation／detection与world↔clip幀對照；錄影結束後核對解碼幀數與時間。

這是**batch event workflow**：共用世界真值先監看，候選事件再順序持續渲染。不是50個Unreal世界，不是50路GPU即時直播，也不是不使用真值的image-based detector。trigger使用oracle ID mask＋未校準LDR亮度門檻；PSF、未解析光點、光子噪聲、檢出SNR、Sun/Earth keep-out與軌道估計仍未驗收。

星位正確，但本片採catalogue brightness gain20以便看星位；manifest明示`training_eligible=false`。本輪驗的是軌道與觸發流程，不把展示曝光當已校準訓練感測器。相機朝外看星空，因此不是把整個50衛星星座散放在影片裡；在軌道尺度與相機尺度分開看。

## 檔案在哪、時間如何讀

| 路徑（相對本輪output） | 內容 |
|---|---|
| `worldstate.jsonl`、`scenario.json`、`id-map.json` | 全50衛星／10目標真值，完整300幀；可重建軌道與mask ID |
| `camera-monitor.jsonl`、`event-plan.json`、`manifest.json` | 每幀50視角候選、事件範圍、實際存片清單與未存片視角 |
| `events/<satellite-event>/rendered/<satellite>/preview.mp4` | 只有實際檢出的事件影片 |
| `events/<satellite-event>/rendered/<satellite>/frames/...` | RGB與instance PNG；R通道1–10對应10001–10010，背景／已知fleet為0 |
| `events/<satellite-event>/annotations.jsonl`、`detections.jsonl`、`capture-links.jsonl` | 世界幀／世界timestamp、檢出亮度pixel數、clip幀與檔案對照 |

MP4的presentation時間從0開始；world timestamp從共同epoch開始。例如clip幀0對应world幀17／t=.566667s。每個replay scene保存`world_frame_index/world_timestamp_s/world_snapshot_id`，native mailbox的local frame/time另列；不能把clip0誤當世界重新起跑。

metadata明示`encoded_during_event_replay=true`、`encoded_during_world_run=false`。world只推進一次，各視角使用同一份source state；event clip不自行重新跑另一条軌道。

## 復驗

```powershell
& .\Simulation\.setup-cache\python313-embed\python.exe -B .\Simulation\tools\verify_constellation_events.py `
  --output .\Simulation\outputs\stargaze-50-10-events `
  --elements .\Simulation\scenarios\stargaze-orbital-elements.json `
  --report .\Simulation\docs\validation\stargaze-50-10-events.json
```

Earth海面反光、城市夜光與可控雲已記入[現行清單](CURRENT_WORK.md)並按使用者要求延期。自由視角／小地圖、材質／sensor與長時間後續迭代，不擋本輪有限功能。
