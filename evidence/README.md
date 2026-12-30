# v1 驗收證據

[v1.json](v1.json) 節錄自原專案 Simulation/docs/validation/v1-acceptance.json，保留原始摘要、事件分組、理想層對照與瓶頸，省略機器路徑、回傳檔清單及其他欄位。summary.commit 是原始受測版本，與這份重新整理的公開 Git 歷史分開。這裡沒有重新執行驗收。

| 項目 | 報告結果 |
|---|---|
| 情境 | 5 位觀測者 × 50 個目標，模擬 10,800 秒 |
| 執行 | completed，實際約 15,116 秒，模擬時間／實際時間約 0.714 |
| 相機 | 567 件中保留 400 件，按相機統計 |
| 事件 | 126 件 context events，按事件統計。不可直接拿 400 與 126 相除當辨識率 |
| 理想層對照 | 可用事件 36 件，渲染層 126 件，其中雙曲線軌道分別為 10 與 113 件。渲染層高橢圓軌道為 0 件 |

影像有像素門檻，理想層不考慮像素大小。差距可能涉及事件切分、閃爍或幾何差異。要判定原因，請用 [compare_events.py](../Simulation/tools/compare_events.py) 對齊同一目標與影格，再檢查連續可見區間。這份摘要不足以證明差異的成因、感測器已校準，或後續定軌精度已達標。

## 資產與邊界

保留 [來源說明](../Simulation/docs/SOURCE_CREDITS.md)、套件內的 LICENSE、provenance、[第三方聲明](../Simulation/dependencies/notices/) 與 glTFRuntime 的授權。Hipparcos 星表衍生內容受 [ESA 非商業條款](../Simulation/environment-packages/hipparcos-starfield/LICENSE.txt) 限制，HYG 與 NASA 等素材各依附帶條款。公開可讀不代表所有內容採用同一授權。原文內有些歷史文件連結指向未收錄的封存資料。

保留模擬原始碼、場景、模型及建置腳本。未附 Unreal Engine、預建執行環境、私有發布檔、逐幀影像、機器設定或原庫的 CI 與帳號工具。舊環境腳本可能引用未附的內部工具或既有資料，閱讀前先檢查先決條件。
