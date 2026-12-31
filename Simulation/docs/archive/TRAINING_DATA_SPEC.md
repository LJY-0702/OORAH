> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# 從訓練模型反推合成資料規格

新增的[線性HDR通道](P3_LINEAR_HDR_RESULTS.md)目前是少量native diagnostic，非訓練輸入預設，也非真值。普通資料仍讀RGB PNG、instance mask的R通道ID與JSONL監督；不能把PFM的relative engine scene values當已校準sensor radiance。只有明確設計新的影像適配／校準profile時才採用HDR，並記錄曝光、tone／normalization與split條件。

更新：2026-10-14（Asia/Taipei）。本文件是推薦規格，不宣稱已完成 exporter、Dataset loader 或模型訓練。不更換既有世界／模型／背景；保留目前原始資料，新增模型適配層。

四篇論文已納入：[DATASET_METHODS_REVIEW.md](DATASET_METHODS_REVIEW.md) 提供比較、來源与T1–T5採用卡。本文以下2026-10-14補充優先於只為單一已知衛星pose而設的外部格式，不改掉BASTION未知候選物目標。

P3本輪現況：[P3_APPEARANCE_RESULTS.md](P3_APPEARANCE_RESULTS.md)。來源normal/core PBR、灰色Lambert Earthshine与display response已實作，不等同完整radiometric calibration。一般solar-relative星光run為近似synthetic研究；gain20星位顯示run明示`catalogue_display_only=true`／`training_eligible=false`，training loader必須排除。兩種camera方向／物理真值／mask相同，亮度不同；Dataset/export adapter及正式訓練尚未實作。

目前模組：**Decide**。已完成：既有資料和官方训练介面比對、300 幀 mask／annotation 一致性檢查。缺少：可實際送入訓練的 Dataset adapter 與多樣化 dataset 驗收。下一步：先將現有首幀讀成 image + detection/segmentation targets，驗證 ID／box／mask round-trip，再做小批次；此工作可先於大量合成，P3 光照仍是正式畫質門檻。

## Frame：任務與資訊權限

既定方向是每顆衛星從自己的影像偵測、追蹤未知候選物，提取必要資訊後交第二層融合；目標真值供監督或評分，不能作部署的第一層輸入。推薦第一個資料任務為 **class-agnostic candidate detection + instance segmentation + temporal identity**，不強迫先辨識 Landsat 或某個已知型号。

這是任務規格，不等於已選 Mask R-CNN、YOLO 或特定追蹤器；追蹤可以先是非學習式 baseline，未必需要額外訓練 tracking network。單一 candidate 類別也不能保證辨認未見物體，仍需保留未見模型的測試。

| 任務 | 模型可用輸入 X | 監督／評分答案 Y | 目前是否具備 |
| --- | --- | --- | --- |
| 候選物偵測 | RGB frame；可選且明示的自身導航／相機 | class、可見 bbox | bbox 有；class mapping 與 exporter 待做 |
| 實例分割 | 同上，按選定架構取輸入 | 每個物體的二元可見 mask | 有 instance raster，可轉為 N 個 masks |
| 時序追蹤／重識別 | 時序影像、允許的時間與自身資料 | sequence、frame、track identity、可見／離場狀態 | ID／時間有；統一 sequence、跨視角規格與 loader 待做 |
| 距離／相對狀態估計 | 影像與可允許的相機／導航／多視角摘要 | 任務選定的 range 或相對狀態 | 真值有；需另外定 target、座標、單位與 loss |
| 二層融合／軌道估計 | 第一層預測摘要與必要影像，不預設所有影片集中輸入 | 關聯、狀態與軌道真值 | 真值來源有；payload／baseline 未完成 |

訓練程式常寫 `losses = model(images, targets)`；targets 是算 loss 的答案。推論時用 images 和允許的 inputs。不能把 renderer mask／目標 GCRF 狀態餵入 candidate detector 後當成星上影像能力。特殊 mask-conditioned 任務可另定，但須在訓練與部署皆有合法可取得的該輸入。

## Evidence：目前資料實際能提供什麼

**project-validated（2026-10-14）：**`outputs/p2-persistent-m2x-300-v3` 有 300 RGB／mask 和 300 observation records；逐幀從原 PNG 重算 mask pixels 與 bbox，全部吻合 annotations。唯一目標 ID=3101、mask_value=1；沒有完全空白的目標幀。visible pixels 範圍 4514–8888，bbox 寬 64–77 px、高 110–237 px。這是單物體、單 observer、10 秒短片，適合接口 smoke，不構成泛化驗收。

