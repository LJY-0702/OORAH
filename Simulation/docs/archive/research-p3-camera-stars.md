> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# P3：相機曝光、星點與外太空照明的採用界線

日期：2026-10-14。Current module：Decide。Missing：P3 實際影像的材質／曝光／光照對照驗收。Next action：固定同一 frame、相機與 geometry，輸出 direct-light baseline 和單一變因的診斷對照。

## 問題與最小決策

**inference：** 先讓物體正背面幾何、法線、材質及光源一致，再增加相機效果。星位正確、星點能渲染、日照場景肉眼可見，以及 calibrated sensor output 是四個不同門檻。P3 不應為「畫面像太空」加入任意明亮銀河 HDRI，或把所有陰影抬亮成無方向的 ambient fill。

**inference：** 原生 UE raster direct lighting、確實能影響本 capture 的陰影／反射路徑、固定曝光及 image-based postprocess 可以先組成可驗證 preview。Bloom、lens flare 與 noise 不需要先把 renderer 改成 RTX；RTX／Lumen 解光傳輸與遮擋的一部分，不替相機選正確曝光、補模型缺面或指定天文條件。

## Evidence cards：一手來源與條件

| Source-supported claim | 精確來源／版本與位置 | 適用限制 |
|---|---|---|
| 地球日照短曝光影像通常不記錄星；長曝光／大 aperture 更容易記星 | [NASA, Where are the stars?](https://science.nasa.gov/blogs/earth-matters/2011/09/28/where-are-the-stars/)，2011-09-28；Juno science team 與 ISS Crew Earth Observations Team 回答 | 不等於星不存在，也不等於所有 Earth+stars 圖都錯；取決於 camera/settings |
| 軌道夜晚能拍星、Milky Way 與 Earth airglow | [NASA, Stargazing from the ISS](https://science.nasa.gov/earth/earth-observatory/stargazing-from-the-iss-88026/)，2016-05-16；References & Resources：ISS044-E-45215，2015-08-09、Nikon D4、28 mm | 公開圖經 crop／contrast enhancement、lens artifact removal，不能反向當未處理 raw sensor calibration |
| 空間實驗用 direct Sun 與 Earth albedo 兩種照明；HIL 對比／飽和／glow 是跨域難點 | [SPEED+ PDF](../../../article/Speed+.pdf)，p3 On Realism；p4 Table 2／§4；p6 Figs5–6 | Sun lamp 1357 W/m²、albedo lightbox 14 W/(m² sr) 是設施設計條件，不是 UE intensity 數值。radiometric 與 photometric 單位不同 |
| SPEED-UE-Cube 使用 DirectionalLight＋Earth/Moon/stars actors、SkyAtmosphere；相機有 blur／grain／chromatic aberration／vignette | [SPEED-UE-Cube PDF](../../../article/SPEED-UE-CUBE.pdf)，p3–5 Dataset Generation／Actors／Camera Effects | 這是可借用 integration 方法，不是本專案已完成 photometric accuracy 的證据 |
| 該 UE dataset 缺 Earth albedo，使部分姿态 underlit，故限制 Earth–camera–Sun 與 camera–Sun angles | 同上 PDF p5–6 Training Dataset Pose Labels；60°／75° 規則，作者明稱 ad hoc | 不能把資料集的采樣排除規則當物理世界法則；BASTION 要保留陰影、eclipse、負樣本的任務價值 |

| Source-supported claim | 精確來源／版本與位置 | 適用限制 |
|---|---|---|
| Manual exposure 可固定，Apply Physical Camera Exposure 決定 aperture／shutter／ISO 是否生效；tonemapper 前 brightness 受 exposure 乘法影響 | [Epic Auto Exposure](https://dev.epicgames.com/documentation/en-us/unreal-engine/auto-exposure-in-unreal-engine)，UE 5.8；Manual Algorithm、Pre-Exposure、Manual Settings | pre-exposure／SceneCapture view state 必須在实际 capture 检查；配置 enum 不是生效證明。local exposure 是額外 spatial processing |
| UE DirectionalLight 使用 lux；SkyLight 等使用 cd/m² 的尺度 | [Epic Physical Lighting Units](https://dev.epicgames.com/documentation/en-us/unreal-engine/using-physical-lighting-units-in-unreal-engine)，UE 5.8；Lighting Units for Light Intensities | W/m² 不能直接轉 lux，須有光譜與 photopic weighting；sensor QE 也不是 photopic response |
| Bloom 是多尺度 Gaussian blur／convolution 類影像效果，效果不一定完全物理準確 | [Epic Bloom](https://dev.epicgames.com/documentation/en-us/unreal-engine/bloom-in-unreal-engine)，UE 5.8；開頭 Gaussian implementation、Convolution Bloom | 能增加 apparent brightness，不會產生缺失幾何、法線或真正 bounced light |
| Lens flare 與 vignette 是 image-based effects，GI 另為獨立選项 | [Epic Post Process Effects](https://dev.epicgames.com/documentation/unreal-engine/post-process-effects-in-unreal-engine)，UE 5.8；Lens Flare、Image Effects: Vignette、Global Illumination | 不把 image-based 效果當光線追蹤。標準 postprocess／自訂 image shader 均需與 mask pass 隔離 |
| Earth 確實向空間反射 shortwave sunlight，平均 albedo 約 0.30；熱 longwave emission 是另一量 | [NASA Measuring Earth's Albedo](https://science.nasa.gov/earth/earth-observatory/measuring-earths-albedo-84499/)，2014-10-21；Article 中 CERES 與平均 albedo 段，頁更新 2026-01-31 | 全球平均不是每個 surface patch、每個 wavelength、每個 viewing direction 的 BRDF。不可把 thermal IR 當可見相機均勻亮光 |
| Lumen 有 software/hardware paths，surface cache／thin surfaces／large-world 范围限制 | [Epic Lumen Technical Details](https://dev.epicgames.com/documentation/en-us/unreal-engine/lumen-technical-details-in-unreal-engine)，UE 5.8；Surface Cache、Software RT limitations、Large Worlds／Far Field | 未覆蓋 cache 會影響 bounce／reflection；one-sided thin features 有表示問題；software scene 通常 200 m 可提高至 800 m，hardware far field 預設 1 km，不涵蓋完整 orbit-to-Earth 尺度 |

**source-supported：** [URSO 作者项目頁](https://pedropro.github.io/project/urso/)（2019-05-31；Context／Results）證實 UE4 renderer 用來產生軌道 spacecraft imagery，連到作者論文與 code。**unknown：** 本輪未完整審核其 simulator release／资产授權／camera 實作；不把網頁「photorealistic」聲稱當校準證明，也不在本輪引入 URSO 的模型或影像。

## Model：正確星位為何可能呈現黑色

**inference：** 成像順序應明示為：catalogue＋epoch＋observer navigation → apparent directions → 投影與 Earth／目標遮擋 → 星點通量及 PSF → exposure／response／noise → tone mapping／quantization。現在天文方向接近一致，不表示後面 radiometry 正確。

**inference：** 對同一固定 source，曝光從 1/1000 s 增至 1/10 s，曝光時間增加 100 倍；在线性未飽和感測條件，收集的信號也增加 100 倍。亮 Earth／satellite 可能因此飽和，而暗星從 quantization/noise 下被看見。此數字只示範機制，不是目前 demo camera 的設置或真實 sensor 推估。

**inference：** 星視覺通常是 optical point spread，不能把 1 px 幾何圓盤當真实恒星角直徑。以星等 `m` 指定相對總通量 `F ∝ 10^(-0.4m)`，改 PSF 寬度時須保持積分通量；直接增大星點又維持 peak brightness 會額外增加能量。PSF、pixel phase、downsample、曝光與 local background 決定 peak detectability；僅看 uint8 RGB 是否非零會混淆實際 absence 與量化不可見。

## Project-validated：目前有甚麼證據

**project-validated（static inspection，不是本輪新 render）：** [environment.py](../../adapter/environment.py) 使用 Hipparcos observer-aware apparent GCRS directions；demo [persistent-m2x-demo.json](../../scenarios/persistent-m2x-demo.json) 的 `star_display` 是 gain 1、radius_px 1、relative_solar_v，sun_reference_intensity 5；`illumination` 為 sun_intensity 5、exposure_bias_ev 2。數值是現有 display profile，不應改名成 calibrated physical sensor profile。

**project-validated（已有報告）：** [surface-visibility.json](../validation/surface-visibility.json) 記錄 5,017 catalog stars、402 camera stars／primitives；最小至最大非零 material input 約 `1.05e-7` 至 `1.31e-5`。同 geometry/material 對照 `daylight_ev=2` 與診斷 `high_ev=20` 能看見星峰，star directions 保持原值。這支持「輸入有星、曝光可使星可見」，不證明感測器光譜／noise 校準，也不代表應將高曝光套在所有訓練幀。

**project-validated（已有報告）：** [astrometry.json](../validation/astrometry.json) 的 Astropy／Skyfield sampled transform 最大差約 `0.00049035 arcsec`；兩者共用 catalog／ephemeris，是 implementation check，非 independent absolute sky truth。光照渲染仍另驗收。

**project-validated（static inspection）：** [RenderAdapter.cpp](../../BastionSim/Source/BastionSim/Runtime/RenderAdapter.cpp) persistent RGB 使用 Manual exposure，physical-camera exposure false，GI／reflections None；mask 禁用 AA、postprocessing、exposure、tonemapper、bloom、atmosphere/fog。現有 [environment.py](../../adapter/environment.py) 也明示 local eclipse attenuation 未實作。不要因加一個 Lumen console flag 就宣稱 RTX／自陰影／Earth albedo 完成。

## Decide：兩種 camera profile 與一個診斷路徑

| profile（建議規格，尚未全實作） | 行為 | 驗收／適用 |
|---|---|---|
| scientific-camera | 同一 source illumination，明示固定 exposure、sensor transfer、spectral band／noise／PSF／bit depth；未校準欄位設 `calibration_status=uncalibrated`，不填虛構精度 | 可看不見星，甚至 target underlit；保留 absence/visibility reason。若做 auto exposure，須記錄 controller state、曝光沿 sequence 的因果更新 |
| visualization | 相同精確方向／遮擋／geometry，可獨立 star display gain／spot size 或 contrast enhancement；輸出別名、flag 與參數清楚顯示 | 便於看世界及檢查星位；明示 `training_eligible=false` 作建議預設，不能混為 raw scientific-camera training |
| diagnostic-only | 固定 world／camera／material，掃 exposure／gain 或暫時 normal-debug，輸出 before-tonemap/HDR 和 readable previews | 找有星但量化為黑、錯法線、缺面、shadow、tonemap 問題；不納入大規模 production split |

**inference：** 若日照 Earth 與暗星必須在一張 readable preview 同時看清，可採明示 display enhancement，不能宣稱單次未處理曝光真實結果。不能讓高曝光 diagnostic 的成功回頭覆蓋 scientific profile 的曝光紀錄。若實際業務要求 HDR camera，需另行建曝光融合與動態／registration 模型，並記錄每個曝光。

## 直接光、地球反照與 Lumen 的實作優先序

**inference：** 太陽 direct light 必須用同時間 ephemeris direction，local target eclipse 可從幾何遮擋計算；satellite front/back 與自陰影由合格模型及實際可用 shadow path 處理。幾何存在但 `n·light ≤ 0`、material dark、光在 horizon 下，都是合理暗面；薄片根本沒有 back triangles 或 wrong winding 是不同錯誤，不能用 ambient fill 掩蓋。

**inference：** 日照 Earth 是有方向、有 apparent angular extent 的 reflected-light source。最小可追溯 P3 approximation 可以是 Earth-visible sunlit-patch 的 Lambertian numerical integration，或有明示 phase/solid-angle 權重的 environment lighting；global mean albedo 0.30 只作 first-order assumption。驗收從 Earth disabled/phase/altitude/normal 的控制實驗開始，並保留名為 approximation 的 manifest，不稱 calibrated Earth BRDF。均勻 SkyLight 或固定背光方向若僅為 readable preview，應標 `visualization_fill`，不能叫 Earth albedo truth。

**inference：** 不能期待 Lumen 在 Earth 與衛星數百公里距离自動補正反照，也不能用 arbitrary HDRI sky 為 surface reflection 提供不存在的地面／棚燈。若未來用 derived sky/environment map，必須由同一 astronomy＋Earth illumination model 生成，綁定 observer position／time／方向／radiance 與 validity 範圍。Runtime 需隔離 mask label-copy geometry 的 GI、shadow、reflection 影響，show-only list 本身不是全部 pass 的隔離證明。

**inference：** Global shader／postprocess 可處理 exposure、tone mapping、PSF／noise／glare，屬於 image formation 路徑；優先使用 UE native API 或明確版本的 material/shader，不需要複製整套引擎。這不能取代物理 source illumination，也不能由 RGB enhancement 改 mask IDs。對 main renderer 的 configuration 与实际 rendered output 分別記錄，避免只見設定值而錯報功能生效。

## Challenge：最便宜的 discriminating checks

| 預先定義的控制 | 預期與失败解讀 | 建議 artifact |
|---|---|---|
| 同 pose unlit normal／geometry control，再旋轉 sun direction | 無光也缺 back silhouette → geometry／winding；unlit 有面、direct 下暗且隨 light 合理變化 → lighting/material 問題 | RGB＋mask＋normal-debug contact sheet，含設定／IDs |
| 同 geometry/material 下掃固定 exposure，星 source input 不變 | HDR 有星而 uint8 黑 → response/quantization；HDR 也無星 → culling/material/capture/occlusion。日照場景抬曝光應一併量測 Earth clipping | star expected coordinates／peak、nearby-background、clipped-pixel fraction |
| 修改星 PSF／radius 並以固定積分通量比較 | centroid 保持，total linear flux 基本守恆；brightness 隨半径面積意外增加 → display伪物理 | pre-tonemap star flux／centroid report；容許誤差在實驗前固定 |
| Sun-only、Earth-only approximation、雙 source、eclipse 四組 | source disable後相應貢獻下降；Earth direction/phase 改變須有合理趨勢，不是無差別背面補亮 | per-source inputs／provenance、linear pixel或probe comparisons |
| Native RGB effects on/off，同一 snapshot mask hash比較 | geometry mask IDs 和像素集合保持一致；只 RGB 成像改變。無運動 frame首幀与settled later检查避免初始化blink | mask hashes／label counts、snapshot IDs、首幀及後續對照 |

**inference：** 最小 P3 接受條件應報「哪一層已驗證」：back geometry／direct illumination／mask isolation／first-frame settle／exposure repeatability。physical camera、Earth BRDF、stray-light calibration 未達標就明示 defer，不能用「unreal＋rtx」取代證據。

Current module：Decide。Already complete：一手 source record、當前 proof limits、science／visualization profiles 與控制實驗。Missing：實際 P3 對照 render 和量化證據。Next action：先固定一幀做 unlit normal/backface 与 direct-light 对照，兩分鐘內可確認 fixture 與輸出路徑，之後由 renderer驗證。
