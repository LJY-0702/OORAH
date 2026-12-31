> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# SPEED+ 資料生成方法、格式與 BASTION 採用決策

日期：2026-10-14。Current module：Decide。缺少的完成條件：相機座標轉換、成像模型和跨域測試在 BASTION 的實作驗證。下一個動作：先做相機姿態與投影的 adapter golden case。

本地 PDF SHA256：`aaa88692a0be8d4b2d1be21c296b63342ae4235e603863e2776dfdafe75fbd6f`；此hash固定本輪使用的論文版本，不是外部資料ZIP的hash。

## 問題與邊界

**inference：** 要決定 BASTION 未知候選物偵測、分割與時序追蹤如何借用 SPEED+ 的生成和驗收方法；不把單一已知 Tango 的 6D pose benchmark 直接當成未知物體追蹤規格。本文只分析 SPEED+，並將「論文版本」、「現在發布的資料」及「本專案已驗證」分開。

## 來源與版本

| 來源 | 版本／定位 | 用途與限制 |
|---|---|---|
| [使用者提供的論文](../../../article/Speed+.pdf) | 15 個 PDF 實體頁，頁腳 1–15；p1 標示 arXiv:2110.03101v2，2021-12-09；2022 IEEE Aerospace Conference，DOI 10.1109/AERO53065.2022.9843439 | 主要方法來源。文中的比賽與 HIL labels 可用性是當時狀態 |
| [ESA 官方資料頁](https://kelvins.esa.int/pose-estimation-2021/data/) | 2026-10-14 查閱；Contents、Preview | 現在的目錄、影像格式與 HIL labels 更新 |
| [作者官方 baseline repository](https://github.com/tpark94/speedplusbaseline) | master，2026-10-14 查閱；README 2023-01-12 更新 | 宣布 HIL test labels 已發布；baseline code 與 dataset 授權不同 |
| [官方 preprocess.py](https://github.com/tpark94/speedplusbaseline/blob/master/preprocess.py#L56-L98) | json2csv，L56–98；_get_quat_bins，L110–130 | JSON 實際欄位與 scalar-first convention；本次未固定 repository commit SHA，實作時需固定版本 |
| [官方 utils.py](https://github.com/tpark94/speedplusbaseline/blob/master/src/utils/utils.py#L152-L215) | quat2dcm L152–182；project_keypoints L183–215；load_camera_intrinsics L254–260 | 判定旋轉方向與 distortion 順序的可執行來源 |
| [SLAB 官方 datasets 頁](https://slab.stanford.edu/projects/datasets)與[作者 SPNv2 repository](https://github.com/tpark94/spnv2) | 2026-10-14 查閱；SPEED+ 段、README 2024-01-30／2024-09-22 更新及 Installation step 4 | 原始 pose release 之外，另有公開 binary segmentation masks，不能由舊目錄缺項推論目前無 masks |

**source-supported：** 公開存檔是 [SPEED+ v2](https://zenodo.org/records/5588480) 的 `speedplusv2.zip`，約 16.9 GB，頁面列 MD5 `5cb3f44219054c49959e2009e597523b`。本次沒有下載整包，也沒有聲稱逐張核驗其內容；格式以官方目錄和官方 reader 交叉核對。

**project-validated：** 已閱讀全部 15 頁文字；另以 Poppler 完整渲染、視覺核對 PDF 實體頁 4–12，包含 TRON／Table 2、sampling／Figure 3、post-processing／Figures 5–6、Table 3–4、相機 Table 5、拒收 Figure 9 和 wireframe reprojection Figures 10–11。表格欄位不是只靠 OCR 判讀。

## 資料集真正解決的問題

**source-supported（PDF p3 §3、Table 1；p9 §6 Dataset Limitations）：** SPEED+ 是同一個 Tango 目標的單張影像 6D pose estimation 與 synthetic-to-HIL domain gap 資料集。論文準確數量是 synthetic 59,960 張，train 47,966、validation 11,994；lightbox 6,740、sunlamp 2,791，共 9,531 HIL。官方頁的 synthetic 60,000 是概數，不應覆蓋論文表格的精確值。Synthetic 為 80:20 分割，HIL 用作跨域測試。

**source-supported（PDF p3 §3；官方 README 的 2023-01-12 更新；ESA Contents）：** 論文時 HIL test labels 不公開，不表示現在仍無真值；2023 年官方已開放 lightbox/sunlamp labels。要保留資料 release/version 與標籤可用性，避免按舊論文誤讀新版資料。

**inference：** 可借用分域評估的方法，但 SPEED+ 沒有證明多目標 detection、instance segmentation、未知幾何或跨幀 tracking 的能力。BASTION 不應因此取消 negative frames、離場、遮擋、多物體和未見模型測試。

## 生成、取樣與品質方法

| 方法 | source-supported 證據與精確位置 | inference：BASTION 的採用方式 |
|---|---|---|
| 合成與 HIL 分工 | PDF p3 §3：OpenGL Optical Stimulator 生成 synthetic；TRON 機械臂、實體半比例模型產生 HIL | 先區分 synthetic-debug、synthetic-train、獨立 HIL／flight-test。換 renderer 設定仍不是實際照片 |
| 物理參考的照明 | PDF p3 On Realism：albedo lightbox 最大均勻 radiance 14 W/(m² sr)，参考 Earth albedo 0.3、solar irradiance 1366 W/m²；sunlamp nominal 1357 W/m²、近 6000 K、準直光 | 紀錄太陽直接光、地球反照、曝光與材料；這些數值是該設施條件，不能直接塞入 UE 無單位強度當成校準完成 |
| 獨立量測校準 | PDF p4 §4 TRON：KUKA telemetry + 12 Vicon cameras 聯合校準，近距離 mm／sub-degree label accuracy | 真值與 render 座標轉換需独立投影驗證；量測資料要附 calibration/uncertainty，不能當成無誤差 synthetic truth |
| 姿態與光向覆蓋 | PDF p4 Collecting；p5 Fig3／Table2：SO(3) uniform 用 subgroup algorithm；10,000 初始 poses 分成 10 組，每組 1,000；7 組 lightbox、3 組 sunlamp，lightbox 強度依軌道高度條件隨機 | 使用均勻 SO(3) 或經驗證等價演算法，不能獨立均勻 Euler angles；記錄 seed 與 sampler，量化 target-body 光向與姿態覆蓋 |
| 合成匹配驗收域 | PDF p7 Generating SPEED+ Synthetic images：synthetic position distribution 包含 HIL；Z 距離 U(2.25,10.0) m；使用校準相機 intrinsics；一半加 Earth 背景，再加 Gaussian blur/noise | 以 mission projected pixel size／照明／感測器範圍規劃合成，近距離 2.25–10 m 僅是 SPEED+ 範圍；BASTION 距離不可照搬 |

**source-supported（PDF p4 Collecting、p5 Fig3）：** HIL 機械臂受場地限制，target 固定位置、camera boresight 指向 target、target center 必須在視野內。作者展示 Cartesian／SO(3) 與 body-frame incident-light direction 的分布，並非只宣稱「很多張」就算 diverse。

**inference：** BASTION 分兩條抽樣軌：靜態 coverage sweeps 可用上述方法補罕見方向；追蹤序列必須保持連續軌道／姿態／曝光條件。不要為每幀重抽完全無關姿態或背景。按投影大小、SNR／對比、太陽相位角、可見比例與遮擋條件畫 coverage，對零像素目標保留理由，而不是只統計距離。

### 背景合成與相機效應：值得學，但不直接照抄

**source-supported（PDF p6 Post-Processing、Figs5–6）：** lightbox 用 pose-rendered binary masks 去除機械臂等，再換 OS starfield 或 Himawari-8 Earth 圖；Earth incident sunlight direction 只做近似匹配。加入 blur 及 zero-mean Gaussian noise。sunlamp 有 glare、surface glow、overexposure；不能同樣硬剪 silhouette，否則清除難例並洩漏精確形狀，因此保留模型周围發光區，對其它設施區域做 region fill。這是 HIL 後製方法，不是天文一致性解法。

**inference：** BASTION 的 persistent world 繼續用同一太陽／地球時間條件；背景隨機替换只可作明示的 augmentation domain。RGB 可加經校準或明示近似的 blur/noise/saturation/stray light；instance label 保持精確、無損、離散。像素 glow 可延伸到幾何 mask 外，不能把 glow 自動併入 instance silhouette，也不能從 mask 複合產生洩漏輪廓的黑／亮邊。

**source-supported（PDF p7 Manual Removal；p10–11 Figs8–9）：** 最後移除 mask 邊緣與模型不對齊、極端反光不可辨識、誤保留機械臂反射等樣本；保留某些 IR markers、mounting holes、glow artifact 並揭露限制。0.1° boresight error 在 10 m 可造成約 1.75 cm 橫向錯位。

**inference：** 加入 QA disposition 與 rejection reason，保存 rejected manifest 而非靜默刪除。針對 detection 應保留合理的暗目標、出界及無目標幀；SPEED+ 為 pose estimation 排除極端難例，不是 BASTION 排除所有難例的理由。

## 公開格式與 quaternion：adapter 要明確轉換

**source-supported（ESA Contents）：** 原始 SPEED+ pose release 的影像是 8-bit monochrome JPEG，1920×1200；資料夾為 `synthetic/images/`、`lightbox/images/`、`sunlamp/images/`；labels 是 JSON lists：synthetic `train.json`／`validation.json`，HIL `test.json`；共享 `camera.json`。這份原始目錄未列 instance-mask PNG、track IDs 或 sequence timestamps；這只能描述原始封裝，不代表現在沒有公開 masks。

**source-supported（SLAB 官方 datasets 頁 SPEED+ 段；SPNv2 README News 2024-01-30／2024-09-22、Installation step 4）：** 現在已有另外公開的 SPEED+ binary segmentation masks，入口是 [SPNv2 官方 repository](https://github.com/tpark94/spnv2)，README 連到外部 OneDrive 發布包並要求把 `masks` folders 放到對應 domain 下。此後續 mask release 要與 2021／2022 論文 pose release、2023 HIL pose labels 更新分開記錄，不應讓讀者以為當前無分割答案。

**source-supported（[SPNv2 論文 v6 §5.1 Dataset](https://arxiv.org/html/2203.04275#S5.SS1)，2023-08-17；[SPNv2 tools/preprocess.py L101–105、126–140](https://github.com/tpark94/spnv2/blob/main/tools/preprocess.py#L101-L140)）：** 後續論文明說額外製作 synthetic images 的 binary masks 來訓練 segmentation。官方 preprocess 按相同 `filename` 在 `domain/masks/` 讀 grayscale mask，用 `mask > 0` 求 bbox，再 resize 輸出；它不是本專案的 multi-instance integer ID map reader。

**unknown／inference：** 本次未下載外部 mask 包，不能宣稱已核對全部 domain 覆蓋、二元值、編碼或每張對齊。上述來源沒有交代發布 mask 的完整產生器、AA／threshold／幾何可見性處理，所以不把它說成已驗證的 renderer-derived exact silhouette，也不說 HIL 人工標註 masks 已確認。BASTION 可借 binary segmentation 作 auxiliary task；實際匯入要記錄 mask release/version／license／label origin，核對對應影像及像素值，轉成本專案無損標籤格式。

| 官方欄位／物件 | source-supported 意義／locator | BASTION inference 映射 |
|---|---|---|
| `filename` | 單張 JPEG 檔名，preprocess.py L78–82 | 保留原始檔名和 domain，另生成本專案 sample ID |
| `q_vbs2tango_true` | 4 元素 scalar-first quaternion；preprocess.py L110–124。utils.py L186 註明 VBS→Tango，L201–203 投影實際用 `quat2dcm(q).T` | 不只是改成 xyzw。先用官方 DCM 算 `R_camera_from_target = quat2dcm(q).T`，再按 BASTION active Hamilton xyzw 轉換；用 non-identity pose 的 3D landmarks 重投影驗證 |
| `r_Vo2To_vbs_true` | camera origin→target origin 向量，expressed in VBS/camera，m；utils.py L187 | 導出 camera-frame translation。它不是 GCRF 絕對位置，也不等於 BASTION observer-body-origin 的 relative_position_world_m |
| `cameraMatrix` | 3×3 K，utils.py L254–260 讀取，L212–213 投影到 pixels | 匯入數值、image size、軸與pixel-origin明示；不得用 horizontal FOV 代替全部 calibration |
| `distCoeffs` | OpenCV `[k1,k2,p1,p2,k3]`，utils.py L205–209 實際索引 | 相機 contract 擴充 distortion_model 與 coefficients；零 distortion 與未提供不可混為一談 |

**source-supported（PDF p5 Fig3 caption；p10 Appendix B、Table 5）：** camera C 的 Z 沿 boresight，XY 在 image plane。Grasshopper 3 + Xenoplan 1.4/17 mm；focal lengths 0.017513 m、pixel pitch 5.86 µm；radial `[-0.2238,0.5141,-0.1312]`、tangential `[-6.650,-2.140] × 10^-4`。Table 5 的垂直 focal-length 符號印成第二個 fx，按 description 讀，不把排版錯字變成兩個 horizontal fields。

**inference／unknown：** 物理 f/pitch 換算約 2988.5666 pixels，不應以這個推導值取代官方完整 `cameraMatrix` 的精確 principal point。PDF 和官方 reader 不足以證明像素中心與邊緣 offset 和 BASTION 完全相同；完整實際 JSON、影像 landmarks roundtrip 還要在 import 時驗證。本次不虛構 principal point。官方程式的 DCM＋transpose 方向比欄位名稱更可靠。

**source-supported（PDF p11 Appendix D；p12 Figs10–11）：** 作者以 camera calibration 和 pose labels 投影 Tango wireframe 到 lightbox／sunlamp 圖上，檢查影像與模型對齊。**inference：** BASTION 的姿態 adapter 應輸出同類 overlay 作驗收；target model origin 也需明確記錄，不能假設外部 Tango origin 必然等於本專案 COM。

**project-validated（本次 static contract inspection）：** [BASTION contracts/definitions.py](../../contracts/definitions.py) 的 state 是 SI、`quaternion_body_to_world_xyzw`；world frame GCRF。observation camera 為 `CV_X_right_Y_down_Z_forward`，pixel convention `top_left_edges_pixel_centers_half`，真值 `relative_reference=observer_body_origin_center_of_mass`。目前 camera schema 是 pinhole，没有 distortion／sensor noise 欄位。這證明需要 adapter／版本化成像擴充，未證明 SPEED+ 匯入已可運行。

## 實驗教訓與採用範圍

**source-supported（PDF p7 §5 Pose estimation CNNs；p8 Table3 footnote）：** KRN／SPN 的 baseline 直接用由 pose 算出的 GT bounding boxes 做 crop，省略 detector。Table3 中 KRN synthetic translation/rotation error 0.14 m／3.69°，lightbox 2.25 m／44.53°，sunlamp 14.64 m／80.95°。好看的合成及 synthetic validation 高分都不足以證明跨域能力。

**source-supported（PDF p8 Eqs1–4；p9 §6）：** 6D pose metrics 是 translation L2、quaternion angular error、normalized translation＋angular SPEED score；HIL scoring 加入該設施 calibration thresholds。這是同一個已知目標的 pose 指標與不確定度；不能用來取代 detection recall、false alarms、mask IoU 或 tracking ID metrics，也不能把它的 calibration floor 當本專案容許誤差。HIL 只是 flight-image surrogate；論文 flight comparison 僅 25 張同目標圖片。

**inference：** 把 perfect-crop pose experiment 標為 oracle auxiliary result；end-to-end pipeline 另測 detector→crop→pose。若未來做已知目標姿態估計，可採 3D keypoints＋calibrated projection＋PnP，同時保留 visibility／ambiguity，未知物體任務不強迫填虛構 canonical keypoints。

## 採用決策與可執行條件

| 決策 | 最小實作／success measure | review trigger |
|---|---|---|
| Adopt：跨域 split 與 provenance | 新增明確 domain、renderer/sensor profile、calibration ID、seed、split reason；同 sequence/world/camera views 整組分割；保留 HIL/flight test 不拿來 tune | 報告宣稱真實世界泛化或加入新域時檢查 |
| Adapt-and-test：相機 pose／distortion adapter | 世界真值維持 SI/GCRF/xyzw；另導出 CV camera_from_target transform。用 identity 與兩個 non-identity golden cases 對齊官方 keypoint projection，包含 distortion，先記容許投影誤差再驗收 | 新相機、resize、undistort、不同框架 quaternion library |
| Adapt-and-test：P3 物理成像與 QA | 正背面法線／材料／shadow correctness 優先；保留 direct light 與 albedo 來源；RGB sensor effect 與整數 mask 的幾何答案分離；量化 no-illumination vs missing-geometry、mask/RGB alignment、glare case | 引入 Lumen/RTX、AA、曝光或光學效果 |
| Defer：HIL 製作／domain adaptation | 先完成 loader 小規模 synthetic training；若獲得 HIL/flight validation再報 domain gap；style augmentation／DANN 只能作研究假設 | synthetic 到 held-out domain 誤差顯著或實際資料可取得 |
| Reject：直接照抄 benchmark 分布 | 不照搬單目標、always-in-view、2.25–10 m、GT crop、JPEG-only 或 random frame 80:20 split 為 BASTION 主規格 | 開始大量合成前檢查 mission/task coverage |

**source-supported（PDF p9 Appendix A；ESA Data；官方 README License）：** dataset 是 CC BY-NC-SA 4.0，baseline code 是 MIT。下載與匯入 SPEED+ 時需獨立保留資料授權、來源、版本、license notice；MIT code 不會使影像變成 MIT。自建 BASTION 資料學習方法不等於已匯入受限資料。

**inference：** 本篇最值得轉成 BASTION 待實現技術的是「校準相機／相對pose轉換、illumination coverage、RGB sensor effects、cross-domain驗收與拒收原因紀錄」。必要格式擴充先寫進資料規格與里程碑，之後實作；不能把研究採用決策標成 project-validated 成果。

Current module：Decide。已完成：方法／實際格式／授權／歷史版本差異的證據與採用決策。Missing：adapter golden cases 與 P3 physical/sensor validation。Next action：建一筆 non-identity camera_from_target 重投影 fixture，先阻止 quaternion 方向或 pixel convention 錯配。
