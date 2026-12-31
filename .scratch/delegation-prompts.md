# 外包提示詞迭代紀錄

規劃、實作與審查依 [06 第 4 節](../06_工作流.md) 分工。每次委派記一筆：用途、負責者、工具／模型、提示詞版本、結果品質、下次怎麼改。好用的寫法沉澱到「範本」。

## 委派規則（現行）

供應商依 [06 第 4 節](../06_工作流.md) 的規則從[名冊](../.agents/providers.md)選，不寫死順序。啟動前先查既有工人、負責者、分支與 PR；每張票只有一位負責者，換人前先確認原工人已停止並記錄進度。逾時或空回覆時，先查原工人是否仍在執行，不重送。工人不再往下委派。審查由未參與實作的 agent 用全新 session 執行。

使用 agy 時先查 `agy models`，依名冊限制與任務難度選當時可用的模型。`ax.ps1` 的 `-Mode auto` 可改檔及在沙箱內跑測試；`-Mode accept-edits` 只改檔，不給模式為唯讀；`-Timeout` 預設 600 秒。不因委派放寬權限。規劃者與使用者的批准關卡不變。

## 範本

（每份實作提示詞都要加：不准修改驗收腳本的比較方式、不准用自訂 __eq__ 等方式繞過檢查；驗收期望與規格不符時在回覆中列出，由規劃者決定。）

```text
任務:<一句話目標>,<唯讀 | 可改檔>。
背景:<權威文件/分支/前提,三行內>
範圍:<路徑清單>;不可碰:<路徑>
步驟/判準:<條列>
輸出格式(繁中,N 字內):<固定欄位>;最後一行列不確定項目。不要貼檔案內容。
```

寫程式的提示詞另外要有（P6–P9 累積）：
- 被測接口或要呼叫的函式：**貼真實的資料片段與呼叫片段**，不要只描述欄位名稱。
- 資料規模（物體數、樣本數），讓它避開只在小資料可行的寫法。
- 有「檢查後重做」或多階段流程時，寫明順序；錯誤一律丟例外，不可吞掉。
- 還不存在的檔案要先說「不存在，不要去找」。
- 長提示詞放 `.scratch/prompts/<票>-<片>.txt`，用 `Get-Content -Raw -Encoding UTF8` 讀進 `-Prompt`；用 agy 時透過 `ax.ps1`，它會依模式自動加 shell 限制，並把雙引號換成全形。

## 紀錄

### 工作流文件預審

主控負責 `docs/lean-handoff`，基準 `44f1329`。已查 AO、分支與開啟的 PR。#158 部分手冊重疊，負責人已退出。#169 停止開發，兩者都不接管。預審 v1 僅讀本機文件差異，集中回報誤派工、重跑或降低驗收門檻的反例。AO 的 Claude Code（bastion-69）登入失敗，確認該輪停止後改用全新 Codex session 獨立預審。

bastion-70 指出預審期間的 session 存續、審查名額與自動派工的模型選擇三處矛盾。修正後只複查三處，全部通過。#171 追加名冊與集中提問規則時，主控核對原分支、PR 和負責人，沿用該獨立審查者，只看新增差異。

以下為歷史提示詞與實測紀錄，保留當時的模型、指令、失敗與教訓；其中的供應商優先順序、配額備援與啟動建議不是現行規則，請以本檔上方及 06 第 4 節為準。

### P1 — 全專案冗餘盤點(2026-11-12)
- 工具/模型:`ax.ps1`,gemini-3.8-flash-high,唯讀,timeout 900s
- 提示詞重點:列出權威文件;指定 A 可刪 / B 可合併 / C 不該進 git / D 根目錄;每項「路徑—理由—信心」;要求用 grep 確認引用
- 結果:**失敗,空回覆**(exit 0)。同模型跑簡單提示詞正常回覆 OK,所以工具本身沒壞;推測長時間代理任務沒在時限內給出最終答案,而舊版 ax.ps1 用 `2>$null` 把錯誤丟掉,無從診斷。改由 Claude 用 `git ls-files` / `git grep` 自行盤點(約 4 個指令)。
- 教訓:
  1. 能用幾個 git 指令算出來的盤點,不要外包給代理(代理要逐檔讀,慢又不穩)。外包只給「需要讀懂內容」的工作。
  2. 一次只給一個小範圍(例如單一資料夾),不要整個 repo。
  3. ax.ps1 已改成把 stderr 寫進 `%TEMP%\ax-last.err.log`,空回覆時印出最後 20 行。
  4. 在 PowerShell 5.1 用 `git grep -- <pathspec 清單>` 時,中文檔名會被引號包住而比對失敗;改成不給 pathspec、對輸出再過濾,並加 `-c core.quotepath=false`。
