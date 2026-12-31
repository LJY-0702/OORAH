> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# SwissCube 資料集：生成方法、格式與 BASTION 採用決定

更新：2026-10-14（Asia/Taipei）。目前模組：**Decide**。已完成：10 頁本機論文閱讀、生成方法／實驗表完整頁視覺核對、官方資料與 loader 格式核對。缺少：BASTION 的物理光照／相機姿態轉換實驗。下一步：先建立同姿態、同光向的材質與 Earth 反照小樣本，再做 BOP export round-trip。

本文件只分析 SwissCube；所有頁碼為 PDF 實體頁，非網頁列號。**source-supported** 表示原文或官方程式的直接證據；**inference** 表示採用建議或計算推論；**project-validated** 表示本機已完成的檢查，不等於 BASTION 已具備該渲染能力。

## 研究卡與來源版本

決策問題：SwissCube 哪些方法能改善 BASTION 的成像、尺度分布與訓練格式？用途是修改 P3 與 training export 規格；不是直接換掉 Unreal 或下載整份資料集。停止條件：生成、相機、標註、split、限制與工程決定都有來源與驗收方法。

| 來源 | 版本／核對位置 | 用途與限制 |
|---|---|---|
| [本機 Swisscube.pdf](../../../article/Swisscube.pdf) | Hu et al., *Wide-Depth-Range 6D Object Pose Estimation in Space*，arXiv:2104.00337v1，2021-04-01，10 頁；SHA256 `fdeb882ccb91d06ab73fb24df3c0d9578f067b9ccd1ed4d8bbb6123288d670f9` | 生成設定是 p.6 §4.2；算法、實驗與限制見 p.3–8。 |
| [EPFL CVLab 官方 repo](https://github.com/cvlab-epfl/wide-depth-range-pose) | `master`，2026-10-14 查閱；README Overview／How to Use／Notes | 官方 loader／config；README 指出發布模型調參後與 paper 版本性能不同。未固定完整 commit，實際 import 前應鎖 revision。 |
| [官方資料發布](https://huggingface.co/datasets/EPFL-CVLAB-SPACECRAFT/SwissCube/tree/main) | `main` 頁顯示 revision `5706f19`；sample `training/seq_000001/000000` 顯示 `9bd5812`，2026-10-14 查閱 | 核對公開 sample 與 card；未下載完整 13 GB，沒有驗證整份 manifest 數量。 |
| [BOP 官方格式](https://github.com/thodan/bop_toolkit/blob/master/docs/bop_datasets_format.md) | `master`，2026-10-14；Camera parameters／Ground-truth annotations／Coordinate systems／Units | 說明 BOP 欄位、座標與 mm 單位；BOP 可選欄位不等於 SwissCube 實際都發布。 |

## source-supported：生成技術與取樣

| 證據 | 精確位置 | 可以學習的方式／原文限制 |
|---|---|---|
| 用原始 CAD 建出各機械部件，包含太陽能板、天線、螺絲，逐部件指定材料參數。 | p.6 §4.2 左欄首段；p.3 §2 末段、Fig.4 | 精確 shape 與分部件材料，不是只給整顆衛星同一色。論文沒有列各部件的完整 BRDF 數值、粗糙度／折射率或直接可複製的 shader 設定。 |
| 使用 Mitsuba 2 光譜光傳輸，包含 GI；強調太陽與地球在衛星表面的 glossy reflection。 | p.6 §4.2 左欄第 1–2 段；Fig.7 | 地球不只作可見背景，也影響目標照明。原文未提供每圖 samples-per-pixel、收斂門檻或渲染時間，不能推論即時性能。 |
| NASA VIIRS 地表與大氣資料形成六波段 spectral texture，含典型雲層；太陽使用大氣外太陽輻照光譜；最後輸出 RGB。 | p.6 §4.2 左欄第 2 段 | 光譜 reference 可作校核。但這是 RGB 訓練集，不是六波段影像訓練集；論文未指定 VIIRS 產品 ID／日期與完整 texture 轉換程式。 |
| HYG 約 120K 天體的位置與亮度作背景，作者刻意提高天文背景亮度來增加多樣性。 | p.6 §4.2 左欄末段接右欄首段 | 明確分開物理亮度與 augmentation。不能以資料集的星空可見程度作真實曝光的證明。 |
| SwissCube 約 700 km 高度、observer 稍高軌道；sequence 改變相對速度、距離與角度。camera 標稱 FoV 100°；距離均勻覆蓋 1d–10d，d 是不含天線的衛星直徑。 | p.6 §4.2 右欄，Fig.7 | 有連續序列與尺度覆蓋；沒有發布在 paper 的 FPS、時間戳、完整初始軌道元素或傳感器噪聲公式，不應虛構。 |
| 500 個 scene，每個 100 frame，共 50K；400 scene／40K train，100 scene／10K test；1024² render，網路讀入 512²。 | p.6 §4.2 右欄末段 | 按 scene 分割而非同段相鄰幀隨機拆分。paper 此段只有 train/test；官方發布另有 validation，比例需實際 manifest 核對。 |
| 地球陰影內幾乎全黑的配置被檢出並刪除。 | p.6 §4.2 右欄距離段末句 | 這是 known-object pose 資料選擇，不代表 BASTION 的偵測／失鎖任務也應刪掉夜側。 |

**source-supported：**任務是「已知 rigid object 的 RGB → 3D rotation + translation」（p.3 §3 首段）。這不能直接證明未知物體、多類偵測、跨目標追蹤或開放集合識別能力。p.8 §4.3 的真實影像來自 laboratory mock-up + OptiTrack，20 張有 pose 的真實影像用於 fine-tune，Fig.11 是定性例子；不是太空實拍 test，也沒有證明所有模型僅需 20 張就能跨域。

**source-supported：**p.6 §4.2 的 near／medium／far 為 `[1d,4d]`、`[4d,7d]`、`[7d,10d]`；p.7 Table 2 的作者模型 ADI-0.1d accuracy 是 65.2／48.7／31.9，總體 47.9。p.8 Table 4 的 3D loss 相對 2D loss，far 增益 7.9 個百分點，大於 near 的 0.6。這支持分尺度報告與對 pose loss 做尺度檢查，不是對 BASTION 模型效果的保證。

## source-supported：公開格式與 loader

sample 路徑：[training/seq_000001/000000](https://huggingface.co/datasets/EPFL-CVLAB-SPACECRAFT/SwissCube/tree/main/training/seq_000001/000000)。其下實際列出 `rgb/`、`mask_visib/`、`scene_camera.json`、`scene_gt.json`、`scene_gt_info.json`。根目錄有 `models/`、3D bbox JSON 及 training／validation／testing TXT。沒有在此 sample 看到 depth 或完整 silhouette `mask/`；`depth_scale: 0` 不能當深度資料存在的證據。

| 資料 | 實際官方證據 | BASTION 適配需求（inference） |
|---|---|---|
| RGB 與索引 | [dataset.py](https://github.com/cvlab-epfl/wide-depth-range-pose/blob/master/dataset.py)，`BOP_Dataset.__init__`／`getitem1`：TXT 列相對 RGB 路徑，OpenCV 讀 BGR(A)。[config](https://github.com/cvlab-epfl/wide-depth-range-pose/blob/master/configs/swisscube.yaml) `DATASETS` 設定 split 與 mesh 路徑。 | 影像與 supervision 分離；reader 明示 BGR→RGB，保留序列 ID／本機 timestamp，不從資料夾順序猜時間。 |
| 相機 | [scene_camera.json](https://huggingface.co/datasets/EPFL-CVLAB-SPACECRAFT/SwissCube/blob/main/training/seq_000001/000000/scene_camera.json)，frame key `1`：`cam_K` row-major，fx=fy=607.5730322397038、cx=cy=512，`depth_scale=0`。 | resize 同步改 K；不把 paper FoV 數字直接當 UE horizontal FoV。 |
| Pose | [scene_gt.json](https://huggingface.co/datasets/EPFL-CVLAB-SPACECRAFT/SwissCube/blob/main/training/seq_000001/000000/scene_gt.json)，每 frame 是 instance list，`obj_id`、`cam_R_m2c`、`cam_t_m2c`。[utils.py](https://github.com/cvlab-epfl/wide-depth-range-pose/blob/master/utils.py)，`get_single_bop_annotation` 讀入 K/R/T；`draw_bounding_box` 用 `K (R p_model + t)` 投影。 | object model→camera 轉換需明示；世界位置與 body quaternion 不能直接改欄位名。BOP 官方 Units 規定 mesh 與 translation 為 mm；BASTION SI m 出口乘 1000，旋轉維持無單位。 |
| 可見 mask | `utils.py` 的 `get_single_bop_annotation` 讀 `mask_visib/%06d_%06d.png`，第一部分 image ID、第二部分 GT list index；`mask_vis==255` 轉成 merged label 1..N。 | 現在的紅通道 local label 可等值判斷，export 每物件成單通道 0/255 二元 PNG；不能直接把 `(1,0,0)` 原圖交給這個 loader。不是 depth、amodal 或部件 label。 |
| bbox | [scene_gt_info.json](https://huggingface.co/datasets/EPFL-CVLAB-SPACECRAFT/SwissCube/blob/main/training/seq_000001/000000/scene_gt_info.json)，sample frame `1` 是 `bbox_visib: [0,329,694,653]`；BOP 格式規定 XYWH。 | BASTION XYXY 右下排除轉 XYWH；可見 box 與 3D bbox 投影 box 分開。不可由這份 sample 宣稱完整 `visib_fract`／`bbox_obj` 已有。 |

**source-supported：**[poses.py](https://github.com/cvlab-epfl/wide-depth-range-pose/blob/master/poses.py) `transform` 用 nearest warp mask，並以 `remap_pose` 更新 K/R/T；`remove_invalids(min_area=10)` 去掉小 mask；`dataset.py` 在 training 中無有效 target 時重抽樣。**inference：**BASTION 的候選偵測不能照搬這種重抽空幀，否則會丟掉負樣本與小點目標；pose-only loader 可以明示 minimum-area profile。

**source-supported：**BOP 官方 Coordinate systems／Units 規定右手系、OpenCV camera 看向 +Z、模型／translation mm。**inference：**UE 左手 Z-up 與 BASTION camera/body 各框架需經過明示 basis transform；驗證 `det(R)=+1`、旋轉正交、可見點 Z>0，以及 keypoint projection 對齊 raster，不能只核對 JSON 可讀。

## project-validated：這次實際核對到哪裡

本機 PDF 共 10 頁已讀；p.6 的完整左右欄、Fig.7，p.7 的 Fig.8／Tables 2–3 已渲染並視覺核對，跨欄文字接續確認無誤。PDF hash 如來源表。沒有執行官方訓練、完整下載資料集或對其 mask pixels 重算。

以 sample K 與 1024² 的 pinhole 公式，本機計算 horizontal／vertical FoV `2 atan(512/f)=80.2414804171°`，diagonal FoV `2 atan(sqrt(2)*512/f)=100°`。**inference：**paper 的 100° 可與這個對角 FoV 相容；paper 沒明寫 orientation，因此匯入時以 K 為準，保留這個推論而不冒充原文定義。

具體 pose 單位例：sample `cam_t_m2c=[6.31409,-18.97709,319.447964]` mm，轉 SI 是 `[0.00631409,-0.01897709,0.319447964]` m。這只是官方 record 的換算，不是 BASTION 已完成姿態 exporter 的驗收。

## inference：採用決定與可執行驗收

| 決定 | 最小實作／驗收 | 支持範圍與回顧觸發 |
|---|---|---|
| **adopt**：尺度分桶與 scene-level split | manifest 加 `scene_group_id`、距離、目標尺寸定義、`range_over_diameter`、投影 bbox pixels；同世界／相同軌道 realization 多 observer 同 split。每桶報 count、遮擋／光照分布與任務指標。 | 1d–10d 是 close-range pose 設定；BASTION 遠距與次像素桶另定。不要把一顆 Landsat 複製 50K 當多樣化驗收。 |
| **adapt-and-test**：部件材料＋Earth illumination | 先灰色已知法線平面，分別 direct Sun、Earth indirect、self-shadow；再太陽能板 front/back、MLI／金屬。固定 geometry/light/exposure，以離線高品質 reference 核對亮度關係與反射，記 runtime 渲染設定。 | Unreal GI／RTX 開關不等於 Mitsuba spectral equivalence。若背面 missing geometry，先修 mesh／法線與材質，不能用補光掩蓋。P3 目前仍未驗收。 |
| **adapt-and-test**：BOP pose adapter | 保留 canonical PNG＋JSONL，export `scene_camera`、`scene_gt`、`mask_visib`、PLY／mesh identity、split TXT；同一 frame 比較 mask area、box、ID、m→mm→m 與 keypoint reprojection。 | obj_id 是模型 identity，GT list index 是當幀 instance；需要另存 persistent track/world ID。BOP 不取代時序 truth。export 尚未實作。 |
| **adapt**：暗幀與增强 profile | 所有陰影／失鎖幀保留 canonical state，記 `geometry_visible`、illumination/observable quality、exclusion reason；pose subset 可篩選但保留索引。天文增亮另記 augmentation gain/profile。 | 明亮星空與剔除 eclipse 不能默認為研究測試分布；不能把 dark-but-present target 標成 world absent。 |
| **defer**：完整光譜 renderer 遷移與照搬網路 | 先小規模 reference／對比，確認 sensor spectral response／曝時等需求後才評估是否需全面 spectral。保留 3D pose/keypoints 可供將來 wide-scale loss 實驗。 | 論文未提供完整 sensor PSF/noise/exposure/fps；不為研究一篇 paper 重建整個 engine。官方預訓練是 known SwissCube pose，不直接作未知物體主模型。 |

授權記錄：**source-supported**，HF dataset card 顯示 `license: mit`；[程式 LICENSE](https://github.com/cvlab-epfl/wide-depth-range-pose/blob/master/LICENSE) 開頭限制為 non-commercial，包含保留 notice 的條件。兩者範圍不同。**inference：**本次採用方法與格式，未搬入程式／模型／資料；日後實際匯入分別保存資料、code、CAD／texture 來源與授權，不把 HF tag 當全部素材的統一授權。

目前模組：**Decide**。缺少：P3 材質／Earth 反照與 BOP exporter 的 project validation。下一步：用同姿態灰平面與太陽能板小樣本判別光照，再將現有首幀做 BOP 格式 round-trip；這兩項成功後再擴大資料量。
