> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# P3 資產保真：Landsat 法線、PBR 與 Earth 貼圖

更新：2026-10-14（Asia/Taipei）。目前模組：**Decide**。已完成：本地 converter／runtime source 與 GLB 實測盤點、Khronos primary sources 核對。缺少：修正資產後的控制渲染、mask 回歸與光照驗收。下一步：先建立明示來源材質與法線的 P3 opt-in package，保持位置／索引／物理參數不變。本文為 bounded research，不修改程式、不宣稱 P3 完成。

## Frame：要解決的問題

釐清目前「平面、逐面亮起、太陽能板背面暗」有多少來自匯入時丟失的 shading 資訊，與真正欠缺光源／反射的問題分開。最小修正應恢復存在的來源資料，不能虛構 NASA 貼圖或把未量測 BRDF 說成物理真值。

## Evidence：實際資產盤點

**project-validated（2026-10-14，本地 read-only GLB JSON／image／Draco 檢查）：**

| 資料 | NASA `source-original.glb` | 目前 `nasa-landsat7/model.glb` | 結論 |
| --- | --- | --- | --- |
| 幾何群組 | 4 meshes、17 primitives、17 materials | 1 mesh、17 primitives、17 materials | 來源材質分群仍在；mesh hierarchy baked 成固定幾何 |
| NORMAL | 17 primitives 皆有，Draco attribute `NORMAL` | 17 皆有，但為 converter 算的 face normals | 「有 NORMAL」不代表仍是作者原法線 |
| UV／貼圖 | 6 primitives 有 TEXCOORD_0；images=0、textures=0 | UV=0；images=0、textures=0 | **這個 Landsat 來源沒有貼圖可恢復**；原先「NASA textures omitted」notice 不證明本檔有 texture |
| core PBR | 全部 roughness=0；mirror metallic≈0.28，其他 metallic=0；兩個 panel material 省略 baseColorFactor | 全部 roughness=0.7、metallic=0；缺省 panel 色被指定 [0.7,0.7,0.7,1] | 灰色 default 不等於 glTF 預設；鏡面／金屬性被改寫 |
| 雙面／extensions | 全部 doubleSided=true；全部含 KHR_materials_specular | 全部 single-sided material，但另有 reversed triangles；extensions 全丟 | 背面幾何已透過三角形複製表示，不可直接診斷為缺了背面 |

來源 SHA256 `0ecb0a11a405d6f21a9cca60a65fdbaaaf1d00e026de50ad55e9074279829687`；現行 package SHA256 `0c05c4fcc689af7f92881a099c11aa0610169f174734507b0a68649b15386b6e`。對應 [package provenance](../../model-packages/nasa-landsat7/provenance.json) 與 [原始 GLB](../../model-packages/nasa-landsat7/source-original.glb)。NASA repo revision／來源 URL 已在 provenance 記錄，不重抓來源。

**project-validated：**Draco decode 後，Solar Panel material `LandsatHardwareSmooth` 4,188 個非退化 triangle corners 中 1,900 個原法線與 face normal 差超過 5°；`LandsatSolarPanelSolar` 24 個 corners 全部差不超過約 2.07°。這直接證明來源 normals 與 flat normals 並非同一資料。其他區域有近 180° 差異；此盤點只證明差異，不證明來源 authoring 一定物理正確，需 normal debug／受控渲染檢查。

**project-validated：**VIIRS Earth 有原 JPEG 10800×5400、UV 與 image；舊 Blue Marble Earth 有 JPEG 2048×1024。`build_realism_packages.py` 使用 `preserve_textures=True`，故 Earth 貼圖／UV 已保留。缺口主要是 `load()` 仍改為面法線，以及 template 顯示材質的明示近似；不用再生成 Earth 背景。VIIRS 輸出 hash `e2ddfb43788df1ab230d305df354193dc0afcba532baa61b483c292c02071bc1`。

### 程式來源支持的精確位置

以下為 **source-supported（本地程式，未執行修正）**：

