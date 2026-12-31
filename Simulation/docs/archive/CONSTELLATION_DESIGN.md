> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# 星座多視角工具：設計訪談

Current module: Challenge. Already complete: P1/P2及bounded P3來源shading／Earthshine／星位顯示已驗收。Missing: P3完整self-shadow／實測材質與sensor光度。Next action: 固定pose的self-shadow／material reference；known-plane方向與本輪影片已通過。以下最新規畫與驗收優先於歷史訪談與被拒絕的 S 實作。

2026-10-14本輪更新：P3來源法線／core PBR、有限Earthshine與海面display response已有bounded實作與300幀驗收，詳見[P3結果](P3_APPEARANCE_RESULTS.md)。真實星位增亮另供世界查看，明示`training_eligible=false`；非星位／物理state修改。P3總完成線仍缺self-shadow、實測材質／sensor光度。最新next action為固定pose的self-shadow／material reference；known-plane方向檢查本輪已通過。

## 接下來的目標（2026-10-13 更新）

**Source-supported（使用者指示）:** 沿用 S 之前 M2X 的世界、地球／星空及模型；S01 方塊示範與實作不納入 main。不要重造沒有背景的示範。主腦暫緩。自由／物體鎖定跟隨視角只記錄，低優先級，之後實作。

**Project-validated:** `main` 基準為 `f29dba8`；既有五情境／七影片／2100 觀測影格與原 runtime 保留。現有物理為原創二體 RK4＋無外力矩姿態積分，並非 GMAT runtime。

**Inference／執行順序（未完成）:** 以本文件下方 P1–P5 為準：共享時間與太陽系狀態 → 保留 M2X 的持續世界 → 模型／光照品質 → 八行星呈現 → 事件錄影、50 觀測者與操作介面。每階段先交付可查看成果與一致性證據，沒有驗收就不得標為完成。

**Source-supported:** 主里程碑見 [NEXT_MILESTONES.md](NEXT_MILESTONES.md)，畫質限制與光照證據見 [RENDERING_LIMITS.md](RENDERING_LIMITS.md)。本文件恢復的是 S 實作前需求，不宣稱上述工作已完成。

### 2026-10-14：四篇資料集導入的實作補充

**Source-supported：**[SWiM、SPEED+、SPEED-UE-Cube、SwissCube比較與證據](DATASET_METHODS_REVIEW.md)。前三個pose來源的已知模型／近距／全入框條件不取代本專案unknown candidate tracking需求；NASA.pdf實際是SWiM分割研究。

**Inference／採用：**P3現在包含原始模型texture/UV、normal、双面与分部件PBR audit、known-plane直接光、Earth反照／自遮擋／食，以及版本化camera profile。先分清geometry与photometric observability，不以提高曝光或避開陰影当成物理修正。[RENDERING_LIMITS.md](RENDERING_LIMITS.md)列P3a–e验收，舊Lumen預覽仍未接受。

**Inference／訓練支線：**T1資料adapter与格式round-trip、T2=P3材質與相機、T3random coverage+physical sequence采樣／heldout split、T4crossdomain與部署benchmark、T5按任務的可選depth/pose/keypoints。在[TRAINING_DATA_SPEC.md](TRAINING_DATA_SPEC.md)与[DATA_CONTRACTS.md](DATA_CONTRACTS.md)定义；所有同world observer／derived clips同split，negative与遮擋失鎖保留，viewer事件錄影與training采樣分開。

**Project-validated／限制：**P1/P2既有證據不變。新增sampling/export/sensor字段目前只是DOC規畫，不是v1 schema已接受，也没有模型训练、Mitsuba遷移或第三方整包下载。T1可先做少量fixtures，仍先修P3再大量合成，保留M2X背景與模型。

## 持續太陽系世界：目標、架構與實作規畫

更新：2026-10-13（Asia/Taipei）。P1 與下述 bounded P2 已實作；P3–P5 待做，未接受先前失敗的光照預覽。

### P1／P2 實作結果與操作入口

**Project-validated:** `adapter/solar_system.py`＋`celestial_snapshot-1.schema.json` 已提供太陽、八行星、Moon 的同時刻位置／速度、中心種類、TDB／UTC／SI elapsed 與 kernel 來源。三個 epoch、30 組 state 與 Astropy 8.0.1 同 kernel query 比較，最大位置差 `3.0518509433364194e-5 m`、速度差 `5.1448789686149945e-12 m/s`；見 [solar-system.json](../validation/solar-system.json)。越界、精確中心不可得、重複 body、非有限值、錯誤時間與虛構 orientation 被拒絕。這是轉換／接口驗證，不是星曆絕對精度證明。