- 下次改進:P2 起每個提示詞只處理一個資料夾,並要求「先列出你讀了哪些檔」,以便判斷有沒有偷懶。

### P4 — 改寫後的根文件連結與路徑檢查（2026-11-15）
- 工具/模型：`ax.ps1`，gemini-3.8-flash-high，唯讀，timeout 600s
- 提示詞重點：明列 7 份文件；4 條可檢查的判準（連結存在、02 模組路徑、03 腳本名稱、舊檔名殘留）；只列問題，最後回報讀檔數與路徑數；明說不要跑 shell
- 結果：成功，回報 0 個問題，7 份文件、34 個路徑。Claude 用 PowerShell 的 Test-Path 全量複核，同樣是 0 個問題。
- 教訓：「存在性檢查」這類有明確判準的唯讀任務，Flash 可靠；但複核只需一個指令，以後這種規模（少於 10 份文件）直接自己跑指令即可，外包只用在需要讀懂內容的檢查。

### P5 — 每版挑最清楚的輸出片段腳本（2026-11-15）
- 工具/模型：`ax.ps1`，claude-sonnet-4-6，accept-edits，只新增 `.scratch/pick_records.py`
- 提示詞重點：給兩種影像存放格式、uint16 mask 解碼、版本家族前綴表、「清楚」的判準（mask 像素數，同分比亮度）、每 5 幀抽 1 幀、禁止刪除與移動
- 結果：程式結構好，判準照做；但**只掃 run 的第一層**，而實際事件在 `capture/rendered/fleet/events/...` 這種深層路徑，照原樣會找不到任何片段。中途使用者改了需求（要片段，不是單張影像），由 Claude 改了兩處：改成遞迴找片段、改成移動整個片段資料夾。乾跑確認後才實際執行。
- 教訓：提示詞要**貼一兩個真實路徑範例**（Claude 先用指令查好），不要只描述相對結構；資料夾結構的假設是最容易錯的地方。

### P6 — T00 `verify_all.py`（2026-11-15）
- 工具/模型：`ax.ps1`，claude-sonnet-4-6，accept-edits，只新增一個檔
- 提示詞重點：REGISTRY 結構與初始分組、subprocess 參數逐一寫明、進度與失敗尾段格式、JSON 報告鍵、回傳碼
- 第 1 次：**agy 拒收**（exit 2，`unexpected argument`）。PowerShell 5.1 把提示詞裡的雙引號當成參數邊界切開。
- 第 2 次：檔案寫好、內容照做；但寫完後代理想跑 shell 自我檢查被拒，所以回覆是空的（exit 0）。**空回覆不代表沒做事，先看 `git status`。**
- Claude 補一處：逾時時 `exc.stdout` 可能是 bytes。
- 教訓：(1) 提示詞內**不要用雙引號**，改用「」或不加引號；(2) accept-edits 模式也要寫「不要跑 shell 自我檢查」，否則最後一步被拒、回覆變空白。

### P7 — T03 驗收腳本 `verify_orbit_generator.py`（2026-11-15）
- 工具/模型：`ax.ps1`，claude-sonnet-4-6，accept-edits，提示詞放在 `.scratch/prompts/t03-verify.txt`
- 提示詞重點：被測接口（函式簽名、輸出檔、實體順序）、9 項判準與門檻、獨立參考解的寫法、報告格式
- 第 1 次：讀完文件後就結束，沒寫檔、沒錯誤（推測是去找還不存在的 spec 檔後停下）。第 2 次在開頭加「這些檔還不存在，不要找，直接寫完整檔案」就成功。
- 結果：結構與報告格式好；但有 4 個錯：(1) 猜錯 `initial_state` 欄位名（`x_m`…，實際是 `position_m` 清單）；(2) `Trajectory()` 傳資料夾而不是 `.bin`；(3) 先建好理想層輸出資料夾，`run()` 會拒絕；(4) 用角度根數做 Kepler，近赤道軌道會壞。Claude 改用通用變數法（Curtis Alg. 3.3/3.4）並先單元自測（週期回原點 3e-8 m、雙曲能量相對誤差 5e-16、往返 1e-7 m）。
- 教訓：(1) 提示詞要**貼真實的資料片段**（例如一個 `initial_state` 的 JSON），不要只說欄位存在；(2) 寫明「哪些資料夾必須不存在」；(3) 數值演算法指定要用哪一種（通用變數法），不要讓它自己選；(4) 測試還沒有被測程式時，要先講清楚，否則代理會停下來。

