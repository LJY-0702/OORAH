> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# 目前的 Unreal 畫質缺口

Updated: 2026-10-14. Current module: Challenge. Missing: 完整self-shadow、實測BRDF／camera光度驗收。Next action: 固定pose的self-shadow／reference material；source normals、known-plane與bounded Earthshine已通過，不盲目再開Lumen。

**本輪bounded結果（2026-10-14）：**source NORMAL/core PBR與Earth smooth normals已恢復；grey Lambert finite-disk Earthshine＋display tone已完成兩支300幀對照。全程target nearblack從最大39.22%降到0；300mask与原P2逐像素相同；true-catalogue顯示版isolated亮星投影<1px。已知平面與required failure測試通過，完整BRDF／self-shadow／sensor驗收仍缺。最新方法、入口與實際限制見[P3_APPEARANCE_RESULTS.md](P3_APPEARANCE_RESULTS.md)。以下保留原baseline與歷史失敗，不把舊Lumen預覽改標成功。Next action更新為self-shadow／reference material小樣本。

目前P2 RGB已用FXAA，mask仍禁AA，沿用M2X direct light且GI／反射與投射陰影尚未驗收。下方「可定位的現況」表記錄早期M2X／proof設定，不能把其中AA關閉說成P2目前狀態。研究採用細節見[四資料集比較](DATASET_METHODS_REVIEW.md)。

## 可定位的現況

**Project-validated（原始碼檢視）:** RGB 由 Unreal Engine 5.8.3 Shipping 的 `ASceneCapture2D` 產生。`Runtime/RenderAdapter.cpp` 建立太陽／月亮 `ADirectionalLight`、`USkyAtmosphereComponent`、GLB PBR 材質與固定曝光的擷取。Python 產生物理／相機／環境輸入與資料輸出，不負責畫 RGB 光影。

| 位置 | 現況 | 外觀限制 |
|---|---|---|
| `RenderAdapter.cpp` RGB capture setup | AntiAliasing、TemporalAA、MotionBlur 關閉 | RGB 邊緣沒有抗鋸齒，沒有快門期間的運動積分 |
| 同檔太陽／月亮建立 | `SetCastShadows(false)` | 沒有這兩盞燈造成的投射陰影；仍有表面方向造成的明暗 |
| 同檔 exposure setup | Manual、physical camera exposure=false，固定補償 | 沒有校準 ISO／快門／光度與感測器響應 |
| `wgs84-viirs-earth` 套件 | 歷史雲／地表合併貼圖 | 雲層沒有獨立高度；海洋反射材質簡化 |
| `physical-moon` 套件 | 無真實地表貼圖的球體；近似反射光 | 沒有月球地形／紋理與完整光度模型 |

**Inference:** 以上設定會限制真實感，但每一項造成的畫面改善幅度尚未有控制變因影像比較。太空陰影側偏暗可能合理，不能把所有黑色直接判定為 bug；目前整體曝光與材質仍不足以宣稱真實太空攝影等效。

**Source-supported:** NASA 地球影像、ESA Hipparcos 星位、DE440s、Epic/glTFRuntime 等來源及條款見 `SOURCE_CREDITS.md`。真實星位不代表點擴散函數、色彩與亮度已校準。

M18–M20 驗收證明的是情境、同步真值、可見遮罩、輸出及失敗狀態，沒有驗收照片級外觀。M21 包裝保留目前結果，不把打包完成當成畫質修正。陰影與 RGB 抗鋸齒應採獨立 RGB 設定；精確 ID mask 必須繼續禁用混色。具體方法與門檻在畫質迭代時再定，不能只開一個選項就宣稱通過。

## 太陽能板背面與光照比較（2026-10-13）

Current module: Challenge. Missing: 能兼容目前動態 GLB／SceneCapture 的有效光照與獨立物理比較。Next action: 先驗證單一平面在已知光向下的法線／直接光與 SceneCapture 狀態，再回到 Landsat；不再盲目追加組合設定。

**Project-validated:** 既有 M2X `01-rotation-alpha/rendered/observer-1/frames/000000` 有 7168 個衛星 mask 像素，其中 406 個 RGB 像素各通道皆 ≤2，暗區 bbox 為 `[477,537,546,596]`。幾何已被擷取，並非整塊背面沒載入。原始 NASA GLB 的 17 個材質皆宣告 doubleSided；BASTION `assets/glb.py::load` 把其背面烘焙為反向三角形／法線，因此轉換後材質本身為單面不等於背面幾何被刪除。

**Inference:** 不受太陽直射、地球反射或其他間接光的背面可以接近黑色；旋轉後受光而變亮可能符合物理。但本次沒有完成該幀表面法線、遮擋與照度的獨立計算，不能直接認定此影片暗面是正確物理結果。現有轉換使用 flat normals／簡化 roughness=0.7、metallic=0，並省略 NASA textures，不能代表實際太陽能板的反射特性。