**Project-validated:** `tools/Start-PersistentWorld.ps1` 以 `scenarios/persistent-m2x-demo.json` 生成 `outputs/p2-persistent-m2x-300-v3`：1 個 body-fixed observer、旋轉 Landsat、既有 Earth／Moon／Hipparcos 背景與新增 Solar 圓盤表示。10 秒／30 FPS／1024²，RGB、mask、worldstate、celestial snapshots、global navigation、annotations 和 capture links 各 300 筆；MP4 完整解碼與時間對齊，實測牆鐘 99.027 秒。相機固定於 observer body，不採 ideal target lock。全部幀的五個 world Actor、兩個 capture Actor、兩個 render target 的實際識別一致，場景載入計數為 1；RGB 材質沒有被 mask 擷取替換。首幀、中段、末幀已看過，完整背景與目標保留、沒有空黑首幀；見 [persistent-world.json](../validation/persistent-world.json)。

**Project-validated:** 動力學改為 `iter_propagate`，舊 `propagate` 維持 list wrapper；舊 rotation-alpha 的 300 筆真值與新 iterator 完全相同。原 M2X 三個抽查 observation 經共用標註 Interface 重建也完全相同。Python 長駐 producer 每次只產生一個物理狀態與 Solar snapshot，Unreal ACK 該 frozen frame 後才推進下一步，沒有先計算完整序列。`pipeline-events.jsonl` 證明 frame 0 已送入 encoder，才開始產生最後一筆物理狀態；寫入／擷取背壓不丟幀。

**Project-validated:** [必要錯誤測試](../validation/persistent-world-failures.json) 實跑 wrong timestamp、wrong snapshot 與缺少 required model，均非零退出、0 completed frames、failed manifest。[Windows mailbox 鎖回歸](../validation/persistent-mailbox-lock.json) 以同一 0.3 秒 sharing lock 在修正前失敗、修正後完成兩幀；只對該 input file 的暫時讀取失敗最多重試 5 秒，損壞 JSON／缺 package 不重試，不代換影格。第一次 300 幀的第 30 幀失敗輸出留存供追溯。

**Project-validated:** [Solar disc 診斷](../validation/solar-disc.json) 用同一 frozen snapshot 指向太陽，圓盤亮像素 52、中心 `[511.5,511.5]`，證明幾何表示有實際被擷取；不作完整星空或光度驗收。

**Inference／完成限制:** P2 是 Earth-neighborhood、單 observer、最多 10 秒的持續切片。已載入的初始表觀星點幾何保持不變，但每幀重新計算精確方向、檢查新入鏡星點與投影差；本次最大差 `0.00037323661121945335 px`，超過 1 px 或跨出初始 64 px margin 即失敗。Star proxy 在 `5e10 m`、Sun proxy 在 `1e10 m`，保留角尺度並位於此 Earth-neighborhood Moon 之後；不是一般跨行星遮擋方案。Earth ERA、簡化材質、人工顯示曝光、M2X 直接光仍沿用；RGB 現加 FXAA，但陰影／Lumen／食衰減／感測器光度尚未驗收。Body orientation 仍 unavailable／既有近似，Mars–Neptune 仍是明示系統質心 proxy；P4 八行星圖像與 P5 GUI／暫停速度控制／50 observer 尚未完成。原 main／alpha 未覆蓋。

```powershell
./Simulation/tools/Start-PersistentWorld.ps1
```

**Source-supported／重跑條件:** 此命令使用本分支的 `dist/runtime-persistent-solar-v3` 與既有離線 setup cache，輸出至新資料夾；runtime／cache 尚未重新整合進 portable release。若沒有 runtime，先以 `Package-UnrealRuntime.ps1 -ArchiveDir <repo>/Simulation/dist/runtime-persistent-solar-v3` 封裝本分支；新環境不要使用 `-SkipCook`，需正常 Cook。`-AllowEmptyStart` 可明示允許合法初始空視野／暗目標，預設 demo 則要求首幀已有可見目標以防渲染未就緒。動態錄影觸發／空尾截除是 P5，這個入口目前連續保存全部 300 幀。

### 目標與停止條件

**Source-supported（使用者要求）:** 把太陽系做到世界裡；世界開始跑，衛星與目標沿軌道移動，相機固定在模擬衛星上，目標入鏡後保存影片、mask 與真值。沿用 M2X 已有模型、地球、星空及資料，不重造空白示範；先完成目標、架構、實作規畫。

