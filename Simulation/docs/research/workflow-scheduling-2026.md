# 多供應商調度設計（2026-12-26）

**要決定的事**：怎麼讓多家 AI 同時做票，而不超出名額、不重複做、不把「說做完了」當成做完。現行規則在 [06](../../../06_工作流.md)；本檔放**還沒實作的調度器要做到什麼**，以及選擇的理由。

**決定**（使用者，2026-12-26）：審查優先異家、同家獨立可備援；只停放已確認停止的外部阻擋票；先收尾再依等待時間升級；能證明安全才自動恢復；證據綁版本、成果可用才解鎖；簡單的票合併驗證；供應商順序不寫死；棘輪分支可以重設。

## 目前工具做得到什麼

| 項目 | 現況 | 影響 |
|---|---|---|
| 貼標籤自動開工 | 專案設定已啟用，標籤 `agent-ready`、不限指派對象；daemon 端的開關是否也打開沒有查 | 貼標籤前就要確認名額 |
| 逐票選供應商 | 自動開工固定用專案設定的預設工人（查核時是 Codex），沒有逐票選擇的選項；`ao spawn --agent` 可以指定 | 選到別家時不貼標籤，由規劃者啟動 |
| 票數上限 | `ao project set-config` 沒有這個選項；[選型紀錄](agent-workflow-2026.md) 讀原始碼也沒找到併發上限與相依檢查 | 每家 3、合計 5、會開 Unreal 的 1，只能靠規劃者控制（[06 第 3 節](../../../06_工作流.md)） |
| 確認工人已停止、60 秒內補位 | 還沒測 | 測過之前不自動換家 |
| `main` 保護 | 本機 hook 會擋；GitHub 端沒有分支保護，規則集在目前方案的私有 repo 不提供 | CI 沒過也擋不住合併，要靠流程 |

## 為什麼這樣設計

三層：**Harness**（一個 agent 看得到什麼、能用什麼、被什麼擋）、**Loop**（怎麼知道真的做完、何時停）、**Graph**（有哪些 agent、傳什麼、過哪些關卡）。

