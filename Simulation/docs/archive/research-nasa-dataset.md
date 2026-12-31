> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# NASA.pdf：SWiM 資料集證據與 BASTION 採用決策

更新：2026-10-14（Asia/Taipei）。目前模組：**Decide**。完成：完整閱讀 7 頁、視覺核對方法頁 3–4、結果頁 6 與討論頁 7，核對作者官方 repository／dataset card。缺少：BASTION 匯出與分布泛化實驗。下一步：做含多物體、空樣本與孔洞的 adapter round-trip，不先大量下載外部資料。

## Frame：研究問題與來源版本

問題：如何從 SWiM 學習未知候選物分割的資料生成、標註、切分與部署評估，同時保留 BASTION 持續世界的天文／運動一致性？停止條件：每個採用建議有可追溯證據、與本專案差異及驗收條件，不把作者結果當成本專案結果。

**source-supported：**使用者提供的 [NASA.pdf](../../../article/NASA.pdf) 實際題名是 *A New Dataset and Performance Benchmark for Real-time Spacecraft Segmentation in Onboard Flight Computers*，Jeffrey Joan Sam 等，arXiv:2507.10775v1，2025-07-14，7 個 PDF 實體頁；這是 Rice／NASA 合作的 SWiM，不是 PoseBowl 原始資料集論文。SHA256：`50bbe8ec2d14ce33794408365546eb24af3134d302f29871a24e3a917b996678`。（PDF p1 題名／作者／頁側版本；p7 References [1]）