**Inference／範圍建議:** 太陽、八大行星、月球均有穩定 body ID 與可查詢狀態。近期衛星研究先在地球附近運行，但太陽系狀態共享同一時間。其他天然衛星、小行星群、太陽閃焰與精細行星地表不是首個持續世界的前置條件；日後以套件加入。八大行星納入目標不表示第一輪就需載入所有高解析度貼圖。

**Inference／成功標準:** 單一命令啟動完整 M2X 世界，物體／背景／相機初始化後保持存在；使用者可看到持續畫面，固定衛星相機遇到目標时輸出影片、mask、真值。暫停／速度控制作用於同一 simulation clock；錄影相機不改變軌道。世界中太陽的位置驅動光向，地球／月球遮擋與星位有可追溯條件。影像外觀必須人工查看與幾何／光照比較一起過關，不能只驗幀數。

### Google 摘要：採用與調整

**Source-supported（概念線索，非科學證據）:** 已於瀏覽器讀取使用者 [Google AI 摘要](https://share.google/aimode/dMX7HvvLnXR2jocZ7)，題為「unreal 做太陽系」。採用共用星球 Actor 與資料化配置的想法。該摘要不是精確軌道／天文來源，實作事實以下方官方文件與已鎖版本為準。

**Inference／採用決定:** Actor 層級可用於模型子結構與場景整理；天體位置由星曆給定，各行星不靠旋轉同一父節點得到研究公轉。固定角速度、縮短距離、放大行星可用於明確標示的總覽示意；不得寫入研究真值、衛星相機、mask、遮擋或光照距離。太陽可有發光外觀，但 emissive multiplier 不是照度標定；星空圖不取代現有星表方向。

### 五個 Module 與 Interface

**Inference／擬採架構:** 核心調度只管理下列五個 Module 的順序；先沿用已有 Implementation，不先建假設性的插件框架。表中名稱與 Interface 是規畫，不是已存在的方法。

| Module | 小型 Interface 與責任 | 沿用／修改位置 |
|---|---|---|
| WorldClock／Ephemeris | `snapshot(epoch, elapsed_s)`：一次取同時刻天體位置／速度、朝向來源與星表資料；輸出 time scale、frame、中心種類、kernel／asset 版本。UTC 用於操作，TDB／TT 轉換由已鎖天文庫處理，epoch＋SI elapsed 不依賴螢幕 FPS。 | 擴展 `adapter/astronomy.py`；沿用 Astropy 8.0.1、jplephem 2.24、DE440s、Hipparcos，星曆與星表運算在內部集中。 |
| Dynamics | `advance(dt, celestial_state)`：更新衛星、觀測者與目標的 SI 狀態、姿態和穩定 ID；每物體宣告 central body／force model。星曆天體不再由另一個 RK4 重積分；擺入行星不代表其引力已納入衛星模型。 | 沿用 `dynamics/physics.py`／`sequence.py`／worker。先保留已驗證二體／無外力矩；長駐 worker 按步交換狀態，不先把全部影格算完。具體傳輸在 P1 短測後固定。 |
| WorldRenderer | `apply(snapshot)`：載入一次、持續更新 Actor，處理局部原點、遠景、PBR／大氣、太陽光；只改渲染表示，不寫回真值。天文方向與模型變換不分散到每個 recorder。 | 改既有 `Runtime/RunCoordinator`、`PackageLoader`、`RenderAdapter` 與 `adapter/environment.py`，保持完整 M2X 背景與模型。 |
| ObserverCamera | `capture(snapshot_id, observer_id)`：由 observer 姿態與安裝外參得到相機，必要時採明確標示的理想真值鎖定；RGB 和 ID capture 用同一凍結狀態。 | 沿用 `adapter/observer.py` 的幾何與標註；研究相機固定於衛星，GUI 自由／跟隨視角後做。RGB 保持正常材質与光照歷史；ID pass 採獨立標籤表示，避免替換 PBR 材質污染下一幀。 |
| Recorder | `record(capture, own_state, labels)`：開始／續錄／結束片段，保存 RGB、影片、mask、真值與 manifest；世界不因停止錄影而停下。寫入／編碼背壓只降 simulation 速度，不暗中丟幀。 | 改既有 `replay/video.py`、annotations、DatasetExporter；編碼與寫檔從世界更新分離。目標真值只能作合成標籤／評分，星上算法不能讀取。 |

```mermaid
flowchart LR
    C[唯一世界時間] --> E[星曆／星表]
    C --> D[衛星／目標動力學]
    E --> D
    E --> W[同一份世界狀態]
    D --> W
    W --> U[Unreal 持續世界]
    W --> O[衛星相機外參／真值]
    U --> R[同時刻 RGB／ID 擷取]
    O --> R
    R --> V[事件錄影／標籤輸出]
    W --> G[世界總覽／小地圖]
```

### 尺度、中心、光與真值的約束

**Inference／契約規畫:** 全域天體狀態採太陽系質心原點、ICRS／ICRF 對齊軸、double SI；Earth-centered 衛星狀態保留現有驗證模型，經明確平移／速度／必要框架變換合入全域 snapshot。每筆狀態記錄 `body_id`、`center_id`、`frame`、`time_scale`、`epoch`、`elapsed_s`、`position_m`、`velocity_m_s`、姿態與 producer。具體 schema 版本升級在 P1，舊 v1 不默默改語意。render transform 記錄 origin 與基底轉換，公尺到 Unreal 公分只在渲染 Interface 轉一次。

**Project-validated（本輪 kernel 清查）:** 本機 DE440s SHA-256 `c1c7feeab882263fc493a9d5a5b2ddd71b54826cdf65d8d17a76126b260a49f2`。SPK segments 有 `0→1..10`、`3→301/399`、`1→199`、`2→299`；起訖 JD 2396752.5–2506352.5。這只驗證檔案與 segment inventory，不是新太陽系位置精度驗收。

**Inference／中心限制:** 太陽 10、Earth 399、Moon 301、Mercury 199、Venus 299 可由現有 segment 鏈取得中心。Mars–Neptune 的現有 4–8 是行星系統質心；第一版總覽可明示 `system_barycenter_proxy`，研究相機若要求其真實中心必須補相容 planetary-system kernel 或達已定誤差界，未滿足時報 unsupported，不假裝等同 planet center。kernel 超出 coverage、缺中心或朝向資料必須明確失敗。

**Inference／渲染尺度:** 同一世界不等於把數十億公里直接塞進一個材質／陰影座標。用 observer 附近的局部表示與遠天體角直徑／方向代理，皆從同一 snapshot 推導；代理不可改變實際遮擋順序、角位置或物體大小。多 observer 可先序列擷取共用凍結 snapshot，各自有 render origin，不另外積分世界；避免假設單一 origin 同時適用全部相機。LWC 有助精度，但 shader、陰影、遠近平面与模型 loader 仍要測。

**Inference／光照:** 太陽的可見圓盤、入射光方向／距離、有限角尺寸與遮擋來自同一 Sun state；地球附近可先用局部平行光近似，跨行星情境需更新方向與距離衰減，近似條件寫入 manifest。不要求 emissive 球體單獨替整個太陽系提供 GI。日夜／食／自遮擋以幾何與光度基準驗證，Unreal 執行合適渲染；Lumen／RTX 是否啟用要有實際 runtime 證據。地球反照、大氣、材質／曝光逐項校驗，不以補光把暗面變亮作驗收。

**Inference／表觀與幾何:** 同時刻幾何位置供動力學與基本遮擋；星點／天體影像用明確宣告的 observer-aware 表觀方向。光行時／像差等若啟用，需另記 observation time 與 emission time，不改掉同時刻 WorldState。先保留現有星位功能；行星 apparent pipeline 與光照傳播等級在 P1 定義，不能以漂亮 HDRI 宣稱天文準確。

**Inference／自轉與形狀:** 行星位置星曆不等於 body-fixed 朝向。朝向／半徑需版本化來源；Earth 先沿用現有近似並標示 EOP 缺口，其他天體查證適用 PCK／IAU 參數，Moon 精細 orientation 需匹配的 lunar frame/kernel。初版總覽可標示姿態近似，研究情境不接受隱藏的固定角速度替代。大氣／表面材質／土星環另以套件提供，視覺特效不混入物理 body geometry。

### 五階段實作與驗收（P1／bounded P2 已完成）

**Inference／執行建議:** 以下為可執行規畫；精度數值是先提出的驗收門檻，不是已驗證結果或效能承諾。每階段保存輸入、輸出、版本與 Git 紀錄，人工看片與機械一致性都通過才進下一階段。

| 階段 | 一個 bounded action | 預期產物與完成條件 |
|---|---|---|
| P1 共享時間／太陽系狀態（已完成，orientation unavailable 明示） | 擴展現有離線星曆 query 與版本化 snapshot，固定中心／框架／時間／朝向等級。 | 太陽＋八行星＋Moon 的 state inventory、coverage、精確中心／proxy 標記與參考比較；至少三個 epoch 比較同 kernel／框架／中心／time scale 的離線 golden vectors，轉換差 ≤1 m（只驗接口，不是星曆真實精度）。越界／缺資料不成功。保留舊 Earth-centered 物理驗證與 iterator 同值驗證。 |
| P2 完整 M2X 持續世界（bounded 切片已完成） | 用 P1 snapshot 更新既有 Earth／Moon／star 與太陽光資料，加入太陽的可見表示，保留 1 observer、1–2 目標；連續錄一個有背景的短片。 | 10 秒／30 FPS／1024² 的連續世界示範（可慢於即時）；實際 Actor／render target 識別與初始化計數證明未逐幀重建，renderer 在 run 未結束前已交付影格、recorder 已開始編碼。300 個 RGB／ID／truth 的 snapshot ID／時間一致；無未就緒空首幀。背景保留；適用範圍與星點 residual bound 見上方結果。 |
| P3 模型與光照可用 | 先做已知法線／已知光向平面，再做 Landsat 正背面、自遮擋、Earth eclipse／日夜短樣本。 | 幾何有無與光度暗面分开判定；同姿態 RGB 前後圖與獨立幾何食判斷一致。抗鋸齒改善可見、mask 仍精確；無整顆物體莫名全黑／材質逐面才出現。材質、直接光、陰影、GI 每次只改一項。現有失敗預覽不納入預設；三次失敗返回判別實驗。 |
| P4 八行星視覺與尺度 | 以同一共用 CelestialBody Actor／資料套件加入其他行星，保持 Earth 周邊研究尺度與太陽系總覽一致。 | 全部天體狀態可查、各自移動／自轉；遠景角位置／角直徑有參考檢查，建議投影差 ≤1 像素且低於像素的天體按點源等級處理。缺星曆中心／orientation／貼圖者明示近似或必要失敗。总覽放大圖示不能改錄影與真值；小地圖用同一時間。 |
| P5 事件錄影／規模／操作交付 | 接事件判定、返回／遮擋片段與背壓，再擴展至 50 可觀測衛星並提供操作入口。 | 同步相機影片／mask／真值、入鏡／截尾理由、資源／速度報告，全部 observer 可觀測；必要資料不暗中丟失。完成開始／暫停／速度／選相機、小地圖與版本化軌道／模型輸入；自由／鎖定跟隨視角低優先級後做，第二台／離線驗收另保留。 |

### 一個可重建的例子與判別條件

**Inference／worked example:** Earth 附近 observer 的世界位置是 `earth_state(t) + transformed_local_orbit_state(t)`。同一 t 查 Sun state，兩位置之差給 observer 的太陽方向／距離；月球與星表也用該 t 和 observer 狀態。Unreal 保留 Landsat Actor，只更新 transform；衛星相機由 body pose＋安裝外參取得。目標進 FOV 且達最小投影尺寸後 recorder 收下同 snapshot 的 RGB／ID／truth。把 simulation speed 改為 0.5，只使完成相同物理秒數的牆鐘時間變長，不能改軌道或相同 snapshot 的相機幾何。改 epoch 則天體位置／光向應改變，不能沿用固定背景。

**Inference／Challenge card:** 主張是「同一太陽系世界可使背景、光照、軌道與輸出保持一致」，不是「多放行星會自動修好所有光照」。反例是同 epoch 不同 recorder 得到不同 Sun state、切換總覽改變 mask、暫停後物理還動、地球食的幾何判斷與渲染相反。最便宜先驗證 snapshot 的兩 consumer 相等與暫停／倍速重播；結果不符先回 P1，不用增加特效。

### Evidence cards 與未完成限制

| 來源／版本／精確位置 | Source-supported claim | 條件／限制與採用決定 |
|---|---|---|
| 使用者 Google 摘要，上述連結；瀏覽器段落「建立星球主藍圖」「建立太陽系階層」「真實比例挑戰」，2026-10-13 讀取 | 內容提供可視化建議。 | 只作設計線索；不以生成式摘要證明天文或引擎性能。 |
| [Astropy 8.0.1 Solar System Ephemerides](https://docs.astropy.org/en/stable/coordinates/solarsystem.html)，主文 functions／ephemeris selection／supported bodies；本機 `dependencies/astronomy.lock.json` | 提供重心位置與 observer 觀測框架 query，可指定星曆。 | 沿用已鎖版本；API 的 planet 名稱不能取代個別 SPK center inventory。 |
| [JPL Planetary Ephemerides](https://ssd.jpl.nasa.gov/planets/eph_export.html)，主文「integrated ephemerides」／「ACCESSING」；[NAIF SPK summaries](https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/aa_summaries.txt)，DE440s entry | 星曆提供位置／速度資料，具有時間與座標約定。 | 本機 BSP hash／segments 另有上述 project-validated 清查；外部 golden comparison 還未執行。 |
| [NAIF PCK readme](https://naif.jpl.nasa.gov/pub/naif/generic_kernels/pck/aareadme.txt)，「Generic text PCKs」與「DE-440 version」 | 表面朝向有獨立 PCK／lunar frame 資料與相容性條件。 | 尚未挑選／下載／驗證適用組合；不宣稱星曆已提供所有自轉姿態。 |
| [Epic UE 5.8 LWC](https://dev.epicgames.com/documentation/en-us/unreal-engine/large-world-coordinates-in-unreal-engine-5)，「Experimenting with Large Worlds」「Rendering」「Niagara」 | 有 double precision 與渲染／粒子各自尺度處理。 | 採 double truth＋局部表示的工程建議；全太陽系 rendering precision／效能尚未驗證。 |

**Project-validated:** main 仍保留 M2X 基準；`codex/persistent-solar-system` 已新增 P1／bounded P2，證據如上；先前 opt-in 光照預覽仍未通過外觀驗收，見 `RENDERING_LIMITS.md`。尚未完成全太陽系視覺、跨行星影像或 50 observer。**Inference／決定:** adopt 星曆驅動的同一世界；adapt-and-test 共用 Actor／Unreal 光照；defer 視覺縮放研究輸出、全 N-body 重積分、未證實的 GI 预設和主腦。回顧觸發：P1 中心／框架不滿足、P3 光照不符或 P5 資源限制超標時回對應階段，而不是全部重做。

## 使用者已提出的要求

模擬 Starlink 類型的多衛星系統，呈現軌道／衛星／被觀測物的總覽，同時支援多衛星相機畫面。最終版需 GUI、可供 AI 輸入軌道的介面，以及替換被觀測物的能力。使用者可接受低於即時速度或卡頓，不接受目前先完成逐幀工作再組成影片的使用方式。這些是產品要求，不是已實作功能。

## 已知與未知

### 第 12 輪：RGB 原圖、自身真值與輸入擴充

使用者選 A：cam raw data 指未經背景消除的原始 RGB 影像，而非感測器 RAW。第一版第一層輸入加入各 observer 自身 truth data（导航／姿態）；允許的自身真值與禁止讀取的目標世界真值須分開。現有 Unreal RGB 仍經曝光／色彩處理，不宣稱線性感測器 RAW。

使用者要求保留接口，之後可合成與實驗不同波長或其他 input data。第一版不因此默認已實作多波段；未來每個資料通道需宣告來源、時間、相機幾何、單位／波段與合成模型限制，避免把 RGB 換色當成物理波段模擬。具體通道、模型與驗收門檻仍待選。

接下來需釐清第二層主腦的產品邊界：本工具是否也附跨星關聯／狀態與軌道估計 baseline，或先只提供傳輸 payload／接收接口。此決定與第一層已確認的可插拔輕量 baseline 不同。

### 第 11 輪：背景邊界與可插拔辨識路徑

使用者確認地球、雲層、太陽、月亮與星空為需排除的背景；衛星、碎片、小行星及異常物為候選目標。背景參考仍需避免排除與背景重疊的目標。

使用者區分：背景演算法用來偵測「有沒有東西」，辨識模型希望使用 cam raw data。若合併處理同時輕量且效果好也可接受；要求可插拔模組實驗兩種路徑。已確認的是保留分離與整合方案的替換／比較能力，不是已選定合併模型或訓練方式。

分離方案的候選接口：候選產生模組提供位置／ROI／置信度，辨識模組從保留的相機來源資料取得影像，不把背景消除後的像素默認當成辨識輸入。候選 ROI 尺寸與全圖脈絡政策仍待確認。整合方案可接收相同可用相機資料並輸出相容的候選與辨識結果。比較需用相同場景／輸入與資訊權限，另記漏檢、辨識效果、延遲與資源；具體指標仍待確認。

cam raw data 語意尚待確認：未經背景消除／裁切的原始 RGB 影像，或感測器 RAW（線性／Bayer、位深、雜訊等）。目前 alpha 為經 Unreal 顯示曝光／色彩處理的 RGB PNG，不是感測器 RAW；不得直接宣稱能輸出後者。

### 準確星圖的任務用途

使用者明確指出要求星圖準確，是為第一層辨識／消除已知背景、找出未知物體，不只是外觀。星圖精度因此需對應偵測的漏檢／誤報與影像投影誤差，不能只以視覺合理作驗收。

**Inference:** 星表與時間／自身導航／相機姿態可構成已知背景參考；幾何位置準確仍不代表像素亮度、點擴散函數、曝光與感測器效果已校準。不能直接清空預測星點區域而默認其內沒有目標，需保留目標與星點重疊時的判斷能力。不得用渲染器內部目標 mask／真值消除背景後宣稱是星上演算法結果。具體背景參考接口與精度門檻仍待決定。

### 第 10 輪：未知物體與背景消除候選

使用者確認未知物體也要偵測／追蹤，不要求先辨認類別。提出用演算法消掉背景找出物體，並接受其他尚未了解的技術。已確認的是無需已知類別的候選物偵測需求；背景消除是候選方案，尚未選定或驗證。

背景與目標的業務邊界尚待確認：星點、地球／雲層、太陽、月亮是否一律為背景；衛星、碎片、隕石／小行星與異常物是否為候選目標。物體在影像上靜止不能直接判定為背景，相機移動也不能直接判定所有變動像素為物體。候選演算法只能使用該衛星可取得的影像／導航／可允許背景資料，不能偷用 Unreal 實例 mask 或目標世界真值。

### 第 9 輪：內建輕量、可替換的第一層 baseline

使用者選 A：工具附基本第一層演算法，優先簡單或成熟、輕量技術；必須模組化，效果不好可隨時刪改。這是可运行流程的 baseline，不承諾實用精度，也不等同需要自行訓練大型模型。

偵測、追蹤、特徵提取應有可分別替換／移除的邊界，模擬核心不依賴某一具體演算法。移除必要處理模組時須報明確的不可用／缺失狀態，不能假裝已完成該階段。技術方案、測量指標、算力與依賴尚未選定；選型前需完成相關需求並保存來源 credit。

下一個尚未定義的核心任務是異常／未知物體：第一層只辨識預先指定類別，還是需偵測不在已知類別內的候選物。這會影響可用的 baseline 與漏檢評分，不從「成熟、輕量」推論只能用已知類別分類器。

### 第 8 輪：第一層使用真實演算法

使用者確認星上第一層必須真正從影像偵測／追蹤／提取特徵。目標真值只供訓練監督與評分，不作部署模式的第一層輸入。理想化真值輔助基準如有建立，需獨立標記，不計為真實演算法能力。

第一層實作的產品邊界尚未確認：工具內建可替換的偵測／追蹤 baseline，或僅提供接口由使用者外接模型。下一步先確認此邊界，再定 payload／演算法／算力預算；不把真實演算法需求直接等同訓練新模型或部署實體衛星。

### 星上處理與第二層融合（使用者修正）

使用者明確拒絕把全星座影片直接集中餵入同一模型。要求第一層在各衛星上先限縮必要範圍／資訊、提取特徵，再傳送處理後資訊與必要影像／影片給地球或主腦，做第二層計算。此為已確認的產品方向，尚未實作或驗證。

第一層的輸入是該觀測者可取得的影像、時間與自身導航；不得因資料生成器掌握全世界真值，就默認星上演算法也能讀取目標真值。第二層的候選輸入是各星的觀測摘要、特徵、可選局部影像与導航／時間資訊，不是默認全量影片。具體 payload、壓縮／頻寬預算、局部影像脈絡、特徵跨視角可比性、關聯不確定性、連線拓撲／延遲與第一層漏檢處置尚未確認。

下一個決定：第一層是否必須執行真實偵測／追蹤／特徵演算法，或允許另設清楚標記的真值輔助理想基準。真值基準不能混成真實星上能力。既有 GPU 90% benchmark 是開發機模擬／渲染負載目標，不等於每顆衛星可用的星上算力或通訊資源。

### 第 6 輪：幾何觸發與離開後返回

使用者選 A：用幾何可見與可配置最小投影尺寸觸發錄影，不以尚未校準的感測器／AI 偵測能力篩掉樣本。尺寸門檻仍待定。

使用者要求：若離開後沒有返回可能，完整片段截止於目標完全離開畫面，不追加空尾段。這是片段邊界要求；判斷的時間範圍尚未確認。「完全離開」邊界需記錄，最後一個含目標的樣本與第一個完全不含目標的樣本不能混為同一時刻。

**Inference:** 返回可能取決於兩者軌道及相機指向；短期不返回不等於永不返回。有限窗口內的可见機會可按已知軌道／已知指向評估，但尚未選定算法或驗證準確性。未來由 AI 改變指向／軌道時，先前判斷可能失效；不宣稱能預知尚未輸入的操作。建議使用可配置的模擬時間窗口，在窗口內無返回時將片段邊界定於完整離開處；更晚返回則另開片段。該窗口與建議秒數尚未獲確認。

### 第 4–5 輪：全部觀測者與事件觸發錄影

使用者選 A：50 顆衛星全部保留觀測能力，benchmark 不以永久省略觀測者來達成負載目標；可降低運行速度與調整同時渲染工作數。使用者追加：畫面中有被觀測物才開始生成／保存影片，避免空錄。

使用者接受建議：首次看到目標才開始錄影；啟動後保留完全遮擋期間；離開視野後等待可設定時間才停止。超過等待時間前重新進入視野時不因短暫離開而停止。停止影片不代表目標不存在，也不停止世界演進。

首次可見的判準、離開視野等待秒數、長期完全遮擋的結束條件、片段前後緩衝、多目標共用相機的片段生命週期尚未決定。未錄影時仍需要判斷可見機會，不能宣稱零計算成本；如何避免完整 RGB 空渲染屬待選的技術方案。真值更新與影片是否保存是不同狀態。

### 第 3 輪：GPU 目標與其他資源限制

使用者確認 GPU 平均負載接近 90%，同時 CPU、RAM 與其他硬體不能爆表。這是負載目標加資源限制，不是無條件達成 GPU 90% 的保證。其他資源先到限制時必須退讓，不能以追求 GPU 使用率為由超載。

CPU、RAM、VRAM、磁碟／輸出佇列的數值門檻、量測時間窗與觸發退讓行為尚未確認。實體記憶體、提交量與 VRAM 用量需分別考慮；不把它們當作同一百分比。GPU 渲染、編碼與傳輸負載亦需區分。下一個產品決定是：可減少錄影觀測者，還是必須保留全部 50 顆的影片、只降低速度／調整排程。

### 第 2 輪：開發規模與 benchmark 需求

使用者要求開發時先模擬 50 顆衛星，並提供類似 benchmark 的功能，測出渲染利用硬體最高 90%。已確認的是衛星總數與功能意圖；尚未確認 GPU／CPU／記憶體指標、平均值或瞬間值、調整的負載項目，以及同時錄影相機數。不能把 50 顆直接解讀為 50 路同時錄影。

**Inference:** 可把 benchmark 設計成固定工作量量測後逐步增加相機負載，推薦持續 GPU 渲染負載接近 90% 作為操作目標，CPU／記憶體另外記錄；尚未獲使用者確認。瞬間使用率、可用記憶體與不同 GPU 引擎不是單一百分比，90% 不能保證從未短暫超過，也不是輸出 FPS／資料正確性的替代指標。

### 已確認的執行語意（2026-10-13，第 1 輪）

使用者選 A：物體與 observers 在持續存在的世界中直接沿軌道運動，持續產生影片與真值，不接受每個影格重建／重新佈置場景。可接受慢於即時速度及卡頓。保留按模擬時間步進、按時間取樣影像的基本機制；即時牆鐘速度不是已要求的門檻。

世界初始化、模型建立與相機建立不能作為每幀例行步驟；各物體身份、運動狀態與觀測者在同一運行期間延續。影片與真值應由運行中的觀測產生。編碼緩衝、精確同步與是否保留 PNG 尚未決定，不從此答案推論。

**Project-validated（原始碼）:** 現有 RGB 由 Unreal 渲染；`replay/sequence.py::replay` 建立逐樣本 JSON jobs；`RunCoordinator.cpp::StartJob` 每 job 載入物體並等待 60 ticks，`FinishJob` 清理物體。Unreal 在單次批次程序內執行多 jobs，不是每影格重開引擎。完整流程是離線輸出與後續影片編碼。

**Inference:** 重複配置、等待、GPU 回讀、影像存檔與序列化可能讓 GPU 等待 CPU／I/O。現有 CPU 使用觀察不足以確定各階段耗時，也不足以决定把動力學搬到 GPU。

**Source-supported:** 此處只整理使用者要求与本機原始碼；尚未為新架構採用外部技術或宣稱吞吐量。需引用外部 API／星座資料時再建立版本化來源證據。

## 設計樹與訪談順序

1. 執行語意：持續世界、軌道運動與觀測輸出已確認；禁止每幀重建場景。
2. 規模：開發總數 50 顆已確認；同時啟用相機數、解析度、模擬時間尚待確認，benchmark 指標先釐清。
3. 時間契約：各視角真值同步、計算慢於實際時間時的排程與是否丟幀；尚待確認。
4. 操作與介面：總覽／相機視窗、AI 提供初始軌道還是運行中控制、目標替換與軌跡約束；尚待確認。
5. 驗收：持續工作量、延遲、資料完整性、畫質與硬體限制；尚待確認。

訪談確認共同理解後才改實作；未決問題不寫成已接受 ADR。保留核心精簡、模型獨立套件、場景配置獨立與必要載入失敗不得成功四項架構要求。
