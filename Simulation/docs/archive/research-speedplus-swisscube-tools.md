> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# BASTION 研究紀錄：SPEED+ 與 SwissCube 的資料生成工具符合度

- 日期：2026-10-11
- 目前模組：Decide
- 決策目標：判斷是否能直接採用 SPEED+ 或 SwissCube 的公開工具，取代或縮小 BASTION 第一版資料生成器。
- 研究範圍：SPEED+（Spacecraft Pose Estimation Dataset+）及 EPFL CVLab 的 SwissCube pose-estimation dataset；只檢查官方論文、官方機構頁、作者程式庫與其連結的資料下載頁。
- 已知條件：BASTION 第一版採 Windows x64、Unreal Engine 5.8 渲染、Basilisk 動力學；輸出要有時間連續序列、每幀 RGB/mask/truth 對齊、米制世界狀態、可選 1–3 個同步觀測者、跨片段 instance truth、可新增 GLB、可攜 Windows 執行包。現況以 [ADR-0001](ADR-0001-platform-and-runtime.md) 為準。
- 停止條件：確認它們是資料集或生成器、查明可公開取得的程式與輸出，逐項對照上述條件，記下來源限制、授權與未知項。

## 結論

**兩者都沒有找到可直接下載、可在 Windows 離線批次生成新場景的完整公開生成器。** SPEED+ 是固定目標 Tango 的 pose benchmark；其合成資料由 SLAB 的 Optical Stimulator（OS）/S³ 產生，HIL 資料由 TRON 實驗設施拍攝。Stanford 公開說明目前 S³ 僅供 Stanford 網路內的 SLAB 成員經實驗室 GitLab 存取。公開的 SPEED+ GitHub 程式以 pose-estimation baseline 和資料前處理為主。

SwissCube 是公開的合成 pose dataset，並在論文中給出較有用的場景生成方法：Mitsuba 2 光譜／物理式渲染、太陽／地球／星場、單一衛星與虛擬觀測者、每場景 100 幀。論文和作者 GitHub 提供資料、網路訓練與評估程式；作者 README 指示下載現成資料並執行 `train.sh`/`test.sh`，公開檔案樹未見渲染器或資料集生成程式。

因此，本研究建議 **保留 BASTION 的 Unreal + 動力學資料管線決策**；把 SwissCube 當作場景／尺度／照明設計參照，SPEED+ 當作合成到硬體影像 domain gap 的參照。兩者都不應在目前證據下列為 BASTION 可直接採用的生成器。這是對公開來源的評估，尚未在 BASTION 專案內下載或執行任何工具。

補充：Stanford 另有 **SPEED-UE-Cube**，它以 Unreal Engine 5 產生 30,000 張訓練影像及 1,186 張 rendezvous 序列影像，較適合評估 BASTION 的 UE 畫面與序列標註需求；但官方資料集頁及作者 baseline repo 公開的是資料集與 pose-estimation 程式，尚無公開證據顯示可取得其場景生成器或批次生成介面。因此它是更接近的**驗證資料**候選，不是已確認可重用的生成工具。

## 研究卡與判斷規則

### 問題與用途

- 問題：SPEED+ 或 SwissCube 是否發布可實際產生新資料集的工具？若可用，能覆蓋 BASTION 哪些第一版需求？
- 用途：決定是重用現成生成器、借用其資料作驗證，或繼續自行實作。
- 判讀規則：`完整` 指來源明確支援所需能力；`部分` 指有相關資料或方法，但格式／時間／真值／部署條件不齊；`未見` 指檢查的公開來源沒有該能力，不等於證明作者私下沒有；`未知` 指來源無法下結論。
- 不把「論文描述如何生成」當成「已發布可執行生成器」。

### BASTION 規格對照

表中「來源支持」是資料或工具來源直接描述的事實；「符合度判讀」是依 BASTION 規格作的推論。