**Source-supported:** Epic [Lumen 技術細節](https://dev.epicgames.com/documentation/en-us/unreal-engine/lumen-technical-details-in-unreal-engine) 說明 Surface Cache、動態幾何與軟／硬體追蹤限制；[硬體光追](https://dev.epicgames.com/documentation/unreal-engine/hardware-ray-tracing-in-unreal-engine) 說明硬體、RHI、項目與材質條件。光追處理可用幾何與材質上的光線傳播，不會自動創造缺失背面或把沒有光源照射的表面照亮。

**Project-validated:** 診斷分支加入 opt-in `-BastionRgbLightingPreview`：RGB 啟用 FXAA、Lumen GI／reflections、硬體追蹤請求、太陽／月亮投射陰影與 GLB Lumen cards；mask 明確禁 AA。Editor 與獨立 Shipping 編譯均成功。Shipping 同姿態基準／預覽的 mask 都是 7168 像素且逐像素一致，RGB 有 397819 像素變化，見 [機械一致性報告](../validation/rgb-lighting-preview.json)。報告 passed 只代表幾何／標籤與 RGB 差異檢查通過，不是外觀通過。

**Project-validated／未通過外觀驗收:** 預覽使 7168 個衛星像素全部接近黑色，不能採為預設。兩次 runtime console 控制探測（請求停用陰影、請求停用 Lumen）也皆全黑；Shipping 是否接受各 console 指令未被獨立確認，因此不能由此排除陰影或 Lumen。保留在 `outputs/rgb-lighting-isolation`。Editor 比較因標籤不合格被排除；首次 Shipping baseline 沒有目標像素也被排除，使用已建立 shader／PSO 快取後的實際 `frame_000000.json` 才得到有效 mask 比較。

**Inference／停止條件:** 三個光照預覽組合未取得可用結果；目前有疑問的假設是「只開啟 Lumen／投射陰影即可正確兼容此 GLB 的雙面烘焙幾何、地球尺度與一次 SceneCapture」。依使用者三次失敗規則停止此設定試法；下一輪需要可獨立判定直接光的最小平面對照與實際 runtime 光追狀態。M2X 預設與 main 未修改，沒有覆蓋既有影片。

## P3 技術路線：四篇資料集帶來的修訂（待實作）

**Source-supported:** [SwissCube](research-swisscube-dataset.md)用CAD部件材料与Earth glossy反照／光譜GI；[SPEED+](research-speedplus-dataset.md)用校準HIL與相機效應驗證domain gap；[SPEED-UE-Cube](research-speed-ue-cube-dataset.md)指出缺Earth albedo導致部分暗面，並用采樣限制作pose資料；[SWiM](research-nasa-dataset.md)主要是mask／composite擴增，不提供光度物理基準。精確頁碼與限制由各證據卡保存。

以下是 **Inference／新驗收規畫**，不是已完成技術。

| 步驟 | 要做的bounded action | 完成標準 |
| --- | --- | --- |
| P3a 模型audit | 原NASA GLB→BASTION轉換，逐部件查texture/UV、normal/tangent、winding、雙面策略、metallic/roughness；保留原world與camera | 原模型與轉換幾何同位姿對照；簡化／缺texture有列，不再只用一色或flat normals冒充真實panel／MLI反射。若geometry缺失先修，不用補光 |
| P3b 直接光 | known-plane與known-normal，可固定灰色material，Sun向量来自同snapshot；先direct，再self-shadow／双面 | 根據法線／光向独立預期照明，pose与mask同步，沒有未就緒黑首幀；實際runtime設定與capabilities而非console request可追溯 |
| P3c 間接光／Earth | 同state、固定曝光，Earth是否參與reflection分開測；再自遮擋／Earth eclipse／日夜 | label clone不參與RGB光線、shadow/GI污染；Earth只作背景與Earth造成反照分開。可以先relative brightness reference；無輻射校準不能宣稱絕對照度正確 |
| P3d camera profile | 宣告K、FOV種類、distortion/none、focus來源、曝光/快門，逐项blur/noise/glow/saturation／compression variants | 幾何像素与光度效應分開；可見glow在mask外不剪掉；label不做AA/noise；空間效應若有distortion需同步label映射，時域blur需另定instant GT政策 |
| P3e quality／domain | valid/failed區分capture corruption與physically dark；保留reject/quality ledger與same-state A/B | 暗面可存在，不能删掉tracking lost frame來冒充改善；所有假设、runtime版本、asset/profile、對照图与未解限制可查 |

SPEED-UE的1/10 scale、60°/75°和SwissCube的星空增亮／移除eclipse，都不是BASTION修好光照的證據。相機focus若根據renderer target range調整，必須標oracle；正常first-layer仍不能取目標truth。

可選離線Mitsuba／path-trace reference是後續判別工具，不是更換主引擎決定；樣本數、SPP與收斂容差需另查／測。光譜BRDF與sensor response未有來源前，不以RGB recolor或uncalibrated postprocess宣稱多波段。P3通過後才擴大T3合成。