**source-supported：**`adapter/observer.py` 用 scenario object 順序建立 local label 1..N。世界 `instance_id`、mask value、class ID 是三種不同資料。mask 的紅色通道存 local label，0 為非候選物背景；Earth／星空也在 0，不代表畫面上沒有背景幾何。現有上限是每個 scenario 255 個目標，50 observers 不等於 50 labels；超過 255 需版本化擴充，不直接改掉舊編碼。

**source-supported：**[TorchVision 官方 custom dataset tutorial](https://docs.pytorch.org/tutorials/intermediate/torchvision_tutorial.html)，Defining the Dataset／Writing a custom dataset：每張影像對應 target dict，boxes 為 `[N,4]` XYXY、labels 為 `[N]`、masks 為 `[N,H,W]` 二元 mask；類別 0 留給背景。**inference／採用：**BASTION 可先以候選物 class=1 適配該介面，不表示所有架構 class 都從 1 開始。

**source-supported：**[Ultralytics segmentation dataset format](https://docs.ultralytics.com/datasets/segment)，Ultralytics YOLO format：每張影像對應 txt，每行 class index 加 normalized polygon 座標。**inference／限制：**不是把 PNG label raster 改副檔名成 txt；轉 polygon 需檢查薄板孔洞、斷裂輪廓與小物體的資訊損失。

完整 COCO RLE／MOT 來源查證見同目錄 `TRAINING_FORMAT_EVIDENCE.md`；該筆記提供精確來源位置與限制，exporter 尚未實作。

## Model：落盤格式与送入記憶體的格式不同

推薦保留 BASTION JSONL + 無損 raster 作主資料，再由 adapter 轉各框架。COCO／YOLO／MOT 是匯出格式，不是世界模擬內部真值格式，也不是全部任务都能只用一種格式。

| 內容 | 推薦保存格式 | 讀入訓練後 |
| --- | --- | --- |
| RGB | 無損 PNG 作 canonical training image；MP4 作觀看或明示壓縮域實驗 | TorchVision 範例為 float32 `[3,H,W]`、0..1；其他模型按其 preprocessing |
| 可見 instance mask | 原 RGB label PNG 可讀；新 export 可用單通道 uint8 label PNG，0 background | 對每個 label 做相等判斷，得到 uint8/bool `[N,H,W]` 0/1 |
| bbox／class | JSONL 主記錄；COCO JSON 或 YOLO txt 適配 | boxes float32 `[N,4]`，labels int64 `[N]`；按框架轉座標 |
| 時序與 identity | sequence manifest + JSONL；需要時另出 MOT-style gt | sequence-scoped track IDs、time、validity／visibility，不當語義 class |
| 物理狀態／來源 | 保留 worldstate、celestial、navigation JSONL 与 run metadata | 任務需要時才選成 supervised target；未用欄位不塞進 model |

MP4 是有損編碼，解碼 RGB 与 PNG 不完全一致；目前影片可視化已驗證，不代表每個圧縮後像素等於 canonical RGB。若正式部署接收壓縮影像，應明示建立該 domain 的 train/eval，保留 frame index／PTS 對應；mask 永遠不通過普通有損 H.264。

### 首幀的具體轉換

目前首幀：RGB=1024×1024、mask label=1、物體 ID=3101、可見 bbox=`[475,400,548,612]`、area=7168、range 約 35 m。bbox 使用右下排除的 XYXY，寬 73、高 212；area 是實際可見 mask pixels，不是 bbox 面積。

```python
# loader 的核心概念；不是已完成的 Dataset class
rgb = np.asarray(Image.open(rgb_path).convert("RGB"))
label_map = np.asarray(Image.open(mask_path).convert("RGB"))[:, :, 0]
binary_mask = (label_map == annotation["mask_value"])

image = torch.from_numpy(rgb.copy()).permute(2, 0, 1).float() / 255
target = {
    "boxes": torch.tensor([[475, 400, 548, 612]], dtype=torch.float32),
    "labels": torch.tensor([1], dtype=torch.int64),  # candidate class
    "masks": torch.from_numpy(binary_mask[None].astype(np.uint8)),
    "image_id": torch.tensor([dataset_unique_image_id]),
    "area": torch.tensor([7168], dtype=torch.float32),
    "iscrowd": torch.tensor([0], dtype=torch.int64),
}
# track_id=3101 另存於 sequence metadata，非 labels=[3101]
```

不要對 label map 除以 255 當分割 supervision；應先轉相等判斷。對多物體逐個 mask_value 堆疊 N 个 masks。N=0 時 detection target 為 `[0,4]` boxes、空 labels 和 `[0,H,W]` masks，不能捏造背景物體 box；實際框架／loss 對空樣本仍需 smoke test。

同一 bbox 转 COCO XYWH 為 `[475,400,73,212]`；YOLO detection 为 `class=0`、normalized center/size 約 `[0.499512,0.494141,0.071289,0.207031]`。這只是格式示範；YOLO segmentation 仍需輪廓而非這四個 bbox 數值。COCO RLE 適合保留孔洞／不連通區；每個物體仍各自有 class 與 ID。

train loader 的 RGB resize／crop／flip 必須同步處理 bbox／mask；mask 用 nearest，不能雙線性插值製造不存在的 label。若任務也使用 camera K／3D pose，更新內參与座標或限制 augmentation，不能影像翻轉後仍用原姿態作真值。

## Challenge：正式合成規格需要補哪些

以下為 **inference／推薦工程規格**，不是 source-supported 的最佳參數，也不是已驗證訓練成效。

| 規格 | 推薦第一版 | 目前缺口／成功判準 |
| --- | --- | --- |
| 幾何與時間 | 先沿用 1024²、30 FPS，原生相機、固定 K／timestamp 契約；訓練再適配模型尺寸與時序窗口 | 保持同幀 RGB／mask／truth 對齊，移機與多 observer 仍需驗收；不因框架範例就改成 640 |
| 物體尺寸／種類 | 分桶記錄投影尺寸，包含小／遠、大／近、薄板、碎片、陌生形狀與姿態 | 當前只有 Landsat；bbox 比較大。單像素／次像素需獨立點目標標籤政策，不假設 instance masks 足夠 |
| 時序與背景 | 單物體、多物體交叉、遮擋、入境／離境、再出現；Earth／星空／雲／亮背景／暗背景 | 加 empty／hard-negative；既有事件錄影會選掉空背景，training 模式需另取負樣本而不改觀看規則 |
| 成像與可觀測性 | 先完成 P3 材質／正背面／光向；之後明示 blur、PSF、曝光、noise／壓縮 domain 與參數 | current RGB 不是 sensor RAW。幾何 mask 可存在於暗面，不等於可觀測；保留此真值並另記可觀測性／品質，不默默刪掉困難幀 |
| 切分与評估 | 依獨立 world-run／seed／scenario group 切 train/val/test；同世界所有 observer 在同 split；另留未見 3D models 測未知目標 | 不將同段 300 幀隨機切成三份。先訂偵測／分割／tracking 指標與空背景誤報，不只看 training loss |

無目標與全遮擋不同：detect/segment 無可見物時不給有效 box；sequence truth 保留存在性與 identity，供 tracking 評分，不能補上想像輪廓當可見 mask。現有 mask 是 visible mask，不是 amodal、depth 或每個部件 label；這些任務需要新的明示輸出，不假裝已有。

class-agnostic 候選物可以標成一類 candidate，model type／shape family 作評估 metadata。semantic class label、persistent identity、local mask_value 必須分開。跨 observer 的 world identity 可以作 supervision，但不得把它當部署能直接取得的目標 ID。

全體 train examples 不能因「只有目標入境才錄影」而只包含正例；負樣本涵蓋雲／星點／地球邊緣等可誤報背景。具體比例依 pilot 的誤報／召回與資料覆蓋決定，不凭空指定保證有效的張數或百分比。

## Decide：保留什麼、改什麼、先做什麼

**保留：**現有持續世界、模型背景、精確 mask 与物理 JSONL。黑色-looking label PNG 不需要重新合成，训练也不需要彩色預覽。

**新增（尚未實作）：**versioned training manifest，宣告 image、labels、sequence、frame／time、class mapping、mask mapping、split group、render/sensor profile、schema／units／frame conventions；Dataset adapter；可選 COCO RLE／MOT／YOLO exporter。inputs 與 supervision 分開，reader 必須只暴露任務允許資訊。

**儲存模式：**research canonical 保存 RGB／mask／核心 annotations 与 provenance；MP4 可選。viewer 模式可保存影片與真值但不能無條件刪除未另存的精確 labels。debug mode 才完整保存 queue／ACK／逐幀 renderer manifests／logs。合併大量小檔可用 shards／archive 与 index，但不要求先複製整份 PNG、COCO、YOLO 各一套影像；优先共用來源以節省空間。

**最小驗收：**先用已驗證首幀以及多物體／空樣本 fixture 做 loader/export round-trip：mask pixels／boxes／ID／class／shape 相同；一個框架實際 forward/loss smoke 後再扩大合成。首幀小例子不等于完成多物體、空樣本或訓練驗收。目前並未安裝訓練框架或啟動训练。

**回顧觸發：**指定了不同模型／任務、目標小到沒有 mask pixel、GT/RGB 錯位、空樣本 crash、未知模型測試失败或真實影像 domain gap 明顯時，回到對應規格與判別實驗。先修物理／標註缺口，不把換檔案格式當成修好資料分布。

## 四篇資料集引入的訓練格式與生成補充（待實作）

本節為 **inference／採用規格**，來源位置及外部格式限制在[四篇比較](DATASET_METHODS_REVIEW.md)與各證據卡；新schema、exporter、training未實作。

### 標籤語義与匯出契約

| 欄位／格式 | 明確要求 | 對應來源與驗收 |
| --- | --- | --- |
| `class_id`／`track_id`／`mask_value` | class是candidate類別；track是sequence內persistent identity；mask是當前image label；不得混用 | SWiM whole-spacecraft mask；已知pose資料不能取代多instance identity。N=0、多物體、孔洞與斷開件fixture |
| `visible_bbox_xyxy`／`projected_model_bbox_xyxy` | 前者原樣保留為visible mask半開框；後者可選、由完整geometry投影，另宣告clipping。不因外部YOLO/pose code用projected box而覆蓋visible box | SPEED-UE-Cube createCSV是投影STL box，SWiM contour與SwissCube bbox_visib是其他來源；同state分別核對 |
| COCO RLE／raster | canonical無損，逐物體二元mask或local label图；RLE JSON與所選trainer相容性實測 | 薄太陽能板／antenna holes、disconnected components encode/decode逐像素相等；不以IoU≈1替代exact mask |
| YOLO export | 正規化polygon是可選派生格式；保存轉換器／簡化／輪廓誤差與annotation source | SWiM用polygons不證明無損。rasterize回原尺寸比較area、holes、邊界、connected components，report loss或reject不silent |
| SPEED-like／BOP-like pose | 可選known-model task；camera-relative transform與body↔model origin/basis明示；SPEED-style scalar-first，BOP model→camera R／mm t | 一個known90°pose＋3D point projection round-trip，不得只把xyzw改wxyz；BOP meter×1000且frame/origin同步 |

`annotation_source`至少分renderer_geometry／manual／pseudo_label／derived_projection；SAM2等估計不能和engine GT混標。`existence`、`geometric_visibility`、`photometric_observability`与`quality_status`分開，unknown可用但需理由。visible pixels/bbox area不是遮擋比例；若要occlusion fraction先額外建立可信amodal投影分母，否則unknown。

### generation profiles 與split

兩種生成profile並行：**coverage_random**按可記錄分布取樣pose/illumination/range、可重用同一持續世界，但獨立圖不可標連續運動；**physical_sequence**繼續用同一clock／world進行動力學與錄影。時間步長與FPS各自宣告，不把SPEED-UE的5秒trajectory interval轉成30FPS影片而不插入真实state。

Random orientation可採SO(3)均勻方法并記實作與seed；不要獨立均勻Euler角而宣稱均勻旋轉。range除SI值與可選range/characteristic_length外，必須記projected size／visible area bins，對小候選物成效分層。保留Earth in/out FOV、Sun/view角、illumination/eclipse、material/model family、sensor domain與pointing source；不copy論文範圍作通用門檻。

所有同world observer与切出的clips同`split_group`；同原圖的crop/composite/augmentation繼承parent split。另設novel-geometry family與獨立real/HIL domain eval，synthetic/composite/real/HIL分標。來源不足不能自稱real-only；SWiM論文p4/p7內部矛盾已保存。

暗面／完全失鎖／空場景不一律拒絕：schema/capture corruption必須failed；物理上存在但不亮可以保留為困难／低可觀測樣本；known-model pose训练可配置excluded但存reason與counts，不能從tracking eval删除。recording policy与negative-sample policy分開，保留觀看事件截尾需求。

### sensor／相機 profile 與評估

camera profile以K与image dimensions為準，另記horizontal/vertical/diagonal FOV、distortion模型／coefficients。SwissCube sample K推得水平約80.241°、對角100°，因此不把論文100°直接填水平FOV。pixel origin／center、crop/resize K及body↔camera mount均寫清楚。

focus/exposure来源分fixed／estimated／oracle；shader grain/blur/vignette只是已標註的augmentation，不算sensor calibration。flare/glow/PSF可出現在幾何mask外，不能以mask直接裁掉RGB再宣稱相機原圖。render/asset/sensor版本与參數要可重現；frame instantaneous GT與exposure-integrated RGB的時間政策另定。

先用已驗證geometry+light profile作canonical，之後以matched-state variants做augmentation ablation並用不變heldout eval判斷；不凭空承諾增加資料一定改善。metric按任务報：candidate召回／空場景誤報、IoU/Dice与小目標桶、identity switches/reacquisition与track評估、known-pose才有rotation/translation error。GT ROI與predicted ROI端到端結果分報；CPU model p50/p95 latency/peakRAM與UE渲染負載分開記。

資料集規模／train比例／光度阈值需pilot後定，不以四篇張數作硬目標。**下一步：T1有限fixture loader/export；P3原模型材質／known-plane照明驗收繼續優先。**