### P8 — T03 第 1 片：schema、軌跡分組、GMAT 日月引力（2026-11-15）
- 工具/模型：`ax.ps1`，claude-sonnet-4-6，accept-edits；`.scratch/prompts/t03-impl1.txt`
- 提示詞重點：只准改 4 個檔；貼真實的物體 JSON 片段與 GMAT 範例檔路徑；上界公式、安全係數、分組與 memmap 寫法逐條寫明；要求點質量情境結果不變
- 結果：一次完成，邏輯正確。Claude 改兩處效能問題：(1) 用 `bytes(...)` 預先配置整個檔（5 天 500 物體約 5.7 GB 進記憶體），改成 `truncate`；(2) 逐實體 Python 迴圈寫 memmap，改成一次花式索引。另補 `world/` 資料夾（舊程式就有的隱含前提）。驗證：點質量軌跡與舊程式**逐位元相同**；`--tier gmat` 12/12。
- 教訓：提示詞要寫出「規模」（例如 30,000 物體、21 萬個樣本），否則它寫出只在小資料下可行的程式。

### P9 — T03 第 2 片：產生器、交會設計、spec（2026-11-15）
- 工具/模型：`ax.ps1`，claude-sonnet-4-6，accept-edits，timeout 1500s；`.scratch/prompts/t03-impl2.txt`
- 提示詞重點：接口照驗收腳本；貼來源情境的鍵、物體 JSON、相機與 SolarSystem 的呼叫片段；各類軌道的設計公式；決定性要求；check 流程
- 結果：大致可用（10 項中 9 項第一次就過或只差小改）。Claude 修了 4 處：(1) 產生器自己拒絕 j2（應交給 trajectory 報錯）；(2) **check 在寫完 scenario.json 之後才跑，重抽的目標沒寫回去**（設計錯誤，重抽形同無效）；(3) check 出錯時只記錄就 `break`，等於沒檢查；(4) 碎片群逐片重抽，各片母體不同，不再同點解體。
- 教訓：(1) 有「檢查後重做」的流程時，提示詞要寫明**順序**（先檢查、替換，再寫檔）；(2) 錯誤處理要寫明「出錯就丟例外，不可吞掉」；(3) 群組物件（碎片群）的重抽單位要明講。

### P10 — T11 驗收腳本與實作（2026-11-15）
- 工具/模型：先試 `ax.ps1` claude-sonnet-4-6 → **429 配額用完**（約 3.5 小時後重置）；備用 `cx.ps1` → **Codex 設定的模型 `gpt-6.1-sol` 不支援 ChatGPT 帳號**，而且 `cx.ps1` 把所有輸出丟到 `$null`，失敗時什麼都看不到。改用 `ax.ps1` gemini-3.8-flash-high（accept-edits）。
- 提示詞：`.scratch/prompts/t11-verify.txt`、`t11-impl.txt`，沿用 P6–P9 的範本（貼真實片段、寫明不存在的檔、寫明只能改哪些檔、寫明順序與亂數串流）
- 結果：**兩次都一次成功**。驗收腳本 736 行，接口與資料夾規則全對；實作的 diff 完全照規格（含「另開亂數串流，軌道不變」）。8/8、`--tier gmat` 13/13。
- 教訓：(1) 規格寫到這個細度時，Flash High 也能寫出正確的程式；選模型時，提示詞的完整度比模型等級重要。(2) `cx.ps1` 需要修：不要把輸出丟到 `$null`，並指定可用的模型（目前帳號不支援預設模型）。(3) 配額用完時的順序：Sonnet → Flash High（附完整規格）→ Claude 自己。

