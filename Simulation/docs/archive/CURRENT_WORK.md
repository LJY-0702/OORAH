> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# 唯一現行工作清單

更新：2026-10-14。Current module: **Decide**。已完成：本輪50低軌衛星／10独立軌道未知物、50視角監看與事件影片的小範圍實作驗收。缺少：長時間／更廣軌道條件與真正sensor／detector完成線，保留後續迭代。Next action：查看本輪事件影片與[操作／驗收](STARGAZE_EVENTS.md)，先確認這個工作流程再擴大。

## 當前方向

使用者目前優先要Stargaze風格的低軌星座光學監看：衛星按軌道速度運動，未知物各有不同軌道／速度，入鏡才觸發對應衛星存片。現行入口只有`tools/Start-ConstellationEvents.ps1`。這輪採共用真值監看，再用持續Unreal回放事件片段；不宣稱50路GPU即時直播。

| 工作 | 現行狀態 |
|---|---|
| 50衛星／10未知物與入鏡觸發存片 | 本輪bounded驗收完成；50視角、10軌道與速度、非事件不存MP4 |
| 現有Unreal畫面／mask／truth與軌道推進 | 保留，未重做光照；幀時序與同一world snapshot可追溯 |
| 地球反光、城市夜光與可控雲 | 使用者已確認三項需求，明確延期 |
| 實測BRDF／sensor、HDR、training adapter | 診斷工具保留；剩餘完成線延期 |
| 自由視角／鎖定跟隨、小地圖、長時間與發布 | 保留需求，之後迭代 |

## 版本的意思

M01–M28是早期產品里程碑；P1–P5是後來世界架構階段；T1–T5是訓練支線。它們不是三個應同時執行的待辦版本。`p3-earthshine`、`p3-self-shadow`、`p3-linear-hdr`是可重現的build／實驗checkpoint；第三個只增加診斷輸出。歷史記錄用於回退與查失敗，不應每次貼到現行待辦頂端。

## 已確認的地球問題與證據層級

**project-validated：**目前`environment-packages/wgs84-viirs-earth-smooth/LICENSE.txt`與`package.json`記錄來源為2015-10-14 NASA VIIRS含雲mosaic，雲和地表已烘在同一張圖，沒有獨立雲高度或可調覆蓋量。現有實作缺獨立ocean glint／夜側城市燈。調曝光不能補出這些層，也不能單獨減少貼圖內的雲。

**source-supported：**[NASA sunglint](https://science.nasa.gov/earth/earth-observatory/the-science-of-sunglint-84333/)是太陽光經水面鏡面反射進入相機；[NASA Black Marble](https://science.nasa.gov/earth/earth-observatory/earth-at-night/maps/)提供夜間燈光圖。這是兩種不同來源與顯示條件，不能混成隨機亮點。

**使用者已確認：**海面反光與夜側城市燈兩者都要，並與可控雲一起延期。**inference／unknown：**目前画面雲多是固定素材觀感，不代表已量測的真實雲覆蓋率錯誤；未定日期、地區與天氣條件，不冒稱真實當天天氣。
