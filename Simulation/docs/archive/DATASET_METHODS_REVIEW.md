> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# 四篇衛星資料集：BASTION 採用決策與實作順序

更新：2026-10-14（Asia/Taipei）。**Current module: Decide**。已完成：四篇全文與官方格式／loader 查證，採用邊界與验收卡。缺少：新生成／相機／export 技術的 project-validated 證據。下一步：P3 已知法線／光向與原模型材質判別，另用小 fixture 驗證 training adapter；不先擴成大量資料。

## Frame：這輪要決定什麼

問題：為未知候選物分割、時序追蹤與後續狀態估計，既有 M2X/P1/P2 應增加哪些生成方法、成像技術與資料契約？停止條件：四篇每項重要主張有定位來源；採用、適配、延後都有與本專案差異及成功判準；同步改待實作與格式文件，不能只寫文獻摘要。

**source-supported（專案需求）：**[設計文件](CONSTELLATION_DESIGN.md) 已確認保留未消背景的 RGB、允許自身導航、目標真值只用訓練／評分；未知物也須候選偵測，第一層逐星處理再交第二層。不以四篇已知單目標 pose benchmark 改掉這個目標。

## Evidence：四篇的貢獻與邊界

以下方法／規模是 **source-supported**；BASTION 採用判斷是 **inference**。p 為使用者 PDF 的實體頁，不是網頁滾動位置。全文／官方 loader／矛盾／授權詳見各自證據筆記。

| 論文與證據 | 可學的生成／技術／格式 | 不直接照搬的部分 |
| --- | --- | --- |
| [NASA.pdf / SWiM](research-nasa-dataset.md)，2025，7頁；p3–4 §III、p6 TablesII/III、p7 §VI | 以整個 spacecraft mask學通用候選物；多3D模型／背景holdout；YOLO polygons；Blender+TTALOS，2D composite補充擴增；評估端到端CPU latency／RAM | SAM2是pseudo-label；diffusion背景不是正確星圖／照明；p4 val/test含synthetic与p7「不含」矛盾；增量資料未证明普遍提升；不把container成績當飛行硬體實測 |
| [SPEED+](research-speedplus-dataset.md)，2022，15頁；Dataset／TRON／benchmark與官方loader | synthetic、lightbox、sunlamp分域；標定相機／幾何／光照；合成train与HIL eval測domain gap；JPEG+camera/pose JSON、model keypoints；擷取reject/quality紀錄 | 單一Tango、部分baseline GT ROI是oracle；低分辨／flare不能用mask直接消掉；HIL非真正太空實拍；無公開label的敘述须依發行時點核對 |
| [SPEED-UE-Cube](research-speed-ue-cube-dataset.md)，2024，19頁；p3–6生成、p12–17軌跡、p18結論 | UE5 C++ API／相同state seam；獨立雲球／大氣／camera effects；30K random與1,186 sequential test分開；JSON pose與camera，投影bbox/keypoints | 無證據必须Lumen/RTX；mask/depth本文列future；1/10 scale、always-inframe、60°／75°、固定target視角與5秒間隔皆任务設定；無Earth albedo時用采樣限制避暗不是物理修好 |
| [SwissCube](research-swisscube-dataset.md)，2021，10頁；p6 §4.2、p7 experiments、官方dataset loader | CAD部件材料、Mitsuba2光譜GI、Earth glossy反照／多波段材質、Sun spectrum；500 scenes×100幀，scene-heldout；按相對尺寸距離分層；BOP camera/pose/visible masks | 刻意增亮stars、移除全黑樣本，不是天文光度ground truth；1d–10d非通用米制range；100°不可直接設UE水平FOV；BOP mm/OpenCV frame需轉；未證明附depth/amodal/FPS |

## Model：以任務決定標籤，而非照檔名選引擎

三個 pose 資料集以已知模型 CAD／keypoints與相機得到相對姿態；SWiM偏未知幾何分割。**inference：**BASTION 第一層先通用候選物，不把單一已知CAD的11或8keypoints強加给未知物。若加known-model pose head，作可選任務，帶model geometry／body-frame原點與是否known的聲明。

**Worked example（inference，使用已驗證P2首幀）：**world identity 3101在label圖值1，取相等判斷得7168 pixels；canonical可見框`[475,400,548,612)`。偵測監督用candidate class，tracking用3101，COCO用per-image annotation ID且另串sequence；optional pose从同一snapshot求body→camera矩陣。SwissCube BOP輸入則mm→m、rotation轉同一矩陣；SPEED-style quaternion依其projection公式轉，不只改元素順序。把完整3D模型投影框写入新欄，不能覆蓋此visible box。

**project-validated：**現有[P2報告](../validation/persistent-world.json)證明300幀同步與一次world初始化；[訓練規格](TRAINING_DATA_SPEC.md)記錄本轮逐幀PNG pixel/bbox重算一致。沒有任何上述新增adapter／sensor profile／新模型訓練已完成。

