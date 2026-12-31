> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# P3 本輪畫面修正、對照與限制

後續更新：direct Sun target self-shadow已加入，最新入口仍是`Start-QualityPreview.ps1`，結果、runtime與限制見 [自遮擋驗收](P3_SELF_SHADOW_RESULTS.md)。下方保留77c090b無陰影版本的歷史比較，不代表最新模式仍無direct Sun陰影。

更新：2026-10-14（Asia/Taipei）。Current module: **Challenge**。本輪已完成：來源法線／core PBR恢復、有限地球圓盤反照、海面顯示曲線、真實星位顯示及兩支300幀同步影片。缺少：完整self-shadow、實測BRDF／相機光度驗收。下一步：固定pose的self-shadow與material reference，不再盲目開Lumen。

## 新入口與實際成果

在repo root執行（兩種皆保留RGB／mask／truth）：

```powershell
# 太陽相對星光亮度；未校準的近似相機／Earthshine
.\Simulation\tools\Start-QualityPreview.ps1

# 星位展示：星點增亮，manifest明示training_eligible=false
.\Simulation\tools\Start-QualityPreview.ps1 -CatalogueDisplay
```

新的 runtime 是 `dist/runtime-p3-earthshine/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe`，SHA256 `b0a062f2262b1d1c49482cef1209a3d60f6584c887c2a006154021cec3720db6`。舊 M2X、P2 v3、main與 `Start-PersistentWorld.ps1` 原預設保留。新helper不會fallback到舊runtime。乾淨環境應正常Cook；本輪使用已保留相容Cook資料的SkipCook開發打包，不宣稱是新的portable release。

**Project-validated：**兩個run都是1024²、30FPS、10秒、300幀：

| 影片／資料夾 | 用途 | 本機耗時 |
| --- | --- | --- |
| [p3-earthshine-300](../../outputs/p3-earthshine-300/rendered/observer-1/preview.mp4) | 保留太陽相對V-band星亮度；明示sensor_calibrated=false，可作近似合成研究，不能自称实测相机 | 100.735秒 |
| [p3-catalogue-300](../../outputs/p3-catalogue-300/rendered/observer-1/preview.mp4) | 相同星位／state、提升星點亮度，供世界查看；不作感測器／訓練預設 | 98.827秒 |

每支run的 annotations、worldstate、celestial、global-navigation、capture-links均保留；一般RGB與顯示版camera/target truth相同、300 masks相同，且与原P2 masks逐像素相同。影片在模擬結束前開始編碼，世界／capture／render targets仍只初始化一次。[完整結果](../validation/p3-render.json)包含source/runtime hash與同步驗收。

## 排錯回饋迴路与結果

**Project-validated：**`tools/probe_render_appearance.py`用真實live runtime重播固定pose兩次，輸出不假裝physical trajectory。baseline命令可復現原海面顯示失敗（必須指定新output）：

```powershell
.\Simulation\.setup-cache\python313-embed\python.exe -B Simulation/tools/probe_render_appearance.py `
  --runtime Simulation/dist/runtime-persistent-solar-v3/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe `
  --scene Simulation/outputs/p2-persistent-m2x-300-v3/rendered/observer-1/queue/000000.json `
  --output Simulation/outputs/p3-baseline-new-probe --require-readable-ocean