| 位置 | 現行行為 |
| --- | --- |
| [assets/glb.py](../../assets/glb.py)，`load`，lines 90–121 | 僅取 source baseColor，再用 flat_material 覆蓋；source NORMAL 不讀；UV 僅在 `preserve_textures` 且含 baseColorTexture 時讀；source doubleSided 雙向複製 face，reverse normal |
| 同檔 `write`，lines 12–43 | 支持 POSITION、NORMAL、UV0、COLOR0 與一張自訂 embedded baseColor image；不完整支援所有 texture slots／samplers／TANGENT／任意材質 extension declaration |
| [build_packages.py](../../assets/build_packages.py)，`target`／`models` | 保留 baked node geometry、recenter、scale、body-from-asset quaternion／dimensions／mass／inertia；NASA load 預設不 preserve texture；notice 明示 flat／opaque 近似 |
| [build_realism_packages.py](../../tools/build_realism_packages.py)，lines 24–30 | 保留 Earth UV、換成歷史 VIIRS image；明示 roughness=1、lit opaque surface；不是時間變動雲層物理模型 |
| [PackageLoader.cpp](../../BastionSim/Source/BastionSim/Runtime/PackageLoader.cpp)，`SupportedGlb`／`LoadOne` | 要求 embedded static GLB、baked node、opaque single-sided material，才允許 `LoadStaticMesh(mesh_index)`；因此原 source 不可直接送入目前 proof loader |

## Model：Khronos 規則與實作邊界

### NORMAL：保留 author normal，正確 baking