## Decide：共用世界保留，新增五組技術

下表均為 **inference／採用或適配決定**。T1–T5是training integration工作包，不取代P1–P5世界里程碑；重用既有kernel／資產／RGB／mask，不重做空方塊世界。

| 工作包／優先 | 實作內容與DOC | 成功判準／回顧觸發 |
| --- | --- | --- |
| T1：格式接口，先做小樣本 | Dataset adapter、dataset manifest、可選COCO RLE／YOLO／MOT／BOP-like pose；[TRAINING_DATA_SPEC](TRAINING_DATA_SPEC.md)、[DATA_CONTRACTS](DATA_CONTRACTS.md) | visible mask逐像素round-trip；多物體、N=0、孔洞、斷開部件、邊緣／不可見；unit/frame/pose重投影；一個chosen trainer forward/loss smoke。不匹配先修adapter不重render |
| T2：模型／光照与camera profile，P3優先 | audit NASA textures、smooth/flat normals、metallic/roughness、double-sided／reverse geometry；已知平面→原Landsat→自遮擋/Earth反照/eclipses；RGB profile與label passes分開；[RENDERING_LIMITS](RENDERING_LIMITS.md) | 真实geometry／材質有來源，光向與法線可独立重算；固定state A/B，實際runtime capability與GI／shadow状态可查；圖像與GT時間一致。單次開RTX不算驗收 |
| T3：分布與split，T1/T2後pilot | random coverage與physical sequence兩模式；uniformSO(3)、pose/range/像素尺度、Earth背景、Sun角、model-family bins；negative／dark／lost/reappear；[training spec](TRAINING_DATA_SPEC.md) | sampling/reject log、seed与resolvedconfig；所有同world observers同split，所有衍生／擴增樣本繼承parent split；scene與novel-model holdout审計，report每桶數量／錯誤 |
| T4：domain gap與小型baseline | 用same-state image variants A/B；synthetic与独立real/HIL domain；已知pose oracle ROI與predictedROI端到端分開；CPU部署與render性能分開 | 匹配eval集與資訊權限，recall/false alarms/IoU/Dice、tracking/pose分開評估；p50/p95 latency與peakRAM記硬體、模型與前後處理版本；無real資料不宣稱crossdomain成功 |
| T5：可選高階輸出，按任务啟用 | metric depth、amodal、keypoints、part labels／多波段另定契約；archive/shards index及canonical/viewer/debug保存選項 | 定義單位、無效值、z-depth vs range、可見性與known-model前提；物理波段須response/BRDF來源；簡單RGB換色、引擎unlit貼圖不能冒充光譜傳感器 |

## Challenge：最便宜的判別實驗與失敗條件

| 主張 | 替代解釋／失敗條件 | 最小檢查 |
| --- | --- | --- |
| 新材質／GI改善暗面物理 | 只是提高曝光、改了姿態／geometry、label clone污染反照 | 同state known-plane + material A/B；記光向/法線/runtime，mask不變，GI前確認label clone不參與可見光trace／shadow |
| format exporter無資訊損失 | polygon把洞填滿，BOP尺度錯1000倍，quat方向錯 | raster/RLE round-trip與hole fixture；已知点/90°pose project round-trip；failure不能completed |
| augmentation提升泛化 | 同scene泄漏、train/test背景或生成器不同、測試變簡單 | 固定heldout test與seed，比較有／無augmentation；parents不跨split，metadata列domain |
| 大量random frames可追蹤 | 每幀独立pose沒運動连续性、GT identity直接偷用 | 独立heldout物理sequence，first-layer僅合法input，遮擋／crossing／再出现評分；random mode不可标physicaltrajectory |
| 30FPS合成支持星上30FPS推論 | 渲染機GPU负載與星上CPU不是同件事 | 部署機端到端測時与queue/丟幀政策；別用99秒生成10秒影片當实时模型吞吐 |

## 尚未採用與保留限制

**Defer：**全量下載四資料集、購買／安装MATLAB、改用Mitsuba重建主世界、高階軌道force stack、AModal/depth/多波段與固定keypoints大型訓練。可把小Mitsuba reference研究當未来P3離線對照，但未證明必要，亦不能搶先取代現有runtime。

**Reject as default：**diffusion主星空、SAM2替代引擎GT、只保留亮／全入框正例、silent增强後沿用失效3D真值、手動oracle lock當真算法、拿資料集license覆盖所有CAD貼圖。

**未解／需查：**NASA論文split矛盾；資料release與論文相機／标籤變更；真實感測器response与標定來源；可讀外部資料上游資產權利。本輪未下載大包、未新建renderers、未做模型性能或正式trainer相容驗證。

研究模块已到 **Decide**；剩餘的是執行證據。建議下一步仍是 **P3 known-plane/material對照**，同時讓T1做有限sample接口；完成前不擴大合成量，也不把來源記錄標成project-validated新技術。
