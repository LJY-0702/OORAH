> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# SPEED-UE-Cube：生成方法與資料格式證據

查證：2026-10-14（Asia/Taipei）。Current module: Evidence。完成標準：生成與格式重要主張有本地論文／作者來源；下一步：整合到 BASTION 的 P3 與 training export 規格。不下載 44 GB 資料、不裝 MATLAB、不建立 UE 場景。

## Source inventory

**source-supported：**Ahmed et al., AAS 24-027, *SPEED-UE-CUBE: A Machine Learning Dataset for Autonomous, Vision-Based Spacecraft Navigation*, 2024。使用本地 [SPEED-UE-CUBE.pdf](../../../article/SPEED-UE-CUBE.pdf)，19 頁，SHA256 `427ec77cd681a43efebdea2becf1eb2b98e862d9c8153430fbb7fc96460081d9`。以下 p 指 PDF 實體頁。已讀全文，並視覺核對 p4／p6／p14 的相機、條件與軌跡示意。

| 精確位置 | 支持的主張 | 適用限制 |
| --- | --- | --- |
| p2 Introduction；p3 Dataset Generation／Unreal Engine Scene | UE5、C++ API、固定 3U CubeSat；30,000 隨機影像，80:20 train/validation；1,186 trajectory images | 已知單一幾何的 pose task，不是未知多物體 segmentation/tracking benchmark |
| p3 Actors；p4 Figure 2／Camera Effects | 場景採 1/10 scale、ECI；CameraActor、Sun DirectionalLight、Earth/Moon/stars StaticMeshActors；獨立透明雲球、Blue Marble surface、SkyAtmosphere | 論文未宣稱特定 Lumen／RTX／Path Tracer 路徑；不能拿 UE 名稱作物理光度驗證 |
| p4–5 Camera Effects | Point Grey Grasshopper 3 + Xenoplan 1.4/17 mm、1920×1200、水平 FOV 35.6°；target range 調焦並隨機擾動；film grain、chromatic aberration、vignette | 特定相機／顯示後處理；擾動 target range 有 oracle 成分，部署若無距離不可默認能作同樣對焦 |
| p5 Training Dataset Pose Labels；p6 Figure 4 | z∈[1.5,15]m 均勻，xy 保證全物體入框；SO(3) subgroup random orientation；observer altitude 700 km–GEO；Earth在／不在FOV各15,000 | 近距全入框 pose 樣本，不足以訓練入場、離場、遠距未知物 |
| p5–6 條件1/2與理由 | Earth→camera 與 Earth→Sun 角≤60°；boresight 與 camera→Sun 角≥75°。因缺 Earth albedo 照明與可見性，使用 ad hoc 門檻 | 非普遍物理定律；這些條件避免某些暗面，不是修復間接光／日食 |
| p6 Performance Analysis；p12 outlier review | 完全無法識別的黑／照明 outliers 定義為不可接受；仍可見特徵的難例保留。Figure9 reviewed hard cases 留在資料中 | 用於已知目標 pose；不能轉成 detection/tracking 一律丟棄暗面／失鎖幀 |
| p7 Figure6／p8 Table1／p11–12 Table3 | ODN→11 keypoints→EPnP；SPNv2比較使用 GT ROI crop | oracle crop 與全流程 detector 分開；未知幾何不能直接用這11點 |
| p12 Figure10描述；p14 Table4；p15–16 Tables5/6 | dynamics→UE image→CNN→error 的 open-loop；S³、1 orbit、5秒measurement interval、1,186 images；67°傾角使 target持續受光，camera手動跟隨 | 5秒取樣不是30FPS；手動target pointing非影像追蹤控制；高精度force models不等於已公开的生成器 |
| p15–17 Table7／Fig12 | trajectory分布由軌道决定，与隨機Earth背景50:50不同，離群誤差仍存在 | 提醒不能只用 random-image validation 評估序列；不承諾 UE domain 泛化優於所有 renderer |
| p18 Conclusion | semantic masks、depth fields 是 future extension；RPOD完整實作／closed-loop屬未來工作 | 不能把本文發布版寫成已附 segmentation/depth 或可直接运行整套closed-loop |

## 作者公開格式的可核對部分

**source-supported：**[作者 DATASET.md](https://github.com/tpark94/speed-ue-cube-baseline/blob/main/DATASET.md)，目錄樹：camera.json；train/images + train.json/validation.json；trajectory/images + test.json。頁面列完整資料44GB。本輪未下載正式包。

**source-supported：**[createCSV.m](https://github.com/tpark94/speed-ue-cube-baseline/blob/main/utils/createCSV.m)，lines6–12、52–87、107–112：讀 `filename`、`q_vbs2tango_true`、`r_Vo2To_vbs_true`，輸出 scalar-first quat、m translation、bbox與11 keypoints。bbox是投影STL所有頂點的 min/max，**不是可見 mask bbox**。STL cm→m；keypoint檔原單位m。

**source-supported：**[projectPoints.m](https://github.com/tpark94/speed-ue-cube-baseline/blob/main/utils/projectPoints.m)，lines12–15、41–65：`P_camera=t+R*P_target`，`R=quat2dcm(q)'`；可選distCoeffs、cameraMatrix。因此欄位名稱 `q_vbs2tango_true` 不能只靠字面決定 target→camera 方向。上述程式是 author preprocessing evidence；不是本輪實際驗證資料檔中的每筆數值。

**inference／BASTION mapping：**維持 canonical SI、body→world `xyzw`；export 時先求 `T_camera_from_body=T_camera_from_world*T_world_from_body`，再依對方旋轉定義轉換。用已知90°姿態與3D點重投影驗證，不只交換 quaternion 元素。未知物 candidate 的可見 mask box 繼續保存；若另出 projected full-model bbox，必須分欄。

## Decision card

**Adopt（inference）：**共用物理狀態→UE→模型預測／獨立評分的 seam；隨機 coverage + 獨立連續 trajectory test；幾何與光度問題分開；保留hard-case審查、pose與candidate評估分開。

**Adapt-and-test（inference）：**相機效應做版本化sensor profile，明示fixed/estimated/oracle焦距來源；獨立雲層／Earth反射僅在P3後依任務證據加入。采樣應標記Earth背景與Sun角度，但保留任務需要的陰影／失鎖domain；先known-plane與Landsat對照，再擴大場景。

**Defer／reject as default（inference）：**不照抄1/10研究尺度、1.5–15m、60°／75°、target always-in-frame、5秒間隔或GT crop；不把三體／GGM05S120×120全部變成當前前置。既有 persistent M2X 不重建為無背景方塊。

**License source-supported：**[SLAB官方SPEED-UE-Cube段落](https://slab.stanford.edu/projects/datasets)與[作者repo LICENSE.md](https://github.com/tpark94/speed-ue-cube-baseline/blob/main/LICENSE.md)聲明CC-BY-4.0。這不自動證明另外下載的全部CAD／NASA貼圖可按同條款再發布；BASTION先學方法，不導入其資產。

**project-validated：**本輪只讀本地PDF與作者原始碼，未跑MATLAB、未匯入正式包或驗證生成器。PURL主頁本輪讀取timeout，格式主張以作者repo作證。落地成功標準是schema/pose projection round-trip、獨立trajectory split與可定位的camera/material/render profile，而非畫面好看。
