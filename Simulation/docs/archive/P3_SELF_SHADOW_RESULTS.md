> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# P3 太陽直射自遮擋驗收

後續量測工具：[可選線性HDR診斷](P3_LINEAR_HDR_RESULTS.md)已加入，用於相對光強／材質對照。下方LDR roughness測試仍只是分布形狀；新增通道並未把NASA材質變成實測BRDF。

更新：2026-10-14。Current module: **Challenge**。完成線：已知遮擋幾何的陰影位置／移動、實際 RHI 能力、Landsat 同步影片回歸。仍缺：實測材質 BRDF、地球反照遮擋與感測器光度校準。下一步：取得有來源的太陽能板／MLI 材質量測，先做小型線性光度對照。

## source-supported：採用的引擎機制

精確 installed UE5.8.3 API、predicate 和 glTFRuntime 幾何路徑見 [primary-code evidence](research-p3-self-shadow.md)。太陽使用 `SetCastShadows(true)` 與 explicit `ECastRayTracedShadow::Enabled`，RGB SceneCapture `bUseRayTracingIfEnabled=true`。光追模式 CSM distance/cascades 都為0、contact shadow0、VSM關閉、GI/reflection仍為None。標籤clone、Earth/Moon/star/Sun背景不參與光追／投射陰影。所有 target components 都可彼此遮擋，不使用限制跨component陰影的 `bSelfShadowOnly`。

## project-validated：獨立預測幾何

原創灰平面：camera原點看+X，receiver x=10m，blocker x=8m，Sun ray方向(+X,+Y,0)。投射中心應在receiver y=2m，256px/60° FOV下u=172.34。兩個量測ROI都由instance ID確認屬於receiver。

| 模式 | 預測陰影區亮度 | 未遮擋區亮度 | 比值 | mask |
|---|---:|---:|---:|---|
| 原runtime、陰影關閉 | 208.255 | 205.161 | 1.01508 | baseline |
| CSM control | 0.09375 | 205.391 | 0.000456 | 與baseline完全相同 |
| Ray-traced Sun | 0.09375 | 205.385 | 0.000456 | 與baseline完全相同 |
| blocker移至y=-2m | 原陰影区208.552 | 另一個未遮擋ROI208.464 | 1.00042 | blocker投影隨位置改變 |

這個 on/off/moved 實驗證明幾何遮擋有效；不是從CVar值推論畫面有RTX。量測是FinalColorLDR碼值，不是照度、BRDF、線性radiance或光度精度驗收。移動case改用u145的clear ROI，因為原u80 ROI被移動的blocker直接遮住。

## project-validated：runtime與輸出

Runtime：`dist/runtime-p3-self-shadow/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe`，SHA256 `0feb25ebc89a22b68c94f7096883155d40bfcb7b1575aba73ce9995bb686f047`。使用既有相容Cook資料SkipCook開發打包；乾淨環境需正常Cook，不是portable-release驗收。

實際首幀native manifest：D3D12、ray tracing enabled/support/shaders/inline皆true、RGB capture ray tracing=true、Sun enum2(Enabled)、CSM0、contact0。能力欄位在scene初始化時記於`frames/000000/manifest.json`；後續snapshot維持相同shadow mode，切換mode會被live topology guard拒絕。

一般星光profile：[300幀影片](../../outputs/p3-self-shadow-300/rendered/observer-1/preview.mp4)，1024²／30FPS／10秒，生成99.084秒。星位展示profile另保留gain20與training_eligible=false。兩者都用同一shared-clock世界、每幀RGB／instance mask／annotations／worldstate；RGB影像改善不能以刪除mask或真值換取。

回歸報告：[science](../validation/p3-self-shadow-science.json)、[catalogue](../validation/p3-self-shadow-catalogue.json)。mask為RGB PNG的R通道ID，背景0／target1；不是白色可視化mask，訓練讀R通道即可。每幀資產保留可核對真值、lossless labels與debug；mp4是preview，不替代training images。

Science run：300個mask／camera／truth全部與上一輪P3完全相同；最大nearblack target比例0.23896%，是本輪有陰影後的量測，不套用「所有target pixels必須亮」這種不物理的完成線。首／中／末幀確認有完整模型與daylit Earth。

Catalogue run生成100.573秒，300 mask／camera／truth亦全部與上一輪同profile相同；首／中／末幀分別207／207／206個isolated可見星點，最大位置誤差0.46303px。只涵蓋已宣告的明亮、分離、未遮擋星點，並非所有星體的光度驗收。

## project-validated：材質參數參考

[Core-PBR reference](../validation/p3-material-reference.json)：同一17,956pixel灰金屬平面、法線／camera／Sun，僅roughness0→1。半峰值以上像素557→17,956，peak255→159，mask相同；確認GLB材質roughness實際改變GPU反射分布。低exposure首試roughness1落在LDR量化底，故固定兩者Sun5／EV2做顯示對照。平滑case峰值clipped，僅作分布形狀檢查，不能擬合線性BRDF或推導能量守恆。不是NASA衛星材料量測、也沒有改NASA模型roughness去冒充物理校準。

## 重現

```powershell
.\Simulation\tools\Start-QualityPreview.ps1
.\Simulation\tools\Start-QualityPreview.ps1 -CatalogueDisplay
& .\Simulation\.setup-cache\python313-embed\python.exe -B .\Simulation\tools\build_shadow_fixture.py
```

fixture輸出`.cache/p3-shadow-fixture-repro/{none,shadowmap_sun,raytraced_sun}.json`，用`probe_render_appearance.py --runtime ... --scene ... --output ...`啟動，再用`verify_target_shadows.py --baseline ... --candidate ... --moved ... --report ...`比較。驗收工具檢查預測ROI及ID，不以主觀截圖代替。

## inference／限制

保留NASA來源core PBR參數並不能把illustration asset變成實測衛星材料。NASA GLB的理想roughness0與未支援extension必須繼續明示，不能為畫面好看就冒稱量測值。地球反照64個方向樣本、Moon仍不投射陰影；此輪僅direct Sun target self-shadow。Sun默认角直徑採UE directional light預設，尚未依每幀星曆距離更新。一般profile仍是未校準近似合成；catalogue profile只供看星位。Full P3與T1 exporter仍未宣告完成。