| BASTION 需求 | SPEED+ | SwissCube |
|---|---|---|
| 可產生新場景、提供批次 CLI/API | **未見公開生成器。** OS 是 S³ 的相機模擬軟體；S³ 公開入口限 Stanford 網路內 SLAB 成員。官方公開 baseline 是模型、訓練與資料前處理。**符合度：低。** | **未見公開生成器。** 作者 repo 說要下載 dataset 再跑 `train.sh`/`test.sh`；公開檔案是 pose 模型訓練／推論／資料載入程式，沒有 renderer/scenario-generation entry point。**符合度：低；需自行重建論文流程。** |
| 時間連續影片／逐幀時間標記 | SPEED+ 以 59,960 張合成圖及 9,531 張 HIL 圖作 benchmark；HIL pose 取樣按位置、SO(3) 姿態與照明配置分組。沒有來源證據表示每張屬於連續時間軌跡，亦未找到時間碼／影片輸出。**符合度：低。** | 論文明確稱 500 個 scenes、每個 100-frame sequence，按不同相對速度、距離、角度渲染。這比 SPEED+ 更接近序列資料；但論文／repo 沒有 frame rate、物理 timestamp 或 MP4 輸出規格。**符合度：部分。** |
| 每幀 RGB、mask、pose/truth 對齊；輸出 JSONL + MP4 | SPEED+ 提供影像與 pose labels；Stanford 頁另指向 SPEED+ binary segmentation masks。公開資料不是 BASTION 的 JSONL/MP4 套件，需轉檔並維護 frame 對齊。**符合度：部分。** | SwissCube 以 RGB 輸出，pose repo 的 BOP dataset loader 讀取每張影像對應的相機／姿態／合併 mask 標註；資料下載是訓練資料格式，沒有 BASTION JSONL/MP4 writer。**符合度：部分。** |
| 米制物理尺寸、世界狀態與軌跡 ground truth | SPEED+ HIL label 是目標相對單一相機的 6D pose，位置以公尺表達；論文報告近距毫米級、亞度級精度，並警告遠距可能有公分級位置誤差。這不是完整的慣性／世界狀態軌跡。**符合度：部分（相對 pose 有用，世界 dynamics 不足）。** | 論文模擬約 700 km 軌道及略高軌道的 observer，改變相對速度等條件並提供已知物件 pose；深度按衛星直徑 `d` 的 1–10 倍敘述。來源沒有證明它輸出米制世界歷元、速度／加速度真值或可追溯軌道傳播資料。**符合度：部分偏低。** |
| 1–3 個同步 observer、共同 world truth | SPEED+ 的 TRON 設置為單一相機觀測單一 Tango mockup；未見同步多 observer 或共用世界狀態介面。**符合度：未見。** | 論文描述一個 virtual observer 看一個 SwissCube；未見多相機同步或共同時間/world-frame truth。**符合度：未見。** |
| 跨影片同一 instance GT／未知多目標 tracking | SPEED+ 固定一個已知 Tango spacecraft，目標是 pose estimation/domain-gap 評估，不提供 open-set、多目標 track IDs 或跨影片 identity truth。**符合度：未見。** | SwissCube 序列中的是已知單一 SwissCube 物件，目標是該剛體的 6D pose estimation。沒有來源證據稱其 labels 是跨片段的未知 instance track IDs。**符合度：未見。** |
| 可增添自訂 GLB 資產 | SPEED+ 的資料固定使用 Tango；論文致謝 OHB Sweden 提供生成影像用的 3D model。公開 baseline/下載頁沒有 GLB 資產載入 API。**符合度：低。** | SwissCube 使用作者從 CAD 建的準確模型；下載資料包含 model 資料（repo 使用 BOP mesh loader），但不是任意 GLB 套件／runtime asset API。**符合度：低；固定 mesh 可當參考，不等於自訂資產支援。** |
| Windows 離線可攜執行包 | S³/OS 未公開給一般使用者；沒有 Windows standalone 或可攜執行包證據。**符合度：未見。** | Mitsuba 2 是論文使用的 renderer，但 SwissCube 專屬場景與生成程式未見公開；作者 repo 是研究用 Python/PyTorch train/test，沒有 Windows 離線打包說明。**符合度：未見。** |

### 符合度摘要

