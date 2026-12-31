# 跨組織光學觀測與軌道交換：#61 研究

2026-12-26；閱讀約 8–10 分鐘。這是 V2-15 的研究建議，**尚未批准交換介面，也未實作轉換器**。

## Frame：要決定什麼

問題：不同組織、不同相機的衛星，如何交換可重算的觀測與軌道？停止條件：確認標準版本與適用邊界、逐欄對照現有資料、提出與每星相機數量無關的最小交換內容及驗證下一步。

建議（**inference**）：先試 **TDM 角度觀測＋OEM 觀測者星曆＋OPM 軌道解**，另訂機器可讀、版本化的交換設定檔（ICD）補足誤差與曝光語意；保留內部 tracks.bin。不是選一個格式取代全部資料。每星相機數量由使用者另行決定，本研究不預設一台或多台。

標籤：**source-supported**＝下列已開啟的一手標準／倉庫程式支持；**inference**＝本研究的映射、限制或建議；**project-validated**＝本專案實測。靜態程式核對不算互通實測。

## Evidence：實際開啟的原文

只使用 CCSDS 官方 Blue Book；日期依 PDF 封面／文控頁，不用網址上傳月份代替出版日期。下表頁碼為書內頁碼；連結 `#page` 為 PDF 頁次。

| 來源 | 確認版本／日期 | 實際開啟並用於判斷的位置 |
|---|---|---|
| [TDM](https://ccsds.org/Pubs/503x0b2c1.pdf#page=23) | CCSDS **503.0-B-2**，Issue 2，2020-06；含 Cor. 1，2021-10（封面、文控 v） | §3.3.1（3-5–6）；表 3-3（3-7–12、3-15–16）；§3.3.2.6（3-19）；§3.4.15–16（3-22–23）；§3.5.4、3.5.6（3-33–34）；§4.3.9–10、4.4（4-3–4）；例 E-16、[E-22](https://ccsds.org/Pubs/503x0b2c1.pdf#page=98) |
| [ODM](https://ccsds.org/wp-content/uploads/gravity_forms/5-448e85c647331d9cbaf66c096458bdd5/2026/10/502x0b3e2tc11.pdf#page=7) | CCSDS **502.0-B-3**，Issue 3，2023-04；文控 v 列 EC 1＝2024-05、EC 2＝2025-11、Cor. 1＝**2026-09** | §2.1–2.4（2-1–2）；§3.2、表 3-2／3-3、§3.2.4.10（3-2、3-4–8）；§5.2.3–5.2.5（5-4–8）；§6.2.7（6-29–31） |
| [CDM](https://ccsds.org/wp-content/uploads/gravity_forms/5-448e85c647331d9cbaf66c096458bdd5/2025/01/508x0b1e2c2.pdf#page=16) | CCSDS **508.0-B-1**，Issue 1，2013-06；含 Cor. 2，2021-10（封面） | §3.1.2（3-1）；§3.3–3.5、表 3-1／3-4（3-2–4、3-7–10）；例中狀態／RTN 共變異數（3-15） |
| [ADM](https://ccsds.org/Pubs/504x0b2.pdf#page=15) | CCSDS **504.0-B-2**，Issue 2，2024-01（封面／authority） | §2.1–2.5（2-1–3）；§4.2.3、表 4-3（4-3–6）；§B4 ACM 姿態型別表（B-2） |

**source-supported**：TDM 是觀測資料，ODM 的 OPM／OMM／OEM／OCM 是不同軌道表示；CDM 是單次交會訊息，ADM 是姿態。TDM 表 3-3 限定 metadata 關鍵字（§3.3.1.7），不能自行塞入 `ANGULAR_COVARIANCE` 後仍宣稱標準 TDM。

**source-supported（TDM）**：表 3-3，3-8 明許 `PARTICIPANT_n=UNKNOWN`，例子就是初始太空監視偵測；例 E-22（PDF 98）用 UNKNOWN、`PATH=2,1`、RADEC／EME2000、MAG 與年度光行差校正。表 3-3，3-15–16 另有 `CORRECTION_ABERRATION_YEARLY`／`CORRECTION_ABERRATION_DIURNAL`，為 metadata 純量，單位隨對應觀測值，搭配 `CORRECTIONS_APPLIED`。**inference**：它們不是低軌觀測者逐筆光行差向量／模型；時變處理與分段仍須 ICD，未知目標本身已有標準表示。

存取限制：未含勘誤的 `https://ccsds.org/Pubs/503x0b2.pdf`、`502x0b3.pdf` 未能開啟，後來使用上表官方檔案；嘗試的 `508x0b2.pdf` 也未能開啟，**沒有核實 CDM Issue 2，亦不據此宣稱它不存在**。官方出版目錄搜尋摘要的 ODM 勘誤月份與 PDF 文控不同，本研究固定引用已讀 PDF 的 2026-09；實作前須再與合作方鎖版，不宣稱這是所有格式的最新版本。

## 現況逐欄對照

**source-supported（倉庫）**：以 main `0b4a180463c643bc303b3db07e437b3dda84ebb6` 為核對起點，並在 main `477f7ed82474876e59345314846089a3decad540` 重核（`od/m2.py` 已多了有假警報時的連結與 `false_per_sr` 參數，層級 B 依此撰寫）：[02 §5](../../../02_架構與資料規格.md)、[od/data.py](../../od/data.py)、[od/ideal.py](../../od/ideal.py)、[od/m2.py](../../od/m2.py)、[od/fit.py](../../od/fit.py)、[od/m5.py](../../od/m5.py)、[ideal_geometry.py](../../blocks/ideal_geometry.py)、[sensor_scene.py](../../adapter/sensor_scene.py)、[run_od.py](../../tools/run_od.py)。新版另有 [od/detections.py](../../od/detections.py) 的 detections.npz（四欄量測＋rate_hz／來源 metadata），未改 tracks/catalogue 的上述缺項；M1 提供逐光點 sigma，表內等向擾動只指 ideal 路徑。下表是靜態介面核對，不代表外部資料已可匯入。

| 欄位／語意 | tracks.bin／catalogue.json 現況 | 差異與交換要求（inference，標準依據見來源表） |
|---|---|---|
| 版本、來源、識別 | **有／缺**：binary v2（V2-15）、catalogue schema、provenance、檔案 SHA256；observer（相機）與 satellite（觀測衛星）都是局部整數，軌道靠清單位置與 tracklet 索引，無全球 sensor／observation ID | TDM participant／TRACK_ID、ODM object／message ID 需對照表；區分平台、感測器、觀測、候選解，未辨識目標不冒充已知實體 |
| 觀測值／角度型別 | **有／不同**：`u[3]` 單位向量，觀測者→目標；ideal 由 RA／Dec rad 轉入 | TDM `ANGLE_TYPE=RADEC`、ANGLE_1／2 為 **deg**（§3.5.4）；ICD 固定第一角是 RA 而非 hour angle，配對同一筆兩角；不要當 AZEL |
| 座標軸與原點 | **有約定／缺自述欄**：文件定 GCRF；LOS 是觀測者中心，狀態是地心 | TDM REFERENCE_FRAME 的原點在天線參考點；ODM CENTER_NAME／REF_FRAME 分開。須指明相機光心與導航參考點的桿臂；GCRF、ICRF、EME2000、TEME 不只改字串，映射／轉換須驗證 |
| 絕對時間、時間系統 | **不同／缺**：sample `t`、`t_epoch_s` 為 scenario epoch 後秒；來源 scenario 可追溯，檔內無獨立 TIME_SYSTEM／完整 epoch 契約 | TDM data epoch 由 TIME_SYSTEM 決定，creation／start／stop 另規定 UTC（§4.3.10）；須攜帶 epoch、時間系統、秒定義與轉換資料版本，明訂跨閏秒行為，不能只依檔名或附一個 Z |
| 曝光起／中點、時鐘 | **缺**：ideal 用 frame/fps；sensor_scene.light 取 `t±exposure_s/2`，表示該模擬以 frame 時刻為中心，但 tracks 未記錄曝光長度／代表時刻／時鐘誤差 | TIMETAG_REF 是發射／接收，非起／中點。TDM INTEGRATION_* 說明 Doppler／normal point，不能未約定就當光學快門；ICD 補曝光區間、有效接收時刻、時鐘偏差是否已校正與不確定性 |
| 每筆角度誤差 | **有／不足**：單一 `sigma`＝兩個切平面軸各自 1σ（rad），ideal 獨立等向擾動；不是 RA 的 σ | 補完整 2×2 切平面共變異數（rad²）、基底、隨機／系統項、共用誤差群。TDM 已讀欄位不提供這個矩陣；用連結附檔，不臆造標準關鍵字 |
| 原始／衍生觀測 | **不同**：M2 `_thin` 可把多筆濃縮成擬合方向與代表時間，n_detections 不等於 sample 數 | 標明 raw／normal-point 類別、聚合支援區間、來源觀測 ID 與相關性；濃縮樣本不偽裝成獨立原始曝光 |
| 觀測者位置／速度 | **有／不同**：sample 內 pos m、vel m/s；ObserverStates 用三次 Hermite 插值 | OEM 可攜時序狀態；ICD 要求每筆直接附狀態或可解決的星曆版本連結、有效區間與插值方法；要能在該接收時刻重建光心狀態 |
| 觀測者導航誤差 | **有欄位／不足**：v2 每個 sample 有 `pos_sigma`（位置每軸 1σ，m），目前都是 0，大於 0 時 M3–M5 拒絕；無導航共變異數與速度誤差；ideal 明示導航／姿態取真值 | 要求位置誤差，交換狀態時以有 epoch／frame 的 6×6 導航共變異數及位置—速度交叉項承載；OEM 共變異數雖可選，本設定檔要求提供或明記未知，未知不當零 |
| 目標狀態／共變異數 | **有／不同**：catalogue state 6、epoch、`cov_upper` 21（上三角 row-wise）、chi2／dof；未擬合可 null。fit.covariance 有弱先驗 | OPM 的 6×6 與 OEM covariance 用下三角／epoch／frame；先解包矩陣再換單位、排序。另附先驗、模型、觀測支援與候選身分；有矩陣不等於高斯或外部校準已成立 |
| 光行時／光行差／折射 | **缺欄位**：ideal_geometry 明示未做 light-time／aberration／refraction、無閏秒處理；fit 同時刻幾何 LOS | TDM 已有 YEARLY／DIURNAL 光行差關鍵字（表 3-3，3-15）；segment 純量不足以描述逐筆時變效應。ICD 仍須宣告幾何／視位置、各校正與模型；CORRECTIONS_APPLIED 不能單獨代表全部效應 |

**inference**：導航、指向、時鐘與同批校準常可能形成共用誤差；不能把每筆 σ 縮小後一律當獨立，也不能把已含於角度協方差的姿態誤差重複加一次。這些需要誤差來源／相關性宣告，不由相機品牌決定。

**source-supported（接收端限制）**：`od/fit.py` 的 Sightings 只接收單一 sigma，pos 視為精確；沒有 2×2 角度矩陣、導航 6×6、時鐘或跨筆相關性的入口。**inference／待做**：收下完整誤差不等於已用於擬合，須另驗證接收端量測模型；完成前輸出標示「未計入導航／相關誤差」，不得宣稱涵蓋交換契約的全部不確定性。

**source-supported（M2 也一樣）**：`data.Measurements.sigma` 每筆也只有一個數。`od/m2.py` 用它決定連結範圍；`_thin` 濃縮時把各筆誤差當成獨立，讓 sigma 隨筆數縮小。**inference／待做**：B 的接收端在進 M2 之前，要先訂出 2×2 共變異數換成單一 sigma 的規則，建議取最大主軸（最大特徵值的平方根），寧可偏大。共同偏差（指向、時鐘、校準）必須和隨機誤差分開保存，不可併入這個 sigma 後隨濃縮縮小；濃縮之後再另外計入。

## Decide：格式逐項結論

以下全部是 **inference／待使用者批准的選型**，不是宣告符合標準。

| 格式 | 決定與用途 | 最小下一步／改判條件 |
|---|---|---|
| TDM | **調整並測試**：校準後角度觀測；未知目標已有 UNKNOWN／例 E-22。待確認的是**觀測者在太空**的用法：§3.3.2.6 提及導航相機，但 §3.5.4.1 仍用地面天線措辭 | 一份 RADEC＋ICD 誤差／曝光附檔，雙方互讀；確認太空觀測者的 frame／PATH／光行差處理；無法無歧義表達時保留自有觀測封裝，不聲稱完整相容 |
| OPM | **調整並測試**：單 epoch 候選／擬合狀態與共變異數 | 一筆 M5 解 round-trip，保留未知物體與候選解 ID；若接收方要長時高精度預報，改用 OEM／再評估 OCM |
| OMM | **拒絕作為目前 state/cov 的直接替代**：平均根數與其理論不等於瞬時狀態 | 僅在明確需要平均根數／SGP4 互通且已有估計／轉換驗證時重評；不把兩體擬合根數改名輸出 |
| OEM | **調整並測試**：觀測者星曆；需要時也可交換目標時序 | 短星曆含 covariance、時間／座標、插值有效域；若對方只給無誤差星曆，資料可存但不能宣稱已滿足不確定性處理 |
| OCM | **延後**：軌跡、共變異數時序等較完整封裝 | 對方需要模型／大量解管理而 OPM＋OEM＋ICD 不足時，挑 §6 的共同子集與一致性測例 |
| CDM | **延後**：交會結果交換，不能代替觀測或全目錄 | 有外部交會接收者時另鎖版；先驗證 TCA、狀態與 RTN covariance 的轉換／單位，再談 Pc 方法語意 |
| ADM（APM／AEM／ACM） | **延後**：已提供慣性 LOS 時，姿態不必成為每筆強制資料；需分享 body/pixel 方向時才評估 AEM 時序，APM 單時刻、ACM 完整描述 | 用帶明確 A→B 方向、四元數定義／順序、時間與相機到本體校準的短序列驗證；ADM 本身不代替相機內參與光心校準 |

## 最小交換契約（與每星相機數無關）

**inference**：以下是「參與含誤差 OD 所需的最低語意」，不是 CCSDS 全部必填欄位的轉錄；標準的 header／metadata 必填項仍須遵守。共用欄可放 manifest／ICD／OEM，**每筆都必須能解析到指定版本**，不必重複傳全部內容。缺失可接收作待補資料，但不可把未知誤差默認為零後用於完整 OD。

兩種交付層級都用下表的觀測語意；差別在接收端從哪一步開始。這是交換資訊的最低需求，仍須格式轉接與上述誤差模型改造，不表示現行程式能直接讀 CCSDS：

| 層級 | 額外必需內容與接收端邊界（inference；依 od/data.py、m2.py、m3.py、m5.py、run_od.py） |
|---|---|
| **A：已分組 tracklets，足供 M3–M5** | **tracklet ID 與每筆所屬分組必填**，連到 sensor／observer；每條至少 2 個樣本、時間嚴格遞增，附原始偵測數、第一次／最後一次偵測時刻。濃縮後也保留原始起迄與來源範圍；M5 的解 epoch 取全組原始觀測起迄中點，不能用濃縮樣本端點替代。M3 可重算候選，不必先提供候選解 |
| **B：單筆 detections，還需 M2** | 每個 sensor／時段另附影像號與時間排序規則、frame 零點、影像間隔／rate_hz、可容許缺幀／gap 規則；**`false_per_sr`（每張影像、每 sr 的預期假警報數）必填**，由交付方以自己的偵測器與門檻實測，並附門檻與測量條件；確定沒有假警報時明記 0。沒有這個值就是待補資料，不當成 0，也不可由像素寬度與 FOV 推算（理由見下）。這些不必每筆重傳；FOV 不代替時序。現在 M2 是單一 fps 介面，異步／不同率感測器還需轉接與驗證，不能宣稱可直接混入 |

**為什麼寬度與 FOV 算不出假警報密度**：**source-supported（倉庫）**：`od/m1.py` 的 `false_alarms_per_sr` 是 `FALSE_PER_PIXEL × 焦距²`（焦距以像素計）。寬度與 FOV 只給得出焦距；`FALSE_PER_PIXEL = 2e-7` 是 BASTION 自己的偵測器在 `detect_snr` 5 時的實測值，不是相機參數。交付方若只有每像素、每張影像的假警報率 p，可自行用 p × 焦距² 換算（畫面中心附近）後填入。**project-validated（PR #89 審查實測，合成資料）**：只有假警報、每張 4 個（約為 BASTION 的 20 倍）、118,500 張影像，用真正的密度得到 0 條假 tracklet，由寬度與 FOV 推算則得到 5 條，而且不會報錯。**接收端待做**：`tools/run_od.py` 的 `false_alarm_density()` 目前對任何偵測檔都由情境的寬度與 FOV 代入 BASTION 的常數；接收外部 B 資料前，要改用交付方的值，缺少時拒用。

**source-supported**：TDM TRACK_ID 只要求在對應 sensor 的 track 中唯一（表 3-3，3-7）；**inference**：須以 ICD 把它映射到 A 的完整分組與起迄語意，不能僅憑同檔／同時間猜分組。B 未分組資料不得直接當 A 輸入 M3。

| 每筆須可取得 | 最低內容 |
|---|---|
| 身分與來源 | 組織 namespace、平台 ID、sensor ID、唯一 observation ID、格式／ICD／校準版本；A 必附 tracklet 分組，B 依上述時序／感測器描述交付；候選解關聯可選，未知目標明記 unknown；原始／聚合類別與來源範圍 |
| 時間 | 絕對有效**接收**時刻＋TIME_SYSTEM；曝光起迄／長度及代表時刻定義；時鐘偏差／漂移、已否套用、剩餘不確定性與共用群。rolling shutter 必須可重建該量測有效時刻，不能只傳整幀起點 |
| 方向與隨機誤差 | 校準 LOS（向量或明訂 RADEC）、方向的軸／觀測者光心原點、角度單位、2×2 切平面共變異數與基底、系統偏差與跨筆相關性／未知狀態 |
| 觀測者狀態與誤差 | 同接收時刻光心 pos／vel、原點／frame／單位、導航 6×6 共變異數與 epoch；或上述 OEM／校準桿臂的版本連結、插值與有效區間；與方向／時間誤差交叉相關是否忽略及理由 |
| 校正與有效性 | 幾何／視位置；light-time、aberration、refraction 各自的未做／已做及模型版本；品質／拒用旗標；誤差是否已含姿態、導航、時鐘，避免漏算／重算 |

不要求每筆傳像素或影像；**A** 已校準並分組時不強制 FOV／FPS，**B** 必須能解析上述時序與 gap，並附交付方自己的 `false_per_sr`（或明確的 0）。相機數量未定；每個 sensor 的描述可共用，不把一台相機等同一顆衛星。

軌道交換另需：解 ID／物體識別或 unknown、解的 epoch／時間系統、state 與 frame／center／單位、6×6 covariance（同 epoch、frame、排列與單位）、模型／先驗／有效區間、來源觀測／關聯與相關性。無 fit 或無 covariance 必須保留其狀態，不能輸出假的零矩陣。

**source-supported（本專案數值）**：力模型為二體，`od/orbit.py` 的 `MU=3.986004418e14 m³/s²`；`od/fit.py` 的 covariance 弱先驗為各位置軸 1σ＝`2e6 m`、各速度軸＝`5e3 m/s`，以 `diag(1/PRIOR²)` 加入資訊矩陣，**不加進狀態解的目標函數**。另有特徵值下限的數值處理。**inference**：交換時必附這些模型／常數／先驗、先驗作用的 epoch／座標及處理版本，並附 chi2／dof；融合前須辨認共享先驗與共享觀測，不能把兩個輸出直接視為獨立資訊，也不能假設只減去先驗就能精確反推原始資訊。

### 一個可重算的陷阱例（inference）

假設曝光起點是 epoch 後 100 s、曝光 0.020 s，均勻曝光中點才是 100.010 s；若觀測者速度 7,500 m/s，只差 0.010 s 就移動 75 m。這是算例，**不是 BASTION 實測誤差**。非均勻拖影的有效時刻還須由量測模型定義。

狀態 m→km 用 `A=diag(0.001,…,0.001)`（六維），共變異數用 `A C Aᵀ`，不是乘 0.001；位置—速度交叉項同樣要換。OPM／OEM 的下三角與現有 cov_upper 順序也不能原封複製。等向切平面 1 arcsec 在 Dec＝60° 時對應 RA 的局部 σ 約 2 arcsec，而非 1；極點附近應保留切平面表示，不能用除 cos(Dec) 硬轉。

## 下一步與完成界線

**project-validated：本輪沒有標準轉換器或外部互通實測**，也未驗證混合相機 OD 的數值驗收。文件與原始碼對照不能證明符合 CCSDS。

**inference／最小下一步**：經使用者批准後，先訂一頁 ICD 與兩個組織的極小 A／B 固定樣本：不同 sensor ID、曝光時刻、角度基底、導航 covariance，含未知目標與濃縮觀測。測 TDM＋附檔／OPM／OEM 往返的單位、時間、矩陣排序與 A 分組保持；測 B 缺影像間隔、缺 `false_per_sr`（即使附了寬度與 FOV），以及缺 epoch／frame／誤差／校正狀態時明確拒用或待補；明記 0 時可接受。另測 2×2 換成單一 sigma 的規則，以及共同偏差不隨濃縮縮小。接收端擬合另驗證完整誤差的使用；先用秒級小測例，不生成世界或影像。

改判觸發：合作方格式限制、新 Blue Book／勘誤改變語意、誤差相關性無法保存、往返後 OD 改變，或輸入改為像素／body 方向。這些任一發生就回到 Evidence。本研究只完成 #61 的標準評估部分；混合相機介面、生產 schema 升版與使用者批准仍屬後續工作（Refs #61）。
