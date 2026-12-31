> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# P3 線性 HDR 診斷與相對光照驗收

2026-10-14。Current module: **Decide**。已完成：相對光強、入射角、曝光獨立、HDR高亮與影像方向測試；實際Landsat世界的可選診斷通道通過。缺少：實測材質反射資料／相機光譜與光度校準。Next action：取得一個有來源的材質參考，使用本工具做小範圍對照，而不是用PNG碼值擬合BRDF。

## source-supported

Installed UE5.8.3 primary code：`Engine/Source/Runtime/Engine/Classes/Engine/EngineTypes.h:536` 宣告 `SCS_SceneColorHDR` 的RGB為SceneColor，alpha是inverse opacity；`Renderer/Private/SceneCaptureRendering.cpp:152–155` 選擇ColorAndOpacity來源。本實作忽略alpha，不把opacity當第四個radiance通道。

Installed glTFRuntime `Source/glTFRuntime/Private/glTFRuntimeParserMaterials.cpp:264–275,816` 讀取 `KHR_materials_specular.specularFactor` 並傳入材質scalar。原創灰平面specularFactor0／metallic0／roughness0，用來隔離此引擎的相對diffuse response；不是衛星材質量測。

Project `Config/DefaultEngine.ini:12` 關閉`r.UsePreExposure`。診斷相機使用RGBA16f、SceneColorHDR、不經postprocessing／AA；readback用RCM_MinMax、LinearToGamma=false。透過PNG對照與曝光實驗驗證，不從設定名称自動推論完成。

## project-validated

同一個256²灰平面，相機固定；每case捕捉兩個相同狀態。中心16×16px ROI、全部六case mask相同，重複ROI差值0。[完整報告](../validation/p3-linear-reference.json)。

| Case | 線性HDR平均 | 相對baseline | 預期 | PNG平均碼值 |
|---|---:|---:|---:|---:|
| Sun5、0°、EV2 | 0.801758 | 1 | 1 | 219.621 |
| Sun10 | 1.603516 | 2.000000 | 2 | 237.328 |
| 入射角60° | 0.401489 | 0.500761 | cos60°=0.5 | 192.874 |
| EV6 | 0.801758 | 1.000000 | 1 | 255 |
| Sun0 | 0 | 0 | 0 | 0.113 |
| Sun100 | 16.031250 | 19.995128 | 20 | 255 |

預先設定的容許差為`2% * max(expected ratio,1)`。高亮>1保留成功；Sun20倍的ratio誤差約0.0244%，含RGBA16f量化。PNG的非線性、截頂及暗部dither不能當linear radiance。紅／藍上下參考另驗PFM endian、channel、row orientation：上RGB[1,0,0]、下[0,0,1]，與PNG的dominant channel一致。

[实际世界回歸](../validation/p3-linear-world.json)：同一首幀Landsat／Earth／Moon／Sun／stars，診斷開／關各兩個frozen snapshots。所有mask與上一輪首幀完全相同、HDR值皆finite、最大1.554688；target HDR平均約0.3749，PNG target平均差0。HDR模式三個capture／RT，預設兩個；預設無PFM檔。這不是新的物理trajectory或新的300幀品質驗收；上一輪已驗證的影片與預設quality runtime維持使用。

Runtime：`dist/runtime-p3-linear-hdr/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe`，SHA256 `f68817c8c1433b11391083fadd0bf6ae3fc67033806e0129a654d8a716a6abd2`。相容cached Cook的SkipCook開發build，不宣稱新portable release。

[Native拒絕測試](../validation/p3-linear-rejections.json)：字串`"true"`與數字1都以`invalid_scenario`明確拒絕，0幀輸出；首幀HDRtrue、次幀false以`live_topology_changed`拒絕，僅先前有效的1幀完成。三case退出碼皆2。UE的bool getter會轉型，故parser先做JSON type check。

## 格式與執行

Native replay內部`render_profile.diagnostic_linear_hdr=true`才啟用；defaultfalse，切換flag需要新persistent session。這不是已新增的v1 scenario contract欄位，也不是訓練預設。

`frames/000000/scene_linear_000000.pfm`：PFM RGB float32、little endian、底列先寫、scale=-1；來源是GPU RGBA16f，因此包成float32不會增加源精度。alpha不輸出；非finite讀回明確失敗，不把NaN資料宣稱有效。1024²每幀約12MiB，故目前只用小樣本診斷；一般影片不額外增加這些檔案。

```powershell
& .\Simulation\.setup-cache\python313-embed\python.exe -B .\Simulation\tools\verify_hdr_response.py `
  --runtime .\Simulation\dist\runtime-p3-linear-hdr\Windows\BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe `
  --output .\Simulation\outputs\new-linear-reference `
  --report .\Simulation\docs\validation\new-linear-reference.json
```

使用新output目錄，工具不覆寫既有資料。已有結果可不帶`--runtime`重驗：`--output Simulation/outputs/p3-linear-reference-final --report ...`。PFM reader是`tools.verify_hdr_response.read_pfm`，讀回array為top-to-bottom H×W×3，與PNG／mask對齊。reference報告保存實際runtime SHA256；啟用診斷不會把之前的影片替換成新training資料。

## inference／採用範圍

採用此通道做相對線性測試與材質診斷。輸出單位仍是relative engine scene values，未驗證W·m⁻²·sr⁻¹、光譜、camera throughput／PSF／exposure integration或真實衛星BRDF。Lambert相對曲線通過不代表所有金屬、太陽能板、Earth／雲／海面都已物理校準，也沒有重新接受先前失敗的Lumen。一般訓練RGB、instance R通道mask和JSONL真值格式都不變；HDR診斷不應被當額外ground truth。