```

此門檻是該固定視角兩個海面patch的B≥32，雲patch不clipped；**顯示驗收，不是測量真實光度**。不以整張nonblack就算修好。

| 控制變數 | 結果／支持範圍 |
| --- | --- |
| 同pose重播 | mask逐像素相同、target mean RGB相差約0.02；有dither/AA細微像素變化，不能要求RGB bitwise deterministic，也未重現整顆模型載入pop |
| 只關大氣 | 海面兩點B從14/19到16/21，仍未達32。大氣不是這個海面暗部的主要原因；不因此否定夜側／sphere transmittance在其他情境的作用 |
| 第100幀只恢復原NORMAL | nearblack target fraction從39.220%降到約30.95%，mask不變 |
| 再恢復source core PBR | 同幀約22.16%，mask不變；沒有NASA textures可恢復，原來源images=0 |
| 同PBR／曝光，加入Earthshine | 第100幀nearblack fraction=0，原Earth背景patch不變；僅照target的lighting channel1，不給Earth／sky自照明 |
| 色調與曝光單項對照 | FilmToe .25以及0各自改善暗部但單獨未達海面門檻；最後FilmToe0、EVbias2.5海面RGB=[9,20,34]/[14,23,37]，cloud=[208,208,208]/[180,182,181]，通過顯示門檻；不宣稱光度校準 |

**Project-validated：**已知+Z glTF normal平面，在runtime看向camera的面上，direct Sun正入射mean約219.77，反向入射約0.10；兩者visible mask都1936 pixels。證明光向與法線控制可區分正確暗面／missing geometry。當前300幀target nearblack最大值從39.220%降到0（nearblack定義為RGB max≤4），不代表宇宙任何姿態都不應黑。

首幀／第100／尾幀RGB已人工檢視；全300mask與truth同步機械驗證；不把只有pilot、build成功或mask相同當成外觀驗收。

## 已實作的方法與來源

**source-supported：**[NASA asset audit](research-p3-asset-fidelity.md)與[glTF 2.0 material/normal規範](https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html)。source NORMAL用baked transform逆轉置／normalize，反向faces的normal亦反向；保留corePBR與UV、glTF省略baseColor的白色default。寫入前後float32 positions最大差=0。[asset report](../validation/p3-asset-preservation.json)、[nonuniform scale math](../validation/p3-math.json)。舊converter預設不變，新package opt-in；Earth恢復原WGS84 vertex normals與同一NASA historical mosaic。

**source-supported：**[NASA Earth Fact Sheet](https://nssdc.gsfc.nasa.gov/planetary/factsheet/earthfact.html)，2024-11-15、Bulk parameters：mean radius6371km、Bond albedo0.294。**inference／實作近似：**把全球平均Bond albedo當常數grey Lambert reflectance，不能與geometric albedo0.434混用，也非各表面BRDF。對observer可見Earth disk做8×8方向quadrature：

```text
patch radiance relative to Sun = rho/pi * max(0, surface_normal·to_sun)
directional weight = radiance * patch solid angle
target irradiance = sum(weight * max(0, target_normal·to_patch))
```

64 lights的方向來自有限地球圓盤，各patch的Sun方向與Earth／camera採同一時刻，均為白光近似。近距目標使用camera-local field；只用UE lighting channel1照目標，不讓Earth或stars收到自己的反照，不以Lumen遠距trace處理數百公里Earth。shadow未校驗；數值quadrature收斂不能当真实Earthshine精度。實際[數值檢查](../validation/p3-math.json)對8×8與64×64參考，在Earth-facing/full illumination情境relative irradiance差約0.02294%，night hemisphere=0，旋轉對稱成立。

**source-supported：**[相機／星空研究](research-p3-camera-stars.md)、[NASA Where are the stars?](https://science.nasa.gov/blogs/earth-matters/2011/09/28/where-are-the-stars/)支持日照Earth短曝光通常無可見星。**inference／決定：**保留science-like solar-relative V-band白光近似，另提供schematic gain20顯示；它不替換ESA Hipparcos observer-aware GCRS方向，也不加入HDRI／random stars。

**Project-validated：**顯示版首／中／尾幀，在x>450的无遮挡空間、星距≥8px、contrast≥20的孤立亮星，用相同時刻GCRS方向与K外參投影，再量實際PNG centroid。每個抽查幀超過50個星點且max error<1px，詳見[p3-render.json](../validation/p3-render.json)。混合／暗星不符合孤立測量前提；準確位置不代表PSF/flux/spectral calibration。两profile的direction arrays逐元素相同，顯示版 `training_eligible=false`／`catalogue_display_only=true`。

## 尚未完成的P3範圍與再次遇到時的處理

NASA模型原roughness0為illustrative ideal mirror，不是實測panel／MLI BRDF；glTFRuntime未支持`specularColorFactor`，保留JSON不能假裝GPU支持。Earth仍以historical RGB影像作PBR color，缺ocean glint、独立cloud BRDF與完整大氣光度；self-shadow、exposure shutter integration、sensor noise／PSF未驗收。整體只是本輪bounded改善，**P3總完成線仍未通過**。

frame先檢查mask有無，再固定pose／light／material做單變數；不要開Lumen或升曝光直到看起來亮就算物理修好。要求real camera時須有校準來源與holdout參照；不要把boosted star display混入training。失敗／停止條件與所有既有問題集中在[FAILURE_PLAYBOOK.md](FAILURE_PLAYBOOK.md)。

新runtime保留clock／required-model拒絕：[p3-live-failures.json](../validation/p3-live-failures.json)；新增反照／tone越界參數另有[p3-invalid-light-inputs.json](../validation/p3-invalid-light-inputs.json)。第一次編譯因destructor loop `Light`遮蔽member而失败，已改`EarthLight`並完成Editor／Shipping build；不是引擎capability缺失。