**source-supported：**Khronos 官方 [Sample Renderer `primitive.vert`](https://raw.githubusercontent.com/KhronosGroup/glTF-Sample-Renderer/main/source/Renderer/shaders/primitive.vert)，`main` lines 109–144：用 transpose(inverse(modelMatrix)) 處理 normal，tangent 使用 modelMatrix；結果正規化。查閱 2026-10-14，remote main 尚未固定 commit。本地 [glTF 2.0 spec](https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html#geometry) 可核對 attribute semantic。

**inference／實作公式：**對 column-vector convention，baked 線性變換 A：`p' = A p + t`，`n' = normalize(A^-T n)`。最後正 uniform scale 與 recenter 不改变 normal 方向；NASA 此檔 node scale 均正 uniform 0.01，node quaternion 为 X 約90°，仍應用完整 world rotation。一般 nonuniform scale 不能直接 `A*n`；singular transform 要失敗。negative determinant 另處理 winding／tangent handedness，不以 flat-normal 重算掩蓋問題。

**inference／worked example：**A=diag(2,1,1)，原平面 normal=(1,1,0)/sqrt(2)。正確新方向 normalize(0.5,1,0)，不是 normalize(2,1,0)；後者不再垂直於變換後 tangent。若來源沒有 NORMAL 才按聲明產生 fallback；STL 不具作者 vertex normals 的分支可繼續 flat，不強制平滑真實稜角。

### 雙面：culling 與亮度是兩件事

**source-supported：**[Khronos glTF 2.0 §3.9.5](https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html#double-sided)：doubleSided 取消背面剔除，背面 shading normal 應反向。這不增加光、不保證暗面明亮。

**inference／最小保持幾何的方法：**保持當前雙向 triangles＋single-sided material，即可符合本地 loader 範圍且保持 mask 幾何；front corner 用來源 transformed normal，back corner 用相反 normal。不要同時保留雙向複製與 doubleSided=true，避免 coplanar 重複面。若改 native doubleSided，要同步改 validator 和幾何策略後重驗 mask，屬較大變更。

### PBR、specular 與顏色空間

**source-supported：**[glTF §3.9.2–3](https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html#metallic-roughness-material) 規定 core PBR factor、texture roles；baseColor／emissive texture RGB 用 sRGB，metallic-roughness／normal 為 data；baseColorFactor 省略時預設白。原 NASA panel 省略色不可改灰當 source exact。

**source-supported：**[KHR_materials_specular](https://raw.githubusercontent.com/KhronosGroup/glTF/main/extensions/2.0/Khronos/KHR_materials_specular/README.md)，Overview／Extending Materials／Implementation：specularColorFactor 可以 >1，F0 product 再限到能量上限。[extension schema](https://raw.githubusercontent.com/KhronosGroup/glTF/main/extensions/2.0/Khronos/KHR_materials_specular/schema/material.KHR_materials_specular.schema.json) 未為 specularColorFactor 設 max。原NASA 15材質 specularColorFactor=[2,2,2] 合法；mirror 與 solarpanelback 是 specularFactor=0，不含 color factor。這些是藝術資產參數，不是 measured spacecraft BRDF。

**source-supported（實際本地 plugin）**：glTFRuntime `VersionName=20260826`。`glTFRuntimeParserMaterials.cpp` lines 184–206／868–890 讀 core PBR、baseColor sRGB=true、MR/normal sRGB=false；265–275 僅讀 KHR_materials_specular 的 specularFactor／specularTexture；全 Source 搜尋無 specularColorFactor reader。**inference／限制：**保留 extension JSON 可保存資料，但這個 plugin 仍可能不執行色彩 factor；不能把「文件保留」標為「GPU完整保真」。此輪最小支援core PBR；specularColor 應列unsupported或做明示材質bridge。不能偷偷 clamp [2,2,2]→[1,1,1]。

### Runtime cache 與 texture alias

**source-supported（local plugin）**：`glTFRuntimeParser.h` lines 930–940 static mesh normals/tangents default IfMissing，所以保留 NORMAL 時不会自動改flat；MaterialsConfig lines 805–810 `bGeneratesMipMaps=false`。`glTFRuntimeParserMaterials.cpp` line1364 目前 generator 要 power-of-two 寬高；VIIRS 10800×5400 不满足條件，**只開 flag 不保證產生 mipchain**。材質sampler filter已有reader，shader／資源實際效果仍需驗證。

**source-supported（BASTION）**：PackageLoader cache key=absolute path + mesh_index，重用條件=size + timestamp，強引用StaticMesh，LRU上限16；只記hash不是用hash作invalidator。glTFRuntime parser caches 各index，default ReadWrite，源註解說 config 不被放進key。**inference：**P3 資產使用新folder／path與hash，避免同size/time覆寫造成stale；若同parser變normal/material/mip/Lumen策略，用新parser/cache identity或清掉相應cache。不同 profile 不能假定命中舊cache仍正確。

## Challenge／Decide：最小實作與驗收

以下為 **inference／工程提議**，未完成實驗。

| 行動 | 最小做法 | 驗收 |
| --- | --- | --- |
| 恢復 normals | opt-in importer保留 Draco／非壓縮作者NORMAL，bake inverse-transpose，back-face取負；無NORMAL才fallback | source-normal映射核對與nonuniform fixture；所有unit normals finite，angles不被flat覆蓋；normal debug检查異常方向 |
| 恢復 core PBR／UV | deepcopy原core PBR與names；保留所有存在UV，即使暂時無textures；defaults按glTF；不改物理幾何参数 | 17material對應、source roughness0/mirror metal.28/panel白保真報告；specularColor unsupported单列。原roughness0与實用roughnessprofile可A/B，後者标inference而非source exact |
| 保持已有背景／貼圖 | Earth用原image bytes/UV，恢复analytic source normals；需要mips时明示新derivative或runtime chain，记录source/derivative hashes | JPEG bytes或派生尺寸／hash明示；UV seams／细纹理在相同camera下比較，不以重建背景修alias |
| 幾何與mask回歸 | 固定同worldstate／K／camera／label，normals與opaquePBR變更不改POSITION/index序列/label编码 | 若沿用同geometry emitted vertices/index应逐值相同（含去退化规则）；同帧mask逐像素相等、area/bbox/ID/首帧同步相同；不僅檢查bbox |
| 光向控制而非轉相機猜測 | 固定camera+object，單獨掃Sun方向；然後固定Sun旋轉object，比較baseline/direct/后續reflectionprofile | RGB隨n·L变化合理；幾何mask固定時一致。用mask判斷「幾何存在但無光」vs「不被捕获」；Earth reflected light/遮蔽/曝光與GI另驗，不把face亮起直接判成streaming失敗 |

**inference／最低可信成果：**能宣稱 source normals／core PBR preserved，且同geometry mask不變；仍不能宣稱校準 radiometry、完整NASA specularColor、真实背面BRDF或P3全完成。source roughness=0會产生視角敏感高光；正確鏡面反射本來會隨camera／light改變，而沒有入射／反射光的面也可能很暗。這些要靠控制實驗區分，不能用強制unlit解決。

目前模組：**Decide**。缺少：實作後controlled render evidence。推薦下一步：新path的 opt-in asset保留normal/core PBR，再跑固定camera、固定geometry的Sun方向掃描及mask逐像素回歸。