- **SPEED+：0 項完整符合、約 2 項局部可借用、其餘核心生成／時間／多觀測者／部署需求未見。** 它有價值的部分是 pose labels、相機標定資料、binary masks 以及模擬與 HIL 的 domain-gap 設計；不是面向使用者的 dataset generator。
- **SwissCube：0 項完整符合、約 3 項局部相關，其餘核心需求未見。** 它比 SPEED+ 多了 100 幀場景序列、RGB/mask/pose、物理式照明與相對軌跡概念；但公開的是固定資料集與 pose research code，不是可重設場景、輸出 BASTION 標準格式的生成工具。
- 以上「0/部分」是依公開來源與 BASTION 所列需求做的質性比對，不是跑完程式後的相容率，也不是專案驗證分數。

## Evidence cards

### E1 — SPEED+ 是什麼，以及誰能取得其生成器

- 來源與版本：Park et al., *SPEED+: Next-Generation Dataset for Spacecraft Pose Estimation across Domain Gap*, arXiv v2（2021-12-09），後刊於 IEEE Aerospace Conference 2022；第 III、IV、VI-A、Appendix A 節。論文：[arXiv HTML](https://arxiv.org/html/2110.03101)。資料版本：[Zenodo v1.0.0（2021-10-25）](https://zenodo.org/records/5588480)，`speedplusv2.zip` 16.9 GB。
- 來源支持：論文第 III 節說 SPEED+ 是 Tango 影像資料集，59,960 張合成圖由 SLAB 的 OpenGL Optical Stimulator（OS）相機模擬軟體產生，OS 屬於 SLAB 的 S³；HIL 部分由 TRON 設施產生。第 IV-A 至 IV-E 節寫明 TRON 實驗室硬體配置、姿態取樣、照明、影像後處理及合成影像建立方法。第 VI-A 說已發布版本只有一個已知目標。
- 來源支持：Stanford SLAB 的 [S³ 官方頁](https://slab.stanford.edu/projects/s3)（頁面存取 2026-10-11）稱 S³ 是 Matlab/Simulink + C++ 動力學工具，並明確寫「S3 can be accessed from Stanford's network by lab members」；SLAB [datasets 官方頁](https://slab.stanford.edu/projects/datasets)確認 SPEED+ masks 在 SPNv2 repo 提供。ESA Kelvins 的 [SPEC2021 challenge 頁](https://live.kelvins.esa.int/pose-estimation-2021/challenge/)說它的目標是用提供的 synthetic images/pose labels 估計 Tango pose。
- 來源支持：官方 baseline repo [tpark94/speedplusbaseline](https://github.com/tpark94/speedplusbaseline)自述是 paper baseline models 與 domain-bridging 方法；其資料前處理把現有 JSON labels 轉成訓練 CSV，不是影像 renderer。檢查的 repo 頁面版本為 `master`，2026-10-11 存取。
- 限制：synthetic images 是固定相機／目標模型資料的 benchmark；HIL 是實驗室機械手臂和實體 mockup 拍攝，不會在一般使用者 PC 上重現 TRON。第 IV-E 的合成分布依 HIL pose 分布設計，z 距離取樣 2.25–10.0 m；論文沒有把該資料描述成時間連續軌跡。論文第 IV-D 說較遠 HIL 的位置標籤可能有至公分級校準誤差。
- 授權限制（來源支持）：論文 Appendix A 記載 dataset 採 CC BY-NC-SA 4.0；不能假定商業散布或再包裝可行。baseline code 和 dataset 的授權要分開看。
- 判斷（推論）：OS/S³ 是「作者曾用來生成 SPEED+ 的研究系統」，但公開證據不支持把它視為可供本案下載、批次產生新場景的生成工具。已公開的 mask/pose 可用於格式參考或基準評估，不能補上 Basilisk world truth、多觀測者、track identity、JSONL/MP4 與 Windows package。
- 未知：OS/S³ 的非公開 lab GitLab 是否含可獨立批次的資料生成入口、可否輸出時間戳或替換 spacecraft model；本研究未取得該內部工具，也不推定其功能。

### E2 — SwissCube 生成資料的方法與實際發布內容

- 來源與版本：Hu et al., *Wide-Depth-Range 6D Object Pose Estimation in Space*, CVPR 2021，arXiv v1（2021-04-01），第 2 節及第 4.2 節；[arXiv HTML](https://arxiv.org/html/2104.00337)。作者程式庫 [cvlab-epfl/wide-depth-range-pose](https://github.com/cvlab-epfl/wide-depth-range-pose)，branch `master`，2026-10-11 存取。EPFL 官方實驗室介紹：[6D Object Pose Estimation in Space](https://www.epfl.ch/labs/cvlab/research/space-object-pose/)。
- 來源支持：論文第 4.2 節使用 Mitsuba 2 光譜光傳輸渲染，為 SwissCube 建立來自 CAD 的精細剛體模型，模擬 Sun、Earth、stars 和 global illumination；把 target/observer 放在約 700 km 及稍高軌道，按不同相對速度、距離及角度產生 sequence。生成 500 個場景，每個 100 frames，共 50,000 張 1024×1024 圖；400 場景訓練、100 場景測試。陰影全黑的配置被排除。
- 來源支持：作者 repo README 說 repo 含 paper dataset/code，SwissCube dataset 須從其資料連結下載，之後按 `configs/swisscube.yaml` 設路徑，並以 `train.sh`/`test.sh` 開始；作者 repo 主檔案列表包括 `dataset.py`、`train.py`、`test.py`、`evaluate.py` 等。檢視該公開檔案樹未看到 renderer 或 scene-generation 程式。`dataset.py` 載入影像、BOP annotation、相機內參、mask、旋轉與平移標註。公開下載頁由作者 README 指向： [EPFL-CVLAB-SPACECRAFT/SwissCube](https://huggingface.co/datasets/EPFL-CVLAB-SPACECRAFT/SwissCube)。
- 限制：論文用深度 `d`（不含天線的 satellite diameter）比例表示 1d–10d；軌道描述是場景設定，不足以證明有可用的時標米制軌道／完整世界狀態檔。發表目的為單一已知 rigid object 的逐圖 pose estimation，並非多物體 tracking。100 frame 有場景連續變化，但來源沒有說明實際時間步長、FPS、MP4 或運動學真值檔。
- 授權限制：作者程式庫的 `LICENSE` 標示「WDR-Pose for non-commercial purposes」（自訂非商業條款）。連結的 Hugging Face dataset metadata 標為 MIT，但上傳紀錄顯示資料由單一外部帳號上傳，而非 paper author；因此這項 metadata 不能單獨證明 SwissCube 資料、CAD/model、底層 texture 的上游權利。再散布前仍須逐項確認 dataset 與資產授權。
- 判斷（推論）：SwissCube 公開 sequence、RGB/mask/pose 資料可作為 BASTION renderer 的實作參考與日後驗收樣例；但無公開 generator source／批次 CLI／場景 API，需自行重建才能產生新目標或依 BASTION schema 輸出。Mitsuba 2 的開源不會自動公開 SwissCube 專屬場景、CAD 授權或資料生成程式。
- 未知：各序列的時間間隔／速度模型來源、position annotation 的確切原點與單位細節、提供的 model mesh 是否可轉為或再散布成 GLB，以及所有資料檔是否沿用同一授權；本輪沒有下載資料檔逐項驗證。

### E3 — 一個較接近追蹤影片的官方相鄰資料集

- 來源：Stanford SLAB [Datasets 官方頁](https://slab.stanford.edu/projects/datasets)，SPEED+ 後面的 SHIRT 條目；頁面存取 2026-10-11。
- 來源支持：SHIRT 明確延伸 SPEED+，包含 simulated rendezvous trajectories 的 sequential images；有兩個代表性 scenario（ROE1、ROE2），synthetic 與 TRON lightbox image 對應相同 pose labels。
- 限制：該頁介紹的是可下載 dataset，不是生成器；本研究沒有查 SHIRT schema、時間戳、track ID、授權或 Windows tooling。
- 判斷（推論）：若後續需要真實序列作 BASTION tracking smoke-test，SHIRT 可能比 SPEED+ 的隨機 pose benchmark 更適合作為外部參照；它仍不能替代 BASTION generator，也不應在未核實授權與欄位前納入專案資料。

### E4 — UE5 相鄰資料集 SPEED-UE-Cube

- 來源：Stanford SLAB [Datasets 官方頁](https://slab.stanford.edu/projects/datasets)、Park et al., *Spacecraft Pose Estimation Dataset of a 3U CubeSat using Unreal Engine (SPEED-UE-Cube)*；作者 [baseline GitHub repo](https://github.com/tpark94/speed-ue-cube-baseline)，頁面存取 2026-10-11。
- 來源支持：SLAB 頁說它由 Unreal Engine 5 渲染，有 30,000 張 train/validation 影像及 1,186 張 rendezvous trajectory 影像，資料集採 CC BY 4.0。作者 baseline repo 自述內容是 MATLAB pose-estimation CNN、資料標籤前處理、訓練及測試；README 引導使用者下載現成資料集，未列出 UE scene、renderer 或資料生成工具。
- 限制：它是固定 3U CubeSat 與 servicer 的 pose-estimation 資料集；trajectory 子集只有 1,186 張影像。來源未證明它提供 BASTION 要的多目標未知物、跨觀測者共同 world truth、速度／軌跡真值 schema、instance tracking labels 或可攜生成器。CC BY 4.0 是資料集頁所述授權；個別 CAD 模型及外部素材的完整權利仍須依正式資料包確認。
- 判斷（推論）：在此處比較的公開資料中，SPEED-UE-Cube 最適合作為「UE5 生成畫面與 rendezvous 序列」的外部視覺驗收候選；它不應被當成可重用生成工具。是否用於 BASTION 驗收，還要盤點下載標註欄位及授權後再決定。
- 未知：論文提到 open-loop RPOD simulation pipeline，但本輪沒有找到足以確認可公開取得、能重新產生影像與標註的該 pipeline；不能據此把資料集標成生成器。

## Decision record

- 決定：**保留 Unreal + Basilisk 的 BASTION 第一版方向；不以 SPEED+ 或 SwissCube 公開內容取代 generator。**
- 採用：借鑑 SPEED+ 的 domain-gap 對照、pose/mask 配對與相機校準習慣；借鑑 SwissCube 的 Sun/Earth/star 物理式照明、range variation、scene-held-out split 與序列概念；優先把 SPEED-UE-Cube 評估為 UE5 影像與 rendezvous 序列的外部驗收資料候選。
- 不採用為生成器：SPEED+ 的 OS/S³ 目前無一般公開下載入口；SwissCube 公開 repo 是 dataset + pose estimation pipeline，未見 renderer/scenario generator。
- 尚未測試：本輪無下載資料、安裝套件、執行程式或改動其他檔案。因此沒有任何項目標成 **project-validated**。
- 重新評估條件：若找到可合法取得的 SwissCube render scene/source 或 OS/S³ 開放生成入口，再檢查它能否輸出時間戳、米制 world truth、多 observer、mask、穩定 instance IDs，並能在 Windows standalone 重現。

## 標籤彙總

- **Source-supported：** SPEED+ 的資料集構成、OS/S³/TRON 生成來源、pose label、mask 可取得性、資料授權；SwissCube 的 Mitsuba 2 場景方法、500×100 sequence、影像/pose/mask 資料及作者公開 repo 用途；Stanford 公開的 S³ 存取條件、SHIRT 說明，以及 SPEED-UE-Cube 的 UE5、trajectory 子集與 dataset license 說明。
- **Inference：** SPEED+、SwissCube 與 SPEED-UE-Cube 的已檢查公開包都不足以直接生成 BASTION 第一版資料；SwissCube 的物理式光照／尺度設計與 SPEED-UE-Cube 的 UE5 trajectory 影像分別適合作不同驗收參考；不應把 SwissCube dataset 的 MIT metadata 當成完整上游資產再授權。
- **Project-validated：** 本紀錄不含任何專案實測，全部未驗證。

## 路由

- 目前模組：Decide
- 已完成：已形成「保留 BASTION generator；取用兩資料集作設計與評估參照」的決策記錄。
- 尚缺：若要實際重用任一資料，需逐檔確認下載版本、標註欄位、模型資產來源與可再散布授權；若要驗證 pipeline，需在本機建立不依賴私有 S³ 的 smoke-test 場景。
- 下一步：先查 SwissCube/SHIRT 的正式下載欄位與授權，再決定是否把其中一者納入測試集；預估 10 分鐘可完成來源盤點。
