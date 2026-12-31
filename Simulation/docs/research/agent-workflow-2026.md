# 多 agent 工作流選型（2026-12-24）

本檔保留選型與試點的歷史證據；下文的角色對應、agy 使用與配額備援建議不是現行指令。現行派工以 [06 第 4 節](../../../06_工作流.md) 與[供應商名冊](../../../.agents/providers.md)為準。

**要決定的事**：用什麼流程，讓大目標訂好後能在背景自動做完，而且 AI 訂閱從三家變一家時不用重建。

標記：**source-supported**＝官方文件或原始碼有寫；**inference**＝推論；**project-validated**＝在本專案實測。安裝與實測結果見最後一節。

## 決定

採用後先試點（adapt-and-test）：**GitHub Issues 當唯一待辦來源＋Orchestrator.inc（下稱 AO）當本機調度器＋CI 當關卡**。Claude Code、Codex、agy 都只是可替換的工人。備案是 Orca。

## 現有流程的問題

| 問題 | 依據 |
|---|---|
| 所有工作都要經過 Claude：它規劃、寫提示詞、跑測試、驗收、合併。Claude 額度用完就全停 | project-validated：AGENTS.md、`~/.claude/CLAUDE.md` 的委派規則 |
| 待辦寫在 01 的表格，GitHub Issues 是 0 筆，其他 agent 無法自動領取，也看不出誰在做 | project-validated |
| agy 一直被當成不能跑測試。實測 1.5.31：`accept-edits` 模式會拒絕指令，`auto` 模式會在沙箱內執行，不必另開權限 | project-validated；[permissions](https://antigravity.google/docs/permissions/?tab=cli) |
| GitHub 預設分支是 `codex/phase-1-foundation`，不是 `main`，自動化工具可能從舊分支開工 | 設定值 project-validated；影響為 inference |
| `main` 只有本機 hook 保護。私有 repo 要升級 GitHub Pro 才能用伺服器端 ruleset | project-validated：API 回 403 並這樣說明 |

## 方案比較

| 方案 | 換 AI 訂閱 | 自動領 issue | Windows | 判斷 |
|---|---|---|---|---|
| **AO** | Claude Code、Codex、agy 等 45 種；可把進行中的工作整批換到另一家 | 有，依 assignee 加 label | 原生 | **採用試點** |
| Orca | 同樣支援三家，任何 CLI 都能跑 | 沒查到自動領取；有排程與相依圖，但編排標為實驗性 | 有 | 備案 |
| GitHub Copilot 的 Claude／Codex agent | 走 Copilot 額度，不用你現有的訂閱；第三方 agent 沒列 Gemini | 指派 issue 即可 | 雲端 | 不採用：多付一份錢 |
| Claude 雲端排程任務 | 只有 Claude | 支援 issue 事件 | 雲端 | 不當主幹：綁單一廠商 |
| Codex 排程任務 | 只有 Codex | GitHub 事件限網頁與手機版 | 有 | 同上 |
| OpenAI Symphony | 規格開放，參考實作以 Codex 為主 | 示範用 Linear | 未查 | 不採用：官方標為工程預覽 |
| Vibe Kanban | 多家 | 未查 | 未查 | 排除：README 宣布即將終止 |
| 自己寫調度器 | 可以 | 可以 | 可以 | 不採用：現成工具已涵蓋 |

來源：[AO README](https://github.com/OrchestratorInc/agent-orchestrator)、[AO 支援表](https://docs.orchestrator.inc/plugins/agents)、[AO FAQ](https://docs.orchestrator.inc/faq/)、[Orca 編排](https://orca.dev/docs/cli/orchestration)、[Orca 排程](https://orca.dev/docs/cli/automations)、[Copilot 第三方 agent](https://docs.github.com/en/copilot/concepts/agents/about-third-party-agents)、[Claude 排程任務](https://code.claude.com/docs/en/routines)、[Codex 排程任務](https://learn.chatgpt.com/docs/automations?surface=app)、[Symphony](https://github.com/openai/symphony)、[Vibe Kanban](https://github.com/BloopAI/vibe-kanban)。

**選 AO 而不是 Orca 的理由**：
1. AO 會每分鐘檢查 GitHub issue 並自動開工（`trackerintake/observer.go`）；Orca 要自己用排程拼。
2. AO 會把 CI 失敗、審查意見、合併衝突送回負責該分支的 agent。
3. AO 能一行切換廠商，官方範例：`ao session switch --from claude codex --force -m "Claude is down. Take over."`。

## 目標流程

```text
你訂大目標
  → 規劃 agent 拆成 issue（目標、範圍、驗收指令、被誰擋住）
  → 擋住它的票都完成後，才貼 agent-ready
  → AO 開 worktree 並派工人 → 工人實作、跑驗證、開 PR
  → CI ＋ 另一個 agent 審查；失敗就退回原工人
  → 通過後合併 → 規劃 agent 開放下一批票
需要你的只有：目標、判準變更、實驗室長跑、刪檔
```

**可攜的關鍵是把知識留在 repo，不留在任何一家的設定裡**：
- 規則只放 `AGENTS.md`；共用技能放 `.agents/skills/`。agy 會讀這兩處（[rules](https://antigravity.google/docs/rules/)、[skills](https://antigravity.google/docs/skills/)）。
- 流程文件寫角色，不寫廠商名稱；角色對應表只有一份：

| 角色 | 三家都有 | 只剩一家 |
|---|---|---|
| 規劃與拆票 | Claude | 該家最高階模型 |
| 實作 | agy 為主，難的給 Codex | 該家中階模型 |
| 審查 | 與實作者不同家 | 同一家，但用全新 session |
| 最終關卡 | CI 與驗證腳本 | 相同 |

只剩一家時會失去跨廠商審查，同時能跑的數量也會變少（inference）。

## 限制與風險

- **自動領票沒看到併發上限，也不看相依關係**（讀 `observer.go`）。所以用 `agent-ready` 控制：同時最多 3 張，相依的不貼。
- **BASTION 目前不適合大型 swarm**（inference）：剩下的票多半有先後（T18→T24／T15、T21→T22），T09 要等實驗室。本機 31 GB 記憶體，Unreal 驗證一次只跑一個。現在開 2–3 個工人就夠。
- **刪檔規則**：改為「救得回來才可以刪」（06 第 5 節）。實測 `ao session kill` 會立刻移除沒有未提交修改的 worktree，連被 git 忽略的檔案一起，分支會保留；結束前要先檢查。
- **電腦要開著**（inference）：本機模式靠桌面程式的 daemon。關機也要跑，就得用付費的 AO Cloud 或自己的 Linux VM（官方標為實驗性）。
- **訂閱條款**：
  - Claude：`claude -p` 目前仍扣訂閱額度，原訂的分開計費已暫停（[說明](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan)），之後可能再變。
  - Google：禁止第三方軟體直接使用 OAuth 憑證，允許 CLI headless（[條款](https://antigravity.google/terms/)）。AO 是啟動官方 `agy`，應屬允許（inference）。
  - OpenAI：自動化建議用 API key；用 ChatGPT 登入屬於進階做法，限可信任的私人環境（[說明](https://learn.chatgpt.com/docs/auth/ci-cd-auth)）。
- **遙測**：AO 預設會送出安裝 ID 與 GitHub 帳號名稱，安裝後先關掉（Settings → General → Privacy）。
- **權限**：不使用 `--dangerously-skip-permissions` 或 `bypass-permissions`，改用允許清單。

## 試點

**準備**：
1. GitHub 預設分支改成 `main`（需要 repo 擁有者 LJY-0702）。
2. 先補完 [前期缺口](front-end-gap-2026.md) 並通過步驟 06，再把確定要做的票搬成 GitHub issue；01 只留連結，避免兩份清單。
3. agy 用 `auto` 模式，不另外放寬權限。
4. 安裝 AO、關遙測；規則寫進 AGENTS.md，精簡委派規則。

**測試**：挑 2 張小而獨立的票，先不開自動合併。

| 判準 | 通過 |
|---|---|
| 貼 `agent-ready` 後自動開工，做到 PR 出現 | 2 張都不需要人推進 |
| 故意弄壞 CI | 原工人自動修好 |
| 做到一半切換廠商 | 接手者在同一分支完成 |
| 只啟用一家 | 仍能走完一張票 |
| 規則 | 沒有直接動 `main`，沒有刪檔 |

**改變決定的條件**：agy 在 AO 裡不能穩定跑完，或自動領票在 Windows 上失效 → 換 Orca，用排程加 `gh issue list` 領票。AO 還在 0.x 版、更新很快，所以 issue、AGENTS.md、CI 都不可以依賴 AO 專屬格式。

## 安裝與實測（project-validated，2026-12-24）

| 項目 | 結果 |
|---|---|
| 安裝 | AO 0.16.2（winget）、Claude Code CLI 2.1.356（winget）、Codex CLI 0.180.0（npm；winget 版在本機建不出 `codex` 指令） |
| 兩個 agent 同時工作 | agy 與 Codex 各自在獨立 worktree 建檔、跑測試、提交 |
| 中途換廠商 | 同一個 session 從 agy 換到 Codex 再換回來；Codex 在同一分支接手，並正確說出前一個 agent 做了什麼 |
| 沙箱內跑純 Python 驗證 | 原本 agy 6/7、Codex 3/7（worktree 缺套件、套件檔案權限讀不到）；改用 `Setup-AgentPython.ps1` 建的環境後兩家都 7/7 |
| 設定 | 遙測關閉；權限 `auto`；工人 agy、規劃與審查暫用 Codex；只領有 `agent-ready` 標籤且有指派的 issue |

**還沒測**：從 issue 自動領票、CI 失敗自動退回、Claude Code 當工人（CLI 尚未登入）、只留一家時走完一張票。
