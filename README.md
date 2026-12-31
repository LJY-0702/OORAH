# BASTION

Board-level Autonomous Space-object Tracking and Identification for Onboard Navigation

用觀測衛星上的相機持續拍攝，在星上偵測未知的太空物體並算出候選軌道，再由中央電腦合併所有衛星的結果，產生太空物體目錄。模擬（v1）已完成；現在做 v2：把整個流程跑通，並在專題發表會現場展示。09／10 是另列的 v3 規劃草稿，不改變 v2 現行範圍，也不代表已批准正式開發。

## 手冊

| 文件 | 內容 |
|---|---|
| [01 目標與要求](01_目標與要求.md) | 目標、工作規則、版本路線、現行要求、**進度（已做／待做／待決）** |
| [02 架構與資料規格](02_架構與資料規格.md) | 模組、接口、座標、檔案格式、誤差接口 |
| [03 操作與除錯](03_操作與除錯.md) | 本機小批次、打包到實驗室、`BUG.md` 格式、常見故障 |
| [CONTEXT](CONTEXT.md) | 術語表 |
| [04 未來展望](04_未來展望.md) | 目前不做的想法 |
| [05 v1 後續修正](05_v1執行計畫.md) | v1 完成後還沒做的 T25–T29 |
| [06 工作流](06_工作流.md) | 從想法到發布的步驟、使用者關卡、自動派工、刪檔規則 |
| [07 v2 規格](07_v2規格.md) | 發表會現場展示的範圍、驗收標準、最危險的假設 |
| [08 v2 執行計畫](08_v2執行計畫.md) | **現在在做的**：走到哪一步、架構、票與順序、代理怎麼接手 |
| [09 下一版規格草稿](09_下一版規格草稿.md) | v3 規格草稿：已決方向與待確認的驗收提案分開；不是 v2 規格 |
| [10 v3 執行計畫](10_v3執行計畫.md) | v3 計畫草稿：票序、關卡與接手提案；正式程式仍須通過 06 人類關卡 |

v3 研究入口：[研究與決策索引](Simulation/docs/research/decision-index-v3.md)。日常交接按 [06 §3](06_工作流.md) 核對 AO、Git 和 GitHub。[#169](https://github.com/LJY-0702/BASTION/pull/169) 已停止開發，[原設計](Simulation/docs/research/repo-status-readonly-design.md) 留作歷史紀錄。

外包紀錄：[delegation-prompts](.scratch/delegation-prompts.md)。歷史研究與舊報告在 `Simulation/docs/archive/`，只在追溯時查閱。`_待刪除/` 是可還原的暫存區，用 `trash.py` 管理。

相關名稱：BIFROST（A Lightweight Onboard Open-World Space Object Detection and Tracking Framework for Space Situational Awareness）、HEIMDALL（High-efficiency Embedded Intelligence for Moving-object Detection, Association, Localization and Learning）。