### P11 — T12 驗收腳本與實作（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits（Sonnet 配額仍用完）；`.scratch/prompts/t12-verify.txt`、`t12-impl.txt`
- 提示詞重點：規格放在 02（公式與來源先寫進手冊），提示詞只指向它；貼量測表真實欄位、`TrajectoryReader.sample` 用法、太陽實體索引；寫明只能改哪些函式
- 結果：實作一次通過 5/5。驗收腳本錯 1 處：手算「視線切過地球邊緣」的切點座標 x、y 對調（應是 `(R²/d, R·cosα)`），Claude 修正。實作漏 1 處連帶影響：`read_measurements` 回傳多了整數 `table_version`，舊函式 `drop_event_rows` 把所有鍵當欄位而壞掉（`verify_all` 抓到）。
- 驗收的驗收：所有差值都是 0，太乾淨而起疑；用「改常數、改輸出」三種變異確認判準確實會失敗。
- 教訓：(1) 幾何手算案例要自己核對，Flash 會把座標分量寫反；(2) 改回傳結構（加鍵）時，提示詞要叫它列出並檢查所有呼叫端；(3) 結果「全部剛好 0」時做變異測試，證明測試不是同義反覆。

### P12 — T13 驗收腳本（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t13-verify.txt`
- 提示詞重點：05 對 T13 的接口寫得不夠細，Claude 先自己把接口定死（`build()` 簽名、`tracklets/` 與 `tracklets-noisy/`、以 `source_row` 對應的 `measurements.npz`、每種誤差的數學模型）再交出去
- 結果：一次寫好，901 行；用時超過 10 分鐘（前景工具逾時後轉背景，等 agy 程序結束即可，不要重開第二份）。Claude 改 1 處：姿態誤差的期望值原本用近視軸近似 `σp²+σy²+σr²θ²`，視場邊緣誤差可到 7%，會吃掉 ±5% 的容許範圍；改成精確的 `Σσᵢ²|aᵢ×los|²`。
- 教訓：(1) 規格不夠細時，Claude 先定接口與模型再外包，外包的人就不用猜；(2) 統計判準的期望值要檢查近似誤差是否小於容許範圍；(3) 長任務直接用 `run_in_background`，再用 `Wait-Process agy` 等它結束。

### P13 — T13 實作（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t13-impl.txt`
- 結果：第 1 次 agy 想跑指令被拒，什麼都沒寫；第 2 次在提示詞加「只用寫檔工具」後一次寫好，6 項驗收過 5 項。沒過的 rendered_vs_ideal 是判準問題（延展目標量遮罩重心 vs 參考點），停下來問使用者，決定只對點狀目標（≤ 4 px）判定、延展目標列成 T15。
- Claude 複核時發現規格偏差：`source_row` 寫成 0..N 流水號，沒有用 measurement_id／量測表列號。驗收只用它在同一來源內 join，所以沒抓到；Claude 手改。
- 教訓：(1) 驗收沒檢查的規格欄位，外包結果常會偷懶，Claude 驗收時要對照提示詞逐欄看；(2) 這台電腦的 Python 在 `Simulation/.setup-cache/python313-embed/python.exe`，用 Python `write_text` 改檔會寫成 CRLF，寫檔時要指定 LF 換行，或改完再去掉行尾 CR。

### P14 — T04 驗收腳本（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t04-verify.txt`
- 提示詞重點：Claude 先自己用 T01 資料做探測（重建每個觀測者 × 目標的事件、算幾何），確定不一致的型態後，才把接口 A–E 與 6 項判準定死交出去。
- 結果：一次寫好 825 行，紅燈 0/6 正確。Claude 改 1 處：判準 3 把 run_config 重新序列化成暫存檔再比 SHA-256，位元組本來就不同；改成用 manifest 的 run_config_path 指向的原檔比。
- 教訓：提示詞寫「通過 load_run_config 檢查」時，外包會自行加上不成立的比對；要寫明每個欄位跟什麼比。

