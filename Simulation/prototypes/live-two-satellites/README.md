# 多顆觀測衛星即時計算的展示（丟棄式原型，#159）

> **現況（實驗室第一件，2026-12-28 07:16–08:09，49591ed，結束碼 0）**：10 顆、1 小時完整畫面。先有星表：37 條軌道（35 條在 100 m 內）、更新 19 配錯 0、假軌跡 0。空星表：71 次通過、0 條軌道（一小時內沒有物體有 3 次通過）。
> **下一步**：實驗室跑 `powershell -ExecutionPolicy Bypass -File prototypes\live-two-satellites\lab-run.ps1 -Job 3`（4 小時、只從空星表開始、約 73 GB，第一小時沿用第一件的畫面；沒跑過）。

正式程式不可匯入這裡。分支 `orchestrator/bastion-49/live-two-satellites`，底下是 PR #157 的分支。頁面（PR #166、#167 的 03dd391）已併入本分支；手機在 PR #164。

## 定義
世界先**準備好**：一段固定時間、每顆觀測衛星的畫面（`pictures.py` 寫到硬碟）。N 顆衛星同時跑，一直到**準備的畫面結束**；
偶爾看到目標 → 配對 → 算軌道 → 每看到一次更新，維護一份星表。手機跑其中 1～2 顆（`onboard` 同一介面），其餘在電腦。

## 打開（使用者）
- **錄影**：`live-two-satellites-recording.html`（工作階段的附件），不需伺服器。10 顆衛星（10、18、32、27、30、2、5、42、45、17），模擬 02:30 → 03:00。
  `#end`、`#at=N` 可直接開到某一刻。
- **現場**：雙擊 `start-demo.cmd`，瀏覽器開 http://127.0.0.1:8765。第一次要準備約 8 分鐘、1.3 GB（**沒有實際雙擊試過**）。
- 開始時的 18 個物體是事先用**理想量測**（不是影像）算的，頁面有寫明。

## 量到的（筆電，2026-12-28）
- 10 顆的錄影（20 倍速，136 秒跑到畫面結束，2363 張）：看影像的部分 42 次通過，**更新 8 次、配錯 0 次、新物體 9 個**；這 9 個**不是只靠影像找到的**：每個 3 次通過裡，8 個有 2 次、1 個有 1 次
  是事先那一段沒配上的理想量測通過，影像提供的通過把它們湊齊。
  最後 27 條軌道，**26 條（96%）實際誤差在 100 公尺內**。
- 起始星表：159 次通過、18 條軌道，`prepare.py` 116 秒。更新次數在它存檔時歸零，頁面只算看影像之後的。
  （更早的兩顆錄影寫「更新 6 次」，其中 1 次其實是事先那一段的。）
- 畫 2628 張（2 個程序）約 4 分鐘、1.34 GB，分三次跑。
- 跟得上幾顆（`measure.py`：不畫圖、不含星表/M4/頁面；每顆讀同一段每秒 1 張的畫面）：

| 同時幾顆 | 1 | 2 | 4 | 8 | 16 |
|---|---|---|---|---|---|
| 合計張／秒 | 30 | 50 | 98 | 176 | 227 |

  所以 16 顆在每秒 1、2、5、10 張都跟得上（量過）。227 ÷ 頻率 = 227／113／45／22 顆是除法，超過 16 顆**沒有跑過**。
  10 張／秒的長軌跡會讓 M2 變慢，沒有量。
- 畫圖（不在上面）：每張約 100～120 毫秒、0.51 MB。50 顆、長時間的畫面要在實驗室準備。

## 完整畫面的測試（10 顆 × 120 秒，1200 張，不在登記的錄影裡）
- 速度：空星表、不限速，1200 張 6.4 秒 → 約 200 張／秒，10 顆時約**實際時間的 19 倍**（只有 2 分鐘；長時間沒量）。
- 假光點（離任何真物體超過 5 像素的「目標」光點）：454 個光點中 203 個；907 張沒有目標的畫面上有 147 個（每張 0.16 個）。
- 假軌跡（通過對不上任何真物體）：0。這組只有 4 次通過，樣本很小。
- 從事先星表開始：看影像 4 次通過、更新 2、配錯 0、新增 1。

## 「更新」和「配錯」的定義（頁首、結束畫面、事件同一個）
看影像期間，每一次把一次通過併進**已經存在**的軌道（新通過直接併入，或新軌道成立後把先前等著的併入）；用來建立新軌道的 3 次不算。
全部在 `Live.add` 記到 `joins`。06:13 那次用存下的事件重算：更新 8、配錯 0（事先部分 11、0），和原報告一致。
登記的錄影是那一次的資料：沒有目標的衛星那一刻沒有畫面，大格子在通過結束後會是空的；完整畫面的組不會。

## 沒做到、沒顯示
- 手機那一顆不在這個分支（PR #164）；這裡 `runs_on` 全部是電腦。
- 登記的那份錄影和 `--events-only` 的畫面組只有有目標的畫面（用真值決定），那裡的假警報沒有測到。衛星和開始時刻只用觀看幾何挑（用真值算）。
- 4 小時從空星表、24 小時、50 顆：沒跑。事先用理想通過估 02:30–06:30 有 45 個物體有 3 次以上通過（能不能都找到要等第三件）。實驗室的速度不到 20 倍實時（先有星表 7.6 倍、空星表 9.9 倍）。

