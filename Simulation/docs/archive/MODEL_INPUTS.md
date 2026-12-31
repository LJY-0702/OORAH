> 歷史／專題證據：不是現行工作計畫。來源：tag `archive/local-alpha`（2026-10-13），2026-11-05 搬入 archive。現行要求依根目錄 01／02／03。

# 模型輸入建議：影像追蹤、狀態／軌道估計

Current module: Decide. Missing: 使用者確認受訓模型的輸入契約與任務。Next action: 以影像序列＋時間＋相機＋自身導航作第一個候選契約。這是建議，不是已接受或已訓練的模型。

## 使用者已修正的方向

第 12 輪已確認第一層輸入：未經背景消除的 RGB 原圖＋observer 自身導航／姿態真值；不包括目標世界真值。cam raw data 不指感測器 RAW。保留可合成／比較不同波長及其他 input 的接口，具體通道尚未實作或選定。

第 11 輪：背景演算法只負責候選偵測；辨識模型使用相機來源資料。提供可插拔的分離／合併路徑供比較，不默認辨識需讀背景消除後的像素。cam raw data 是否指原始 RGB 或感測器 RAW 尚未確認。地球、雲、日、月與星空已確認為背景。

使用者已確認：星上第一層執行真實影像演算法；目標真值僅供訓練監督／評分，不作部署輸入。具體 baseline、模型接入與二層接口仍待確認。

第 9 輪已確認內建 baseline＋可替換接口：先用簡單或成熟輕量技術，偵測／追蹤／特徵提取可獨立刪改，效果由後續驗收決定。尚未選定模型／函式庫；未知類別目標與漏檢處理需求仍待確認。

2026-10-13：改為兩層處理。各星第一層限縮必要範圍、資訊與特徵，只傳處理後資訊及必要影像／影片給地球或主腦做第二層計算；不集中輸入全星座完整影片。以下原先的影像／導航建議適用於第一層候選輸入，不再作為第二層全量輸入建議。

**Inference（候選，未確認）:** 星上輸出可包含本地 track ID、時間／觀測者 ID、視線方向或像素位置、可見／遮擋置信度、量測誤差、外觀特徵，以及必要 ROI／短片段；地面處理跨星關聯、状态／軌道與不確定性。局部 ID 不是跨星真值 ID；像素運動不是公尺速度；不同第一層特徵能否互相比較仍需定義與驗證。ROI 需保留在原影像的位置與縮放／相機幾何，避免裁切後丟失觀測方向。

世界真值可作訓練監督與評分，不得默認作第一層部署輸入。離線保存完整影像供訓練／除錯，與模擬星上實際傳出的資料須分開記錄；是否保留、抽樣與容量政策尚未決定。沒有採用真實星上硬體／通訊規格，沒有兩層模型效果證據。

## Inference：BASTION 的候選契約

輸入 X：RGB 時序、逐影格 epoch／時間戳／時間差、相機 K 與相機相對觀測者的姿態、觀測者位置／速度／姿態／角速度，以及導航來源與可用誤差資訊。若相機世界姿態可在實際部署中取得，可一併提供或從自身導航與安裝姿態求出。所有向量須記錄座標系與單位。

多觀測者擴充：每路提供相同種類的輸入，保留 observer_id、時間對應、資料是否缺失與各自導航；不能把不同時刻影像默認為同步。先建立單觀測者 baseline，再評估跨觀測者輸入，不先假設需把 50 路全塞進同一訓練樣本。

監督 Y：目標位置／速度、距離／相對速度、實體 ID、存在／可見狀態、mask／bbox 及任務需要的軌道標籤。目標真值不能作為希望模型估計同一量時的默認輸入。若實際部署有測距感測器，測得距離可另成輸入；它與模擬距離真值不是同一契約。目標初始框／query point 只有在明確定義「已給定初始目標的追蹤任務」時才加入，不能默認偵測器已知道所有真值 ID。

保存完整可變長事件片段，保留遮擋期間與原始時間戳。訓練時可採滑動窗口及跨窗口狀態；窗口長度依運動量、遮擋時長、角度變化與模型記憶體量測決定。錄影返回窗口不是模型輸入長度；現有未確認的 10 秒建議不能當成充分軌道資訊的保證。

## Source-supported：參考與限度

Nikita Karaev 等／Meta AI Research、Oxford VGG，[CoTracker3 官方 README](https://github.com/facebookresearch/co-tracker)，檢視日期 2026-10-13，Quick start / Offline mode / Online mode：以 video tensor 輸入，輸出點軌跡與可見狀態；online API 接續處理 chunks。此例支持以時間序列及跨窗口處理追蹤，不提供公尺速度或衛星軌道估計，未採用其實作／模型，未複製程式碼。

Orekit contributors，[Orekit 12.1.3 IodGauss API](https://test.orekit.org/site-orekit-12.1.3/apidocs/org/orekit/estimation/iod/IodGauss.html)，estimate 方法：angles-only 初始軌道估计使用多時刻角度觀測；[13.1.4 AngularAzEl 使用列表](https://www.orekit.org/site-orekit-13.1.4/apidocs/org/orekit/estimation/measurements/class-use/AngularAzEl.html) 列出三角度觀測的估計介面。這是可觀測量與時間資訊的參考，不證明任意短影片有唯一或精確軌道，也不是 BASTION 已採用 Orekit。

## Project-validated：目前格式

`contracts/definitions.py::observation` 已分 inputs／truth；inputs 有 rgb_file、observer_navigation_state、navigation_source、camera；truth 有目標 world_state、range_m、relative_position_world_m、relative_velocity_world_m_s、可見狀態及 mask 等。現有導航來源為模擬真值；感測器誤差輸入與新多觀測者模型尚未完成。未做訓練或下游效能驗證。