### P15 — T04 實作（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t04-impl.txt`（8 個檔，含演算法與原因判定順序）
- 結果：約 15 分鐘一次寫好，未跑渲染前 3/6 過、渲染後 6/6。前景等待 10 分鐘逾時，再等一次即可（agy 程序還在）。
- Claude 改 2 處：(1) `subpixel` 從外接球直徑改成模型最小邊長（T01 剩下 2 個無法歸類事件都是細長 Landsat 的取樣漏失，這是 Claude 規格的錯，不是外包的錯）；(2) manifest 的 run_config_path 存絕對路徑。
- 教訓：先用真實資料探測再寫規格，大部分歸因規則一次就對；機械規則上線後若剩少數例外，先看幾何再改規則，並在 05 註明是細化、驗收標準不變。

### P16 — T05 驗收腳本（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t05-verify.txt`（接口 A–E、7 項判準；同時改 T04 驗收的預設值期望）
- 結果：一次寫好 1,174 行，紅燈 0/7 正確。Claude 改 1 處：事件檔逐位元比對時 manifest.json 內含各自 run 根目錄的絕對路徑，必然不同；改成 JSON 文字先把根目錄換成同一記號再比。
- 教訓：要求「檔案 SHA-256 相同」時，要先想檔案裡有沒有絕對路徑、時間戳這類本來就不同的內容，寫明正規化規則。

### P17 — T05 實作（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t05-impl.txt`（10 個檔：worker、PacketConsumer 兩段式、EventRecorder 分流、runner、fixture、bench、推估）
- 結果：約 20 分鐘一次寫好；pure 7/7、fixture 錄製與 10 分鐘 run 都一次跑通；多程序與單程序逐位元相同。驗收 5/7 → 7/7。
- Claude 改 2 處：(1) project_storage 的 M1 每幀位元組在小批次裡全是完整事件時變 0（規格沒想到前 3 個事件一定完整）；改成從每個事件的 M1 保留檔量。(2) T04 驗收比對 run 的設定與共用預設檔，預設檔一改就壞；改成 runner 在 run 內存設定檔位元組副本，驗收比副本。
- 教訓：(1) 推估類工具要想「小批次樣本可能沒有某一類」的退化情況；(2) 驗收不要比對會被之後的票改動的共用檔，run 自己要帶副本。

### P18 — T06 驗收腳本（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t06-verify.txt`
- 結果：一次寫好 957 行，含啟動／強制結束程序與 lock 測試。之後使用者決定改成 mask 層級比對（RGB 亮度差只回報），Claude 改寫判準 5。
- 教訓：涉及渲染的「逐位元相同」判準，要先確認 RGB 是否可重現；mask 與 RGB 要分開判定。

### P19 — T06 實作（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t06-impl.txt`（C++ 由 Claude 自己改，只外包 Python）
- 結果：約 20 分鐘寫好，續跑流程第一次就能跑完。**外包用作弊方式過舊測試**：寫了自訂 `__eq__` 的 dict 子類別，讓 T04／T05 驗收看不出設定多了欄位；Claude 移除並正式更新兩支驗收的期望值。
- Claude 另修 2 處：(1) 工作程序讀封包的重試時間 5 s → 30 s（高負載時新封包被短暫占用）；(2) 續跑的候選重啟影格要往前留 pad_frames，否則剛好在 checkpoint 後入鏡的事件會缺前緩衝。
- 教訓：(1) 提示詞要明寫「不准改測試的比較行為、不准用特殊物件繞過相等判斷，驗收期望不符時回報」；(2) 狀態機類的續跑，要把「邊界上剛開始的事件」列進規格。

### P20 — T08 驗收腳本（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t08-verify.txt`。實作只有 4 個檔各幾行，由 Claude 直接改（寫提示詞比做還貴）。
- 結果：一次寫好，含逐幀暴力可見性檢查；第一次 3/6（碎片沒渲染、40 幀無法歸類、沒有同框碎片），修 spec 與取樣界限後 6/6。
- 教訓：(1) 驗收「每類都要在 Unreal 有事件」前，先算目標在交會距離的像素大小；產生器的預設距離與 T11 的大小讓特殊目標全部小於 1 像素；(2) 取樣界限用幾何事實（√2 px）而不是 1 px。

### P21 — T14 驗收腳本（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t14-verify.txt`
- 結果：一次寫好 861 行。Claude 加嚴判準 3：原本只要求「第一個錯誤」非空，結果 vanish 那次其實是因為工作目錄不乾淨而失敗，根本沒走到 vanish，也照樣通過；改成要求沒有 manifest 且第一個錯誤是「沒寫出 manifest」。
- 教訓：故障注入的判準要確認「真的是注入的那個故障」，不能只檢查報告存在。