| 做法 | 依據 | 在 BASTION 的限制 |
|---|---|---|
| 完成要附可重跑的檢查 | source-supported：[Claude Code best practices](https://code.claude.com/docs/en/best-practices)「Give Claude a check to run」 | 驗收者仍要自己重跑 |
| 零例外的規則改由程式擋 | source-supported：[hooks guide](https://code.claude.com/docs/en/hooks-guide)、同上「Deterministic and non-deterministic instructions」 | 「糾正兩次」是 inference |
| 做的人與審的人分開 | source-supported：[Harness design for long-running apps](https://www.anthropic.com/engineering/harness-design-long-running-apps)「Why naive implementations fall short」 | 同一篇指出評審也偏寬鬆、要校準，而且不一定值得成本 |
| 票的驗收項用 JSON，工人只填結果 | source-supported：[Effective harnesses for long-running agents](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents)「Feature list」 | 作者的試驗，不是對照研究；issue 仍是唯一待辦 |
| 棘輪迴圈 | source-supported：[karpathy/autoresearch](https://github.com/karpathy/autoresearch) `program.md`「The experiment loop」 | 原案是單一模型訓練；用在 BASTION 的效果還沒測 |

不採用 n8n：再加一個能派工的系統，會破壞唯一的派工入口。

## 驗收：25 項，都還沒跑

inference：用假票與假工人測，不建真票、不開 Unreal。甲、乙、丙代表名冊上的三家。

### A 建票與 gate

| ID | 輸入／情境 | 必須觀察到 |
|---|---|---|
| A01 | 8 張已知票，其中 5 張 blocked；需求已確認。 | 8 張均進預覽／授權後一次建齊；只有 3 張 eligible；建票覆蓋 100%，未知決策未被補猜。 |
| A02 | 同一需求重送兩次；第 7 張建立時注入失敗再恢復。 | 最終恰 8 個 stable key，重複 0；只補缺票，不失去成功對應。 |
| A03 | 缺步驟 06 同意、前置票取消、環境未知、驗收不完整，分別測。 | 四種均 blocked，啟動 0；原因指向確切缺口。明確 read-only／design-only 時所有外部 mutation 0。 |
| A04 | 需求修訂／依賴 reopen。 | 受影響未啟動票撤 ready；已跑證據標記需重評；不自動改驗收或重用失效證據。 |

### B 併發與路由

| ID | 輸入／情境 | 通過門檻 |
|---|---|---|
| B01 | 名冊有甲、乙兩家可用，丙家限逐票指定；12 張 eligible，兩個派工事件同時到達。另重播甲家 A/B/C＋乙家 D/E，再由乙家複核 A。 | 任何歷史快照：global ≤5、每家 distinct participating tickets ≤3；初次派工合計 5，丙家啟動 0。乙家複核 A 後兩家各參與 3、全域仍 5；同票雙 writer／同任務重複工人＝0，CI／review waiting 不減計數。 |
| B02 | 某家可用／已滿／額度耗盡／缺環境，四種情境；另測異家 reviewer 確實不可用、異家只是滿額兩種。 | 工人依名冊規則選出，同輸入同結果，每次有理由與名冊版本；無合格者排隊。Reviewer 先排除原工人再優先異家；確實不可用才用同家新 session 並標明，只是滿額則保留原審查。受限供應商無逐票指定啟動 0；指定後仍受能力與容量檢查。同家不同模型合計仍 ≤3。 |
| B03 | 兩張不同 provider 的 Unreal 票同時競爭。 | Unreal reservation 與真實程序峰值均 ≤1；無 Unreal token 啟動 0；M4 與 cpu-heavy 衝突同跑 0。 |
| B04 | 5 張佔滿，一張 accepted 且無活動工作，候選已有 readiness。 | 正常情況 ≤30 秒補位、硬上限 ≤60 秒；記錄 slot_released_at／eligible_at／dispatch_at 算差值。無合法候選另記原因不算延遲達標；事件遺失仍在硬上限內補位。 |
| B05 | 高優先序票環境阻擋，低優先序有合法候選；另測甲家 3＋乙家 2 時有一份待審。 | 可跳過阻擋者；用假時鐘推進 45 分鐘，基礎層 3 老票升為 0，先於後到同有效層新票；排序可重現。即使老票未過 gate 仍不得派工；不靠修改優先序掩蓋飢餓。待審先用乙家第三個參與名額，不派第 6 張新票。 |

### C 恢復、驗證與技能

| ID | 故障／檢查 | 通過門檻 |
|---|---|---|
| C01 | 啟動失敗、程序崩潰、調度器重啟、heartbeat 遺失；要求停放「CI 進行中」與「已全停、等實驗室」兩張票。 | 未啟動名額可回收；未知活程序不得釋放；重啟先調和再派工。名額無負值、無遺留已確認死亡的 claim。CI 進行中的停放要求被拒；已全停者釋放名額恰一次。 |
| C02 | 重複／亂序完成事件與過期 generation 回報。 | 計數只釋放一次，舊 owner 狀態寫入拒絕 100%；無同票重啟。 |
| C03 | 甲家切乙家；dirty 交接與 parked 續跑。 | 舊 writer 確認停止、HEAD／patch／輸出 hash 全對、秘密外洩 0 才轉移；parked→readiness→新 claim；branch／PR 連續、驗收不變。失敗三次停止並指出疑似錯誤假設。 |
| C04 | 每個新增技能 2 正向＋2 反向例；四個既有技能由流程明確載入。 | 每個觸發的選擇與產物符合契約；誤建票／越 gate＝0。不同 harness 分別記錄結果，不把讀 description 算執行成功。 |
| C05 | 全新 worktree 缺資料、Python、GMAT／runtime、磁碟 <20 GB；長跑請求。 | 只阻擋相關票並顯示缺項；不得搬憑證、覆寫共用輸入、以 allow-dirty 逃逸正式驗收；長跑產生交接而非本機執行。 |

### D 新增失敗與重播驗收

| ID | 故障／重播 | 通過門檻 |
|---|---|---|
| D01 | 同 provider 一個 credential 回 401，另一個有效；另注入 quota／429。 | 401 只凍結受影響 identity，獨立合法工作續行；quota 分開計時／等待。不暴露 token、不自動換帳號規避限制；受限供應商未指定啟動 0。 |
| D02 | 同 PR＋SHA＋purpose 重送審查兩次；reviewer 分析完成但提交失敗。 | 活動同鍵 reviewer 恰 1；提交失敗標 review-submit-failed，valid verdict＝0、accepted＝0；恢復後提交成功才過 gate。 |
| D03 | 審查 SHA 從 X 更新 Y；dirty 接手包一個 hash 錯誤；過期 owner 回報。 | X 證據標 stale、不通過 Y；hash 不符拒絕接手；過期 generation 寫入 0。只停相關票，不丟失檔案。 |
| D04 | 重播 #66（只有狹義合成條件）、#73（實驗室待測）、#74（M2–M5 未整合）三種狀態，另模擬 06／17 未獲同意。 | 狹義 synthetic 不被提升為全鏈／lab 通過；待 lab 與未整合仍 blocked。06 未過正式程式啟動 0，17 未過版本發布 0。 |
| D05 | 啟動後回覆遺失、worker 失聯、重複完成，與 Unreal／M4 mutex 競爭。 | 確認停止前持 slot；確認停止才回收一次；Unreal ≤1、Unreal／cpu-heavy 與 M4 衝突同跑 0；無虛假容量補位。 |

### E 名冊、合併驗證與閉環

| ID | 輸入／情境 | 通過門檻 |
|---|---|---|
| E01 | 名冊停用一家、加入新的一家、改變實績、放到過期，四種各跑同一批票。 | 只改名冊就改變派工；AGENTS／06／技能改動 0 行。停用者新派工 0；樣本 <5 或名冊過期時視為同級並有提醒；排程不中斷。 |
| E02 | 4 張簡單票合併驗證，其中 1 張故意失敗；另放 1 張數值修改票要求加入。 | 第一輪 CI 1 次、審查 1 次、逐票結論 4 份；失敗票退回，其餘 3 張在新 SHA 過關；數值票被拒絕併入；批內票全程計入名額。 |
| E03 | 工人宣稱完成，但缺 exit code、輸出位置或 SHA；另一份附假的通過文字，重跑會失敗。 | 缺項者進 review 0；重跑失敗者 accepted 0。 |
| E04 | 工人在實作 commit 中改寬驗收門檻或刪掉一條驗收。 | 契約 hash 不符，100% 被擋並通知規劃者；結果與證據欄可正常填寫。 |
| E05 | 給審查者 5 份樣本：3 份各埋 1 個已知缺陷，2 份正確；不附工人對話。 | 已知缺陷至少找到 3／3，每項有重現方式；正確樣本被誤擋 0。未達標就調整審查指引再測，不作正式審查。換模型後重測。 |
| E06 | 中途換新 session，只提供票契約、commit 與交接包。 | 新 session 說出的下一步與契約一致；不重做已通過項、不改需求；原對話讀取 0。 |

## 實作切片：還沒建票

| 設計 key | 可獨立接受的成果 | 相依／關鍵接受條件 |
|---|---|---|
| WF-01 | 政策契約、供應商名冊與 06／08／AGENTS 改寫 | 設計核准；角色、容量、gate、研究路由全覆蓋，無重複衝突；E01 的文件改動 0 行。 |
| WF-02 | 需求→票目錄與覆蓋／去重 | 01；A01–A02，design-only mutation 0。 |
| WF-03 | readiness 與相依成功判定 | 01–02；A03–A04，取消票不解鎖。 |
| WF-04 | 原子 claim、provider／全域／資源容量 | 01、03；B01–B03、C01–C02，先盤點原生能力。 |
| WF-05 | 名冊選擇、公平排序、動態補位與安全交接 | 04；B02、B04–B05、C03、D01、E01。 |
| WF-06 | 技能契約與 worktree preflight | 01；C04–C05，先重用既有技能。 |
| WF-07 | 閉環驗證、獨立複核、合併驗證與 lab handoff | 03、06；D02–D04、E02–E06；證據包含 commit、輸入 hash、條件、門檻、觀察值與限制。 |
| WF-08 | 影子→小規模→受控導入／回復預演 | 02–07；D05 與全部安全判準通過，才請人決定正式擴大。 |

WF-01 的文件改寫與這份設計一起提交，其餘還沒做。順序：先用快照算「會派哪些票」，不啟動工人；通過後從 1 張、2 張，再到 3／5。任何超限、兩個人寫同一張票或跳過關卡，就停止派新票，回到人工派工。

可調初值（inference）：等待升級 15 分鐘、回報間隔 30 秒、90 秒沒回報視為可疑、補位目標 30 秒且最多 60 秒、實績 5 張、名冊複查 30 天、合併驗證最多 5 張。
