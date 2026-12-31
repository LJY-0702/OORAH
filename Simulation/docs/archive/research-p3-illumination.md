> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# P3 光照研究：先分開地球食、幾何、曝光與間接光

更新：2026-10-14（Asia/Taipei）。目前模組：**Challenge**。已完成：SwissCube 公開資源範圍、Epic 5.8 文件與本機 5.8.3 shader predicate 核對。缺少：同一 snapshot 的受控渲染比較。下一步：灰平面 direct-only，然後固定畫面分別關 per-pixel transmittance／整個 SkyAtmosphere，對照 CPU 食判斷。

決策問題：目前目標突然變亮、地球只剩雲亮、星點不見，哪些是缺陷，哪些是正確光照／有限顯示動態範圍？停止條件是每個判斷有可追溯 mechanism 和只改一項的反例測試；不是把所有暗像素補亮。本文 **source-supported** 是來源直接支持；**inference** 是工程推論／方案；**project-validated** 是本次本機已做的讀取或計算，不冒充 native 渲染驗收。

## SwissCube 能直接拿來用嗎？

**source-supported：**[作者官方 repo](https://github.com/cvlab-epfl/wide-depth-range-pose) README How to Use 公開資料集、訓練程式與預訓練權重。核對 root 的 backbone/configs/resources、訓練與 pose utility；[resources](https://github.com/cvlab-epfl/wide-depth-range-pose/tree/master/resources) 僅列論文示意 PNG 與 rendering GIF。這次沒有找到可直接重跑的 SwissCube Mitsuba XML／Python generator、VIIRS spectral texture 轉換或部件 BRDF 表。這是本次公開 repo／官方發布的 bounded 查核結果，不是聲稱作者從未公開其他資源。

**source-supported：**本機 [SwissCube 論文](../../../article/Swisscube.pdf) p.6 §4.2 描述 Mitsuba 2、逐機械部件材料、光譜太陽照明與六波段地球／大氣 texture，GI 中的 Sun／Earth glossy reflection；不列完整粗糙度／IOR／SPP。作者刻意增亮星空、移除地球陰影的全黑配置。細節來源與 sample 格式見 [SwissCube 分析](research-swisscube-dataset.md)。

**source-supported：**[Mitsuba 2 LICENSE](https://github.com/mitsuba-renderer/mitsuba2/blob/master/LICENSE) 是 renderer 的 BSD 類授權；[SwissCube pose code LICENSE](https://github.com/cvlab-epfl/wide-depth-range-pose/blob/master/LICENSE) 有 non-commercial 限制，dataset card 則標 MIT。**inference／決定：**學習生成方法，自己做可核對小場景；目前没有可直接宣稱合法重用的完整作者 generator。Renderer license 不自動授權 SwissCube CAD／VIIRS 處理資產。先不重建整個 engine。

## source-supported：最可疑的直接光 predicate

本機版本：[Build.version](../../../../../../../Program Files/Epic Games/UE_5.8/Engine/Build/Build.version) 為 **UE 5.8.3，CL 58210709**。以下引用 installed primary code，版本需與 build evidence 一起保存。

| 位置 | 直接支持的機制 |
|---|---|
| `Engine/Shaders/Private/SkyAtmosphereCommon.ush:246`，`GetAtmosphereTransmittance` | LUT 不含 virtual planet shadow；函式另外對 point→Sun ray 和 BottomRadius 球求交，只要正的交點便回傳零。之後才取 transmittance LUT。 |
| `Engine/Shaders/Private/DeferredLightPixelShaders.usf:170–193`，`GetAtmosphericLightTransmittance`／`GetAtmosphereAndCloudAttenuation` | 用穩定 translated world position 減 planet center，cm→sky unit，將上述 transmittance 乘入 directional 光衰減。 |
| `Engine/Source/Runtime/Renderer/Private/SkyAtmosphereRendering.cpp:596`，`IsLightAtmospherePerPixelTransmittanceEnabled` | 需要 direction light、該 view render SkyAtmosphere、該光是 atmosphere light index 0／1、且 proxy per-pixel flag 為真。 |
| [Epic Sky Atmosphere](https://dev.epicgames.com/documentation/en-us/unreal-engine/sky-atmosphere-component-in-unreal-engine)，Atmosphere Transmittance | per-pixel 適合太空視野，會把 planetary shadow 施加到附近天體。Planet Center transform 與 ground radius 分別決定中心、遮擋球；surface／stars 不是 SkyAtmosphere 自動提供的素材。 |

**inference：**因此 `CastShadows=false` 不能保證衛星永遠收到 Sun；它仍可被 atmosphere virtual planet 遮掉。若地球表面三角形的 pixel world position 落在 BottomRadius 球內，ray 很容易找到正交點，surface 可能被當作在球內；稍高的 cloud shell 卻在外，正好能出現「雲亮、地表黑」。這是可證偽假說，還不是本機渲染結果。

**inference：**僅量 WGS84 vertices 的最小 radius 不夠，三角形是 chord 而非橢球曲面；內部 pixel 半徑可小於頂點半徑。應記錄实际 triangle 到 Earth center 的最小距離／保守 clearance，再決定 scattering ground sphere；將高度差與球形近似寫 manifest。錯誤配置不應以關掉 physical shadow 作最終修正。

## source-supported：SceneCapture、光度與 Lumen 範圍

**source-supported：**[Epic physical units](https://dev.epicgames.com/documentation/en-us/unreal-engine/using-physical-lighting-units-in-unreal-engine)，Directional Light／Emissive Surfaces：方向光是 direct-normal lux，emissive 是 cd/m²；不能把太陽 W/m² 未經光譜／光視效率換算直接填 lux。文件亦提醒 pre-exposure、HDR overflow 與預設 postprocess。 [Epic Auto Exposure](https://dev.epicgames.com/documentation/en-us/unreal-engine/auto-exposure-in-unreal-engine)，Manual mode：手動 exposure 的作用與 physical-camera 開關需明示。

**source-supported：**[SceneCapture2D API](https://dev.epicgames.com/documentation/en-us/unreal-engine/API/Runtime/Engine/USceneCaptureComponent2D)，CaptureScene／PostProcessSettings／UnlitViewmode：capture 有自己的渲染設定与立即擷取入口；非 main viewport 設定自動等同。**inference：**debug 保存 linear HDR、basecolor／normal 與 final LDR，固定 EV／physical-camera flag，避免以 tone-mapped PNG 亮度證明光度準確。RAW sensor 與 final RGB 也不是同一輸出。

**source-supported：**[Epic Lumen technical details](https://dev.epicgames.com/documentation/en-us/unreal-engine/lumen-technical-details-in-unreal-engine)，Large Worlds／Far Field：software scene 預設 200 m，設定可到 800 m；hardware far-field 預設到 1 km，需 HLOD1 與相關配置。Surface cache 有 coverage 與逐幀更新限制；software 不表示能處理所有 geometry，hardware 也不是無限距離。**inference：**LEO Earth 地表通常距 camera 數百 km；不能僅開 Lumen 就宣稱 Earthshine 由實際 Earth mesh 完整求得。需局部角度／radiance equivalent environment、獨立多方向 illumination integration 或可容納距離的 offline reference，並標記近似。

**source-supported：**[Epic Lumen overview](https://dev.epicgames.com/documentation/en-us/unreal-engine/lumen-global-illumination-and-reflections-in-unreal-engine)，Settings／Lighting Update Speed：GI/reflection 與 hardware 支援是各自的實際設定；Scene Capture Cache Resolution 在 capture postprocess，global lighting 變化可能多秒後才完成 cache 更新。**inference：**凍結 simulation 時間做 rendering warmup；用連續同一 snapshot 差異門檻驗證收斂，不直接拍第 1 次擷取當已就緒。mask label copy 要排除 hardware ray tracing／distance-field lighting，避免給 RGB GI 注入 label 材料。

**source-supported：**Epic [UE-396764](https://issues.unrealengine.com/issue/UE-396764) 指出 5.8 的某些 every-frame SceneCapture 設定會重置 shared Lumen radiosity atlas，target fix 5.8.4；其 issue 表明 direct lighting 不受影響。**inference：**本機 5.8.3 之後測 Lumen 時要保留此對照，但目前 P2 設 GI None、capture-every-frame false，沒有證據把現案歸因此 issue，也不應為此先換 engine。

## inference：五個有預測的最小判別實驗

每組固定 geometry、camera、light direction/intensity、exposure、resolution、snapshot；出圖與 mask／manifest 須有相同 state ID。debug 選項不直接變預設。若連續三次修正無效，停止調參，回到該組未被證實的假設。

| 順序／單次改變 | 事前預測／失敗如何定位 | 最小留存證據 |
|---|---|---|
| 1. 已知法線 opaque gray plane；無 Earth／atmosphere／GI，Sun incidence 0／60／90°，固定 EV | pure diffuse 平面 direct signal 隨 `max(n·s,0)`，60°約一半；黑面 basecolor／mask 仍有geometry。測試 shader 必須排除 specular，才可以用此比例。若隨 camera 而變，先查曝光、法線／basis 或材質。 | 線性 plane ROI radiance、final RGB、basis/light vectors、mask area。用 [Mitsuba diffuse 原理](https://mitsuba.readthedocs.io/en/stable/src/generated/plugins_bsdfs.html#smooth-diffuse-material-diffuse)作簡單 reference；不是直接拿 UE default BRDF 當純Lambert。 |
| 2. 固定現案早幀與亮幀：perpixel on→off；另 atmosphere on→off | 只關 per-pixel 若恢復 direct，定位 transmittance／virtual sphere；若只關整 atmosphere 才改善，查 aerial perspective/view 配置。CPU point-Sun sphere hit 必須與正確光暗一致；若CPU不食但native黑，查center/radius/units。 | 每組CPU hit／impact、物體高度、Sun向量、BottomRadius、三角形clearance、RGB pair；不得改全局Sun強度來混入變因。 |
| 3. Earth地表單獨→地表+cloud；basecolor/normal→lit | 地表basecolor有地圖但lit黑可定位照明；basecolor也錯則asset／texture/material。cloud shell遮擋、雙面／透明近似各自記錄；不能以提高雲emissive修地圖缺失。 | package/source hash、material profile、可見地表選定pixels、lit/basecolor/normal、上述sphere clearance。 |
| 4. 同mask、兩片front/back幾何，Sun轉連續角度；direct-only→只增加局部shadow／reflection | 幾何存在與收到direct分開；背面朝遠Sun可以合法黑。兩side material不得只用反轉normal卻錯winding。Lumen參數只在direct已過後比較，加入mock Earth environment必須測direction與energy。 | 自遮擋、反射ROI、凍結state重複captures收斂與runtimeGI/RHI設定。 |
| 5. 明確星點debug→基準物理／顯示profile | 若原nativePNG有小星但MP4無，定位bitrate/壓縮；若native無但projection且幾何應在FOV，查opaque occlusion、near/far precision、emissive/EV/AA。依曝光可能真實看不到faint stars，不能預設所有星都必亮。 | predicted star pixel、背景不被Earth擋的patch、emissiveEV、native與decoded對照、是否用了星空augment gain。 |

## inference：Earthshine 的最小正確方案

先做局部 reference：受陽面 diffuse Earth patch／球面加灰色receiver，改Earth phase與receiver法線，比較Sun-only與Sun+Earth bounced light，canonical profile記資料／albedo與geometry。若用 radiance env/cubemap，不以均勻 ambient fill 代替日夜／Earth角分布；固定快照中的Earth apparent angular disk與照明相位，再積分方向。Sun direct與Earth indirect分開記錄，避免global Sun依observer食狀態歸零而讓遠處日側地球也熄滅。

此 bounded reference 可由原創場景與一般可用 renderer完成；尚未做同sensor spectral response校準，不標 radiometric truth。SwissCube 可作方法對照，不能當我們現在無模型BRDF、感測器response時的數值gold standard。

## project-validated 與未知

本次已讀本機 Build.version／上述 installed shader 與 C++ predicate，版本確定5.8.3；已核對當前 persistent capture code 有 `bPerPixelAtmosphereTransmittance=true`、manual EV、GI/Reflection None與獨立label capture。沒有啟動新runtime、沒有測HDR亮度、沒有宣稱root正在修改的radius或Sun attenuation已驗收；實驗結果應另入 validation JSON與failure playbook。

目前模組：**Challenge**。缺少：受控native對照。下一步：實驗1 direct灰平面 → 實驗2 sphere/perpixel，先確立 direct pipeline，再做Earth indirect與星點顯示的修正。