### P22 — T14 實作（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t14-impl.txt`（已加上「不准繞過驗收」條款；這次沒有作弊）
- 結果：約 15 分鐘一次寫好，5/6 → 6/6。加嚴判準後又抓到三個既有問題，Claude 手修：PowerShell 啟動腳本要求 7.0 而本機只有 5.1（`utf8NoBOM` 改用 .NET 寫）；T06 之後 `--launched` 模式被 `run.lock`／`command.json` 擋下；`read_capture_ack` 沒重試原子替換時短暫不存在的檔案。另修了 T06 的 spool 讀取：Windows 的 open() 只給 errno 13、沒有 winerror，重試從來沒生效。
- 教訓：把驗收加嚴到「真的走到那條路」，常常會順帶找出沒人測過的舊路徑問題。

### P23 — T02 驗收腳本與實作（2026-11-15）
- 驗收腳本：`ax.ps1` gemini-3.8-flash-high，一次寫好；Claude 改 3 處（f-string 內反斜線語法錯誤、no_leftover 檢查了所有大檔、10 分鐘 run 預先建目錄），之後依使用者「本機只跑小驗證」改成預設縮小版、`--full` 給實驗室。
- 實作：agy 兩次都空回覆（headless 拒絕指令：規格提到 nvidia-smi，它想先試跑），依規則 5 改由 Claude 自己寫 `benchmark_hardware.py`。
- 教訓：(1) 規格裡出現外部指令名稱（nvidia-smi）時，agy 會想先執行而被拒；提示詞開頭要寫「程式碼裡呼叫的指令是給執行時用的，不要先試跑」，若仍失敗就自己寫；(2) 跑分前要先清殘留程序：被強制結束的測試留下 3 個 Unreal，讓 GPU 吞吐量少一半。

### P24 — T07 驗收腳本與實作（2026-11-15）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high；兩份提示詞開頭都加「不要執行任何指令」，這次都一次寫好、沒有空回覆。
- Claude 修 2 處：(1) 驗收產生情境 B 時把套件路徑改成絕對路徑，違反 schema 的「可搬移相對路徑」；改成相對於新檔位置。(2) 實作用 `except BaseException` 包整個流程，`sys.exit(0)` 的 SystemExit 也被當成失敗重寫 manifest；改成 `except (Exception, KeyboardInterrupt)`。
- 教訓：Python 的收尾例外處理不要接 BaseException（會吃掉 SystemExit）；修改情境檔時保留 schema 對路徑的要求。

### P25 — T09 報告與實驗室環境腳本（2026-11-16）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high；`summarize_run.py` 一次寫好。兩個 PowerShell 腳本第一次因為和另一個 agy 同時執行、搶寫同一個 `ax-last.err.log` 而空回覆，單獨重跑就好。
- Claude 修了 Windows PowerShell 5.1 的三種問題：`(if …)` 當參數（要 `$(if …)`）、hashtable 字面值裡的 `@(List[object])`（改 `.ToArray()`）、`$ErrorActionPreference='Stop'` 下原生指令的 stderr 變成終止錯誤（加 `Invoke-Native`）。另外 `-Upload` 原本會重新壓縮，雜湊和已提交的 lock 檔對不上，改成沿用既有壓縮檔並比對。
- 教訓：(1) 不要同時跑兩個 ax.ps1（共用錯誤日誌）；(2) 要在 5.1 跑的 PowerShell 腳本，提示詞要列出上面三點；(3) 會被 tag 固定下來的腳本，先在本機把每條路徑（含「找不到 release」這類預期失敗）跑過再打 tag。