## 檔案
| 檔案 | 作用 |
|---|---|
| `pictures.py` | 只用觀看幾何挑 N 顆衛星（規則在檔頭），估大小與時間，把完整畫面寫到硬碟（`--events-only` 只寫有目標的） |
| `engine.py` | 讀準備好的畫面，每顆衛星一條執行緒；M4、M5 在另一個程序；畫面跑完就結束並存檔 |
| `onboard.py` | 一顆衛星上要做的事（M1、M2、M3），手機換這個類別 |
| `server.py`、`page.html`、`build_page.py` | 本機網頁與錄影（頁面的版面說明在 `README-page.md`） |
| `run.py` | 不開網頁跑引擎、印數字 |
| `prepare.py` | 事先用理想量測做好畫面開始前的星表 |
| `measure.py` | 量這台電腦跟得上幾顆 |
| `pick_pair.py`、`lookback.py` | 挑兩顆的規則；找新物體（PR 160 的複本） |
| `test_prototype.py` | `python -B test_prototype.py`；設 `LIVE_PICTURES` 才跑「中途停止再接著跑」 |

## 指令（在 `Simulation/`）
```
python -B prototypes/live-two-satellites/pictures.py --out outputs/live/set --satellites 10 --from 2.5 --hours 0.5 --workers 2 [--estimate]
python -B prototypes/live-two-satellites/prepare.py --pictures outputs/live/set --out outputs/live/prepared.pkl
python -B prototypes/live-two-satellites/server.py --pictures outputs/live/set [--state outputs/live/kept.pkl]
```
實驗室兩件工作見最上面；第一件：10 顆、1 小時、完整畫面，從事先星表和空星表各一次（結果與錄影）；第二件：24 小時、只有事件。兩件都會至少留 100 GB。

## 事件格式（頁面靠這個；要改先告訴做頁面的人）
分工：`pictures.py`、`engine.py`、`server.py`、`onboard.py`、`run.py`、`prepare.py`、`measure.py`、`start-demo.cmd`、`lab-run.ps1` 在這裡維護；`page.html`、`build_page.py` 由 bastion-52，手機由 bastion-53。

HTTP：`/` 頁面；`/poll?n=N` → `{n, events, paused, speed}`（n=0 時第一個是 `start`；相鄰的 `tick` 合併）；`/cmd?pause=0|1`、`speed=0|1|5|10|30`、`stop=1`。`--record` 存 `{recorded, events, score}`。
每個事件有 `type` 和 `wall`（伺服器加的 Unix 秒）。時間 `t` 是模擬秒。

| type | 欄位 |
|---|---|
| `start` | `pair`（N 顆衛星在世界裡的編號）、`satellites_n, every, span[t0, t1], size[2], fps, epoch, made_s`（null）`, objects, runs_on[N]`；`prepared`：`{until, passes, orbits}` 或 null（`until` 是理想量測那一段的結束）；`kept`：`{since, live_from, history[[from, to, "ideal"\|"images"]]}` |
| `skip` | `t0, t1, skipped, part, said` |
| `wait` | `t, waited, room, pool`（時鐘在等找新物體） |
| `tick` | `t, wallclock, speed, every, behind, factor, cameras[N], satellites[N][3] km, axis[N][3], places[][3] km（順序同 table.orbits）, table 或 null, times 或 null, searching, said` |
| `catalogue` | `t, table, said` |
| `end` | `t, table, times, seconds, stopped, pictures_ended, said` |

另外：`table` 和 `end` 帶 `live_updates, live_wrong, live_new`（引擎數的，停了接著跑也保留）和 `prepared_passes, prepared_orbits, prepared_updates`；`start` 帶 `devices[N]`、`computed{machine, cores, pictures, phones}`、`prepared.how`；錄影檔帶 `machine`（`--machine`）。這份錄影沒有手機衛星。

- `cameras[k]`：`image`（base64 JPEG；這一刻沒有畫面、或 沒有軌跡且 k ≥ `--show` 時為 null；有軌跡的衛星附 320 寬的小圖）、`spots[[u,v]]`、`stars`、`tracks[{n, seconds, line[[u,v]]}]`、`ms{m1, m2, read, encode}`、可能有 `expected[[id,u,v]]`。u、v 以 `size` 為準。
- `table`：`version, passes, log{updates, ambiguous, dropped, wrong}, acc{t, n, good, r95, error}, waiting[{t, camera, prepared}], orbits[{id, passes, per[N], sure, prepared, born, r95, error, chain[[t, camera, prepared]], history[[t, r95, error, passes]], ring[73][3] km, at[3] km}]`。`error`、`good` 需要真值，只供評分。
- `said[{t, text, kind, step}]`：`kind` 是 `update`、`ambiguous`、`new`、`born`、`info`。`step`：通過結束時 `{result, camera, seconds, waiting}`，`update` 另有 `id, passes, before, after, wrong`（**`wrong` 只供評分**：配到別的物體，頁面要標出來）；新物體時 `{result:"born", id, passes, after, search}`。
- `times{名稱: [中位數, 95 百分位, 次數]}`，毫秒。

## 保存與接著跑
`--state <檔>`：有檔就從那裡接著跑。每 10 秒存一次、停止時再存；停止用網頁 `/cmd?stop=1`、Ctrl+C，或關掉頁面後等 `--idle` 秒。
關視窗或當掉最多少掉 10 秒實際時間的工作。存的狀態是「某一刻以前的畫面全算進去、之後的一張都沒有」；那一刻還沒結束的通過**不在裡面**，
接著跑時從那一段畫面的開頭重讀，所以只算一次（測試：中途停掉再跑，通過和軌道分組與一次跑完相同；這個測試的片段沒有產生軌道）。
先寫到旁邊再換上，前一版留成 `.bak`。換了衛星、畫面頻率的畫面組會拒絕接著跑。重新開始：用 `Simulation/tools/trash.py put` 把檔移走。
