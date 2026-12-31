> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# P3 自遮擋：獨立直接光陰影與 runtime capability 證據

目前模組：**Challenge**。已完成：installed UE 5.8.3／glTFRuntime 原始碼 bounded 查核。缺少：native small-occluder on/off 對照。下一步：固定灰receiver與小遮擋片，分別測 no-shadow、target-only CSM、explicit ray-traced shadow；GI／Reflection 保持 None。

更新：2026-10-14（Asia/Taipei）。**source-supported** 是 installed primary code 的直接證據；**inference** 是實驗／採用建議；**project-validated** 僅表示本次已做的本機讀取，未啟動runtime或改code。Engine 路徑基準為 `C:/Program Files/Epic Games/UE_5.8/Engine/`；版本 **5.8.3，CL 58210709**（`Build/Build.version`）。這不是重新啟用先前未通過的 Lumen preview。

## source-supported：確切 API 與 predicate

| 目的 | installed 位置／實際 API | 含義與限制 |
|---|---|---|
| 光源陰影總開關 | `Source/Runtime/Engine/Classes/Components/LightComponentBase.h:146,168,251`：`SetCastShadows(bool)`、`SetCastRaytracedShadows(ECastRayTracedShadow::Type)`、`GetCastRaytracedShadow()` | `CastShadows=false` 時 getter 返回 Disabled。使用 plural enum setter；舊 singular bool setter 已deprecated。`Enabled`／`Disabled`／`UseProjectSetting` 要明示。 |
| CSM 距離／層數 | `Components/DirectionalLightComponent.h:55–99,266–272`：`SetDynamicShadowDistanceMovableLight(float)`、`SetDynamicShadowCascades(int32)`，另有 `CascadeDistributionExponent`／fade 設定 | movable shadow distance 是距 camera 的 UE world units；本專案 cm。對 target35m 情境可先試10000cm、2cascade，但只是小樣本參數，不能直接當任意距離最優值。 |
| RGB capture 允許shadow | `Source/Runtime/Renderer/Private/LightRendering.cpp:626,1434` | dynamic shadow 分支要求 view-family `DynamicShadows` showflag 與 `GetShadowQuality()>0`；light／primitive caster仍需enabled。mask capture維持unlit／postprocess與AA停用，不靠lightshadow產生ID。 |
| SceneCapture允許RTX | `Components/SceneCaptureComponent.h:164`：`bUseRayTracingIfEnabled`；`Renderer/Private/SceneCaptureRendering.cpp:77–84,758` | `r.RayTracing.SceneCaptures=-1`用componentflag，0停用，>0啟用capture request。不是實際pipeline／geometryready證據。 |
| light RTX選擇 | `Renderer/Private/LightRendering.cpp:227–281`：`ShouldRenderRayTracingShadowsForLight` | directional gate為 `r.RayTracing.Shadows.Lights.Directional`；Enabled仍須effect capability成立；UseProjectSetting再查全域shadow開關。不是開Lumen才能有ray-traced direct shadows。 |

**source-supported：**`Renderer/Private/DeferredShadingRenderer.cpp:4434–4497` 的 `ShouldRenderRayTracingEffect`，會檢查 runtime `IsRayTracingEnabled(ShaderPlatform)`、view `IsRayTracingAllowedForView()`、full-pipeline／inline RHI能力、project raytracing shaders是否編譯以及相關允許CVar。full與inline須至少一條實際可用，不能以requested CVar=1取代這些gate。

**source-supported：**`Source/Runtime/Engine/Classes/Components/PrimitiveComponent.h:568–614,1961–1965` 有 `CastShadow`／`bCastDynamicShadow`／`bCastFarShadow`／`bCastCinematicShadow` 與 `SetCastShadow(bool)`、`SetVisibleInRayTracing(bool)`。`bSelfShadowOnly` 定義是只對該component投影，會強制insetshadow。**inference：**衛星若由panel、bus等多個component組成，不能把每個都設SelfShadowOnly後假設panel會遮bus；應採target components的caster白名單，允許target內跨component影子。

## source-supported：glTFRuntime 可以建立 ray geometry，但需要驗證

本機 [glTFRuntimeParserStaticMeshes.cpp](../../BastionSim/Plugins/glTFRuntime/Source/glTFRuntime/Private/glTFRuntimeParserStaticMeshes.cpp) `FinalizeStaticMesh` 約951行：UE>=5.5且 `StaticMesh->bSupportRayTracing` 時，呼叫 `RenderData->InitializeRayTracingRepresentationFromRenderingLODs()`，後續 `StaticMesh->InitResources()`。同檔211、244行把primitive shadow設定傳至mesh section info。這支持runtime mesh建立raytracingrepresentation的程式路徑。