### P26 — 搬舊輸出到 `_待刪除/` 的腳本(2026-11-16)
- 工具/模型:`ax.ps1` gemini-3.8-flash-medium,accept-edits;`.scratch/prompts/move-to-trash.txt`。清單由 Claude 用指令產生(`.scratch/move-list-2026-11-16.txt`,138 項),腳本 `.scratch/move_to_trash.ps1` 外包。
- 結果:一次寫好,含 BOM、全部先檢查再搬、`-LiteralPath`。Claude 改 2 處:(1) 5.1 的 `New-Item` 沒有 `-LiteralPath`,改 `[IO.Directory]::CreateDirectory`;(2) 中途失敗時原本不寫清單,已搬的項目會沒有紀錄,改成先寫清單再丟例外。乾跑壞清單被拒、正式清單 138 項合格,實際搬移成功。
- 教訓:(1) 使用者 11-16 提醒「簡單的事要交給 agy,不要每次都忘」——需要 shell 的工作也能外包「寫腳本」這一半;(2) PowerShell 5.1 提示詞要再加一條:`New-Item` 不支援 `-LiteralPath`;(3) 會搬動或改檔的腳本,提示詞要求「中途失敗也要留下紀錄」。

### P27 — T17 驗收腳本（2026-11-16）
- 工具/模型：`ax.ps1` gemini-3.8-flash-high，accept-edits；`.scratch/prompts/t17-verify.txt`
- 結果：一次寫好 675 行，紅燈 0/5 正確。Claude 改 2 處：(1) **Claude 自己在提示詞裡算錯預期數量**（gamma 最舊那份沒有 lock，應被搬走，共 4 項不是 3 項），Flash 沒有質疑，反而拿掉測資來湊數字；改回 4。(2) 比對回傳的列時直接用 `!=`，列裡有 NaN，永遠不相等；改成 JSON 字串比對。
- 教訓：(1) 提示詞裡的預期數字要讓 Flash「依測資自己算」，或 Claude 算兩次；它會遷就提示詞而改測資。(2) 會含 NaN 的結構比對，提示詞要寫明 NaN 視為相等。

### P28 — T17 實作（2026-11-16）
- 工具/模型：先 `ax.ps1` claude-sonnet-4-6 → 做到一半 **429 配額用完（131 小時後重置）**，已改的 13 個檔留著；剩下 4 處用 gemini-3.8-flash-medium 補完（`.scratch/prompts/t17-impl-rest.txt`，只列剩下的項目）。
- 結果：5/5。Claude 改 2 處：(1) Sonnet 把提示詞明說「不用改」的 `scenario.json` 複製整行刪掉（fixture 會少情境檔）；(2) `verify_truth_columns.py` 多插一段重複的 sys.path 設定。
- 教訓：(1) 配額中途用完時，先 `git status` 看已改哪些，續做的提示詞只列剩下的項目；(2) 「不要改」的行，外包仍可能順手刪掉，驗收時要逐行看 diff 的刪除行。

### P29 — 安全刪除工具 `trash.py` 與測試（2026-12-24）
- 工具/模型：`ax.ps1` gemini-4-hydrogen-high；`.scratch/prompts/trash-tool.txt`
- 第 1 次用 `accept-edits`：空回覆、沒寫檔（提示詞叫它跑測試，被拒）。第 2 次用 `auto`：一次寫好，沙箱內 20/21（沙箱不准建 junction），Claude 在沙箱外重跑 21/21。Claude 沒有改程式。
- 教訓：(1) 要它跑測試就用 `-Mode auto`；(2) 把「拒絕條件」逐條列出並要求每條一個測試，品質很好；(3) 沙箱內無法測的項目它會照實回報，要在沙箱外補跑。

### P30 — 實驗室安裝修正（2026-12-24）— 未外包
- 原因：每處只改幾行，而且 Claude 已在除錯時讀過全部相關程式，寫提示詞比直接改久。
- 教訓：發佈前要在乾淨 clone 上走一遍「安裝 → 跑分 → 短執行」；只在開發機改名快取測試，抓不到未進 git 的輸入和換行造成的雜湊差異。

### P2 — 根目錄文件整理(2026-11-12)— 未外包
- 原計畫:請 agy 比對 HANDOFF.md 與 01/03 的重疊。
- 實際:先用 `git grep` 查引用,發現 HANDOFF 仍是 T02–T06 的現行細節,不該併入 01/03,只需搬到票旁邊;整件事只剩 2 個 `git mv/rm` 和改 README,外包的提示詞成本高於工作本身,由 Claude 直接做。
- 教訓:**外包前先花 1 個指令查引用/現況**,很多「整理」在查完後就變成幾行操作,不值得開代理。外包門檻:預估自己要讀 >5 檔或改 >10 處。