附加 primary sources（2026-10-14 查閱，未下載完整資料，尚未固定遠端 commit）：[作者 GitHub README](https://github.com/RiceD2KLab/SWiM#readme)、[作者 HF dataset card](https://huggingface.co/datasets/RiceD2KLab/SWiM-SpacecraftWithMasks)、[repo LICENSE](https://github.com/RiceD2KLab/SWiM/blob/main/LICENSE)。PDF 與 released card 有差異時保留差異；無法讀取的 conversion 原始碼及 sample label 不當作已驗證。

## Evidence：生成方法與格式

以下表列皆為 **source-supported**，頁碼是 PDF 檔實體頁。

| 項目 | 論文實際方法／格式 | 精確位置與限制 |
| --- | --- | --- |
| 任務與 mask | 全 spacecraft 的單一二元輪廓；合併 Spacecrafts 的 body／solar panel／antenna；原先 PoseBowl 僅 bbox，以 SAM 2 生成 binary mask，再轉 YOLO contour polygon | p2 III；p3 III.A.1–2、Fig.1–2。SAM 2 是估計標註，不是 renderer 幾何 oracle；沒有聲明本資料具有多物體 track／depth／完整物理世界真值 |
| 影像尺寸 | PoseBowl Table I 寫 1024×1280；Spacecrafts resize 至 1280×1024（width×height） | p2 Table I；p3 III.A.2、Fig.2。生成資料尺寸與模型輸入不同：p6 Fig.5 模型輸入 resize 640×640×3，不能反推所有原圖都是 640 |
| 標註轉換 | PoseBowl YOLO bbox `(xcenter,ycenter,width,height)` → SAM 2 VOC `(xmin,ymin,xmax,ymax)` → binary mask → YOLO polygons | p3 III.A.1。論文沒有逐欄規定完整 label TXT、孔洞處理、多個斷開部件合併、輪廓簡化誤差；不能宣稱該 conversion 無損 |
| Method 1：剪貼擴增 | ESA/Hubble 與 Sentinel-2 背景，旋轉／flip／色彩／noise／blur；spacecraft scale 0.1–1.0、角度 0–360°／flip，生成 21,000 圖，僅 train | p3 III.B.1.a。作者承認部分 composite 不像真實影像，所以不放 val/test；這些 2D 變換不是連續世界物理模擬 |
| Method 2：TTALOS／Blender | TTALOS + Blender 渲染 3D spacecraft 透明底，隨機 pose、light、scale；再疊 Stable Diffusion 背景及光度／幾何／Gaussian blur 擴增 | p3 III.B.1.b 開始、p4 延續。2,450 背景按 8 類生成，背景 80/10/10 分割；前景使用 train 15、val 5、test 5 個 distinct renderings／designs。未給光照採樣分布、曝光／PSF 校準、軌道或星表天文一致性 |

**source-supported：**baseline 數量為 train 21,515、val 3,701、test 3,701，共 28,917；augmented 為 train 52,515、val 5,701、test 5,701，共 63,917。（p4 III.C.1–2、Fig.3）這些是作者規模，不是本專案最佳資料量。

**source-supported：**論文處理 PoseBowl 時轉 JPG（p3 III.A.1）；released HF card 的 How to Download 宣告 PNG 與對應 TXT，Directory Structure Note 為每 chunk 至多 5,000 files，可 flatten 成工具所需 layout。下載器能 sample／stream，毋須先抓全量。**inference：**發表處理步驟與發行副檔名不能互相替代；導入應固定 release revision 與實際 sample，不依 PDF 推測全部檔案結構。

## Challenge：不可直接照搬的結論

### 切分敘述有內部矛盾

**source-supported：**p4 Method 2 明寫 train 10,000、val/test 各 2,000 synthetic；III.C.2 與 Fig.3 的 5,701 數量也含這些新增資料。p7 VI 第一段卻說 baseline 與 augmented 的 val/test 都不含 synthetic，兩者不相容。不能宣稱此 benchmark 是完全真實影像測試。PoseBowl 本身的原始影像也有 Blender 合成，見 p2 II.A；所以 baseline 也不能簡稱 real-only。

**inference：**借用「按背景來源與陌生幾何切分」的原則，對 BASTION 明訂 `world_run`／所有 observer 同 split，另外獨立模型家族、背景來源／場景及 sensor domain；release manifest 的實際來源決定 eval domain，不用一句 synthetic-free 描述代替。

### 大量擴增不保證提升

**source-supported：**p6 Table II 四組 Dice 全為 0.92；Hausdorff v8 baseline/augmented 0.69/0.88，v11 1.07/0.74。作者也寫 augmented 不必然有 significant impact。**inference：**做 matched baseline／augmented ablation、保持相同 eval splits，別把「更大」直接判定為「更好」；目前 Table II 比較兩種 test 組成，不能單独歸因於訓練擴增。

**source-supported：**p5 V.A Eq.(1) 使用 Dice，Eq.(2–3) 是 symmetric maximum Hausdorff。**inference／未知：**Table II 的 Hausdorff 未清楚交代測量解析度、正規化／單位與無 mask 例的政策；不能把 0.69 當已證明的原始影像 0.69 pixel 邊界誤差。BASTION 應明訂 canonical pixel 空間、empty cases，另報小目標尺寸分桶與邊界／誤報指標。

### 星上實時條件是特定部署約束

**source-supported：**p1 I 定 CPU-only、RAM <4 GB、每張 <0.95 s；p6 V.B 將 Docker 限到 3 GB RAM、3 CPU cores。Table III 的 ONNX v8n/v11n 為 443.90–586.78 ms/image、模型 11.1–12.7 MB；p5–6 V.B 說使用 ONNX Runtime 與 quantization，但沒有充分列出 dtype／calibration／完整硬體匹配。論文對目標 UP board core 敘述亦需獨立確認，容器限核心／記憶體不等於相同處理器。

**inference：**能借鑑 latency／RAM budget 的評估框架，不能說 30 FPS 合成等於部署 30 FPS，也不能把 CPU 容器成績当實際飛行硬體成績。BASTION 部署選定後測端到端 preprocessing + model + postprocess 的 p50／p95／peak RAM。

### License 與來源

**source-supported：**repo LICENSE 是 Apache-2.0；HF card 宣告 apache-2.0。p3 方法用 ESA/Hubble／Sentinel-2，p7 References [16–17] 指向來源。**inference：**若導入第三方圖／模型，仍記每項來源、版本與 credit；不能由 repo license 自動推論所有原始 ESA／PoseBowl／Spacecrafts 資產皆同 license。此輪採用方法，未匯入資料。

## Model：BASTION 如何適配

**project-validated（既有證據，未重跑模型訓練）：**[persistent-world validation](../validation/persistent-world.json) 證明 BASTION P2 300 幀 RGB／mask／truth 同時刻、世界一次初始化；[訓練規格](TRAINING_DATA_SPEC.md) 記錄只有一個 Landsat、無空背景樣本。這是接口驗收，不是未知模型分割泛化結果。P3 物理材質與光照仍未完成。

**inference／worked example：**當前首幀 local label 1 取 `mask == 1`，為 7,168 pixels；它的 class 可映射 generic candidate，world identity 3101 留在 sequence metadata。保留 raster 原值，COCO RLE／二元 tensor 作 primary adapter；需要 YOLO polygon 時才轉 contour、rasterize 回 canonical resolution，比較 area／孔洞／connected components／IoU 與 box。若太陽能板有孔或分離 antenna，變成外輪廓會錯填孔洞；不能因 SWiM 用 polygons 就丟掉 renderer raster。這是示範規格，不是 exporter 已完成。

## Decide：採用矩陣與驗收

下表均為 **inference／工程決策**，尚未驗證訓練效益。

| 決策 | BASTION 行動 | 最小成功判準 |
| --- | --- | --- |
| **adopt：generic spacecraft whole-mask** | generic candidate class 与 stable identity／mask label 分開；部件標註只作額外任務 | 同圖多物體、N=0、遮擋 fixture，loader/exact raster round-trip；不合併不同實例 |
| **adopt：陌生幾何／背景 holdout** | scene/group split，加未見 model family eval；所有同世界 observer 同 split | split audit 無共享 run、預定 model/background group 無交集；清楚列 synthetic／composite／real domain |
| **adapt-and-test：擴增與 sensor effects** | P3 過關後，RGB noise／blur／曝光 profile；canonical world保留真天文，2D composite 僅補充 segmentation train domain | 保存 seed、source、renderer/sensor/augmentation profile；幾何變换同步 labels／K，3D truth不一致则禁作3D/track監督；與無擴增 baseline 同 eval 比較 |
| **adapt-and-test：YOLO export + edge benchmark** | 無損 raster 主格式，YOLO adapter 可選；先用輕量 CPU baseline 作成本比較 | contour raster round-trip，report edge loss；部署設備與端到端 latency／RAM、recall／Dice／boundary error一起記錄 |
| **defer：SD 主世界／SAM 替代 engine GT** | 不用 diffusion 背景代替正確星位／Earth／Sun；不把 SAM mask 替代已知合成几何真值 | 外部資料需要時，以標註來源與置信度區分 pseudo-label、人工修訂、renderer GT；真實影像 eval 另設 |

目前模組：**Decide**。缺少：adapter 與多樣化／real-domain benchmark 的實驗證據。推薦下一步：以現有首幀和孔洞／空樣本 fixture 完成一個 adapter round-trip，再按 held-out scene/model 分布生成 pilot。