`Engine/Source/Runtime/Engine/Private/StaticMesh.cpp:4746` 預設 `bSupportRayTracing=true`；`Engine/Public/StaticMeshResources.h` 的LOD／ray proxy資源保留raygeometry；`RenderCore/Public/RayTracingGeometry.h:104` 提供 `FRayTracingGeometry::IsValid()`。**inference：**支持位元或初始化函式被呼叫不能證明該captured view已把該mesh放進TLAS／完成BLAS。應在正確renderthread與同步後觀察資源；不能直接在game thread讀取未ready RHI資源或僅看JSON欄位。

## inference：最小 target-only 模式

1. Sun保持Movable；RGB的Direct Lighting／DynamicShadows有效，GI／Reflection為None；mask完全獨立。
2. 所有目標sourcecomponents `SetCastShadow(true)`且dynamicshadow有效；Earth／cloud／starfield／Sun proxy／Moon與labelcopies `SetCastShadow(false)`。labelcopies另 `SetVisibleInRayTracing(false)`，避免任何rayrepresentation干擾RGB。
3. 保留既有SkyAtmosphere per-pixel sunlighttransmittance與Earth中心／半徑；這條virtualplanet食路徑獨立於Earth mesh CastShadow，不因停用巨型Earth caster而丟失。局部target caster與Earthsolar occlusion分開記manifest。
4. 首先測CSM，explicit `SetCastRaytracedShadows(Disabled)`；distance覆蓋target與其局部shadowreceiver，不把CSM擴到planet尺度。另測RTX時explicit Enabled與captureflag，且確保全局raycapability與shader支援；不可默默fallback後仍標RTX。
5. 幾何／mask／姿態／Earth日夜和星點與先前修正保持對照；陰影edge與bias需按target尺寸校核。遮擋片太薄時特別核對ray selfintersection threshold與CSM bias，不以全black或無影便判pipeline能力。

這是「target-family局部caster」工程模式；不宣稱所有遠處物體互遮已驗收。對Earth／Moon／地球食依舊採既有幾何／transmittance近似，不能用local CSM替代全域食真值。

## inference：runtime能力的證據階梯

| 層級 | 必須記錄／測量 | 能證明什麼 |
|---|---|---|
| requested | 模式、light enum、captureflag、CSM距離／cascade、expected casterIDs | 配置意圖；不能宣稱成功。 |
| effective capability | RHI名稱、GPU／platform、`GRHISupportsRayTracing`、`GRHISupportsRayTracingShaders`、`GRHISupportsInlineRayTracing`、`IsRayTracingEnabled()`、effective CVars、showflags、shader/cook版本 | 硬體／RHI／projectgate支援。headers在 `RHI/Public/RHIGlobals.h:907+`、`RenderCore/Public/RenderUtils.h:612+`，`DataDrivenShaderPlatformInfo.h:1204+`亦要求runtimecheck。 |
| mesh readiness | sourcecomponent幾何hash、bSupportRayTracing、sectioncasts、renderdata初始化、raygeometry非null且valid（安全thread） | 初始化ready，仍不等於view中的shadowpath。 |
| active renderer path | 該capture view的effectgate、raytraced light選擇或GPUpass／debugtrace證據（若可取得） | 區分RTX與CSM。private enginehelper不可當穩定公開API直接include入產品；需要合適instrumentation。 |
| output validation | 下述同pose／同mask的occluder test，以及explicitRTXdisabled對照 | native圖真的產生遮擋；搭配activepath才可宣稱RTX。只有output差异可以驗證shadow但未必辨別backend。 |

## inference：small occluder判別實驗

固定opaque diffuse grayreceiver，已知法線與Sun同向；小不透明片置於Sun→receiver之間，camera從不與光線重合的角度觀看，使receiver上的預期shadowROI清楚可見且occluder不擋camera。無atmosphere／Earth／GI／reflection／ambient，manualEV。phaseA casteroff，phaseB casteron，phaseC 平移occluder，phaseD移除occluder。先smallcube或closedplate，排除薄面winding混淆。

事前預測：B的shadowROI亮度低於A，而receiver上未遮擋controlROI保持；C影子隨已知光線投影平移；D恢復A。RGBmask保持receiver幾何一致，不能以遮擋片擋camera造成變黑當shadow成功。先linearHDRROI測量、再LDR人工核對；所有frame都同snapshot。repeatfrozenstate排除擷取未就緒。

CSM模式應在將光源RT enum禁用、captureRT停用時仍通過；RTX模式則在能力有效、CSMdistance/cascades為0的strictfixture裡測，切enumDisabled應失去該陰影。如果其他shadowbackend例如VSM仍有效，必須明示停用／instrumentation，否則不能單用「有影」判RTX。同理contactscreen-shadows關閉，避免screen-space遮擋冒充完整3Dshadow。正式default保留合理fallback，但manifest必須記requested/effective與拒絕／降級原因。

**project-validated：**本次核對上表installedsource與plugin流程，未啟動新native測試、未測GPUpass、未證明Shippingruntime已有activeRTgeometry。兩API路線皆為待驗收方案。

目前模組：**Challenge**。缺少：nativeoccluder對照及backend實際證據。下一步：先CSM strictfixture；通過後檢查target自遮，再做RTX capability與strictfixture。GI維持None。