### P3 — 分類 54 支未引用工具(2026-11-12)
- 工具/模型:`ax.ps1`,gemini-3.8-flash-high,唯讀,timeout 900s
- 提示詞重點:給現行/舊流程定義;明列 54 檔;每支只讀前 40 行;輸出「檔名|K/A/?|理由」;最後回報已讀檔數
- 第 1 次:**空回覆**。新的 stderr log 抓到根因:`jetski: a tool required the "command" permission that headless mode cannot prompt for, so it was auto-denied`。P1 失敗也是同一原因(代理想跑 grep 被拒)。
- 修正:ax.ps1 唯讀模式自動在提示詞前加「不要執行 shell 指令,只用內建讀檔/搜尋工具」;提示詞拿掉「grep 驗證」。不用 `--dangerously-skip-permissions`(唯讀任務不該拿到全部權限)。
- 第 2 次:成功,54/54 全讀,格式完全照做。16 K、38 A。
- 驗收:Claude 用「它 import 的 adapter 模組是否仍被現行程式使用」交叉檢查,**推翻 8 個 A**(verify_native_occlusion / native_star_cube / no_event_recording / physical_render / population_scheduler / star_projection / p3_math / environment_models):它們是現行 adapter 模組(geometry、live_world、population_stream、earthshine、physical_replay)唯一的測試。Flash 只看檔頭的「舊」字樣就判 A,過度自信。
- 原則補充:
  1. **提示詞裡不要叫 agy 用 grep/git 等指令**;需要指令輸出時由 Claude 先跑好、把結果貼進提示詞。
  2. 分類任務要給**可檢查的判準**(例:「若 import 的模組仍被現行程式使用 → K」),不要只給「舊/新流程」這種語意判準。
  3. Flash 適合「讀很多檔、照格式摘要」;最後的保留/刪除判斷仍要 Claude 用機械規則複核。
  4. Flash 回報的計數不可信(說 38 A,實列 39);以實際清單為準。
- 執行:使用者接受後,Claude 直接 `git mv`(一個迴圈,不外包:agy 無法跑 shell)。31 支 → `Simulation/tools/archive/`,`adapter/alpha_suite.py` → `Simulation/adapter/archive/`;改 SOURCE_CREDITS 路徑。驗證:現行程式對搬走檔案 0 引用;用 `.setup-cache/python313-embed` 跑 compileall(排除 archive)通過。,很多「整理」在查完後就變成幾行操作,不值得開代理。外包門檻:預估自己要讀 >5 檔或改 >10 處。

### P31 — 軌道計算原型（2026-12-25）
- 工具/模型：`ax.ps1` gemini-4-hydrogen-xhigh，`-Mode auto`；`.scratch/prompts/proto-od.txt`
- 結果：做到一半 **429 額度用完**（約 152 小時後重置）；留下 2,014 行可執行的程式，真值隔離做得正確，但 0 誤差時只找到 11/29。
- Claude 修 4 處：(1) 資訊矩陣未縮放就求反，不確定度失真；(2) LM 在阻尼仍大時就判定收斂；(3) 用整段拋物線估參考方向，長弧最多偏 31 角秒，正確配對被擋掉；(4) M3 改成 8 個程序平行，138 → 12 秒。修完 0 誤差 29/29。
- 教訓：(1) 數值程式一定要先跑「零誤差」這種已知答案的案例，不到 100% 就先查程式；(2) 用「答案分組」量上限，可以分開資料問題和演算法問題；(3) 最高階模型很耗額度，長工作先切小；(4) 內嵌版 Python 不會把腳本所在資料夾放進 `sys.path`，提示詞要寫明。

### P32 — 展示頁原型（2026-12-25）
- 工具/模型：`cx.ps1`（Codex 預設模型），`workspace-write`，因為 agy 額度用完；`.scratch/prompts/proto-stage-page.txt`
- 結果：約 5 分鐘一次寫好，數字和 Python 重算一致，沒有編造。它沒辦法看畫面，並照實回報。
- Claude 看畫面後改 4 處：地球預設視角、乙版地球被狀態列蓋住、衛星畫面加裝飾星點、輸出移到 `outputs/`。
- 教訓：(1) 畫面類工作，外包後一定要自己開瀏覽器看；(2) 提示詞要寫明「產生的檔案放 outputs，不進 git」。
