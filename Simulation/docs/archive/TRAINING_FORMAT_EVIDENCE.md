> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# 訓練資料格式：官方來源證據

查證日期：2026-10-14。Current module: Evidence。範圍只包含 TorchVision instance segmentation、COCO RLE、tracking identity/MOT；不代表已選模型或已建好訓練管線。

完成標準：核心格式有第一手來源，推論與本專案驗證分開。Next action：把目前 RGB／instance／JSONL 映射成一個可讀取的 training sample，再做往返一致性檢查。

## 2026-10-14：四篇dataset的實際格式補充

以下屬 **source-supported**；精確PDF／官方loader定位在各來源筆記，匯出轉換未作project validation。

| 來源 | 原始／發布格式的已知部分 | 不能混用的語義 |
| --- | --- | --- |
| [SWiM](research-nasa-dataset.md) | binary spacecraft mask→YOLO contour；發布card PNG＋TXT | SAM2 pseudo-label和renderer GT不同；polygon轉換不保證孔洞／零件無損 |
| [SPEED+](research-speedplus-dataset.md) | 8-bit monochrome JPEG＋camera.json／pose JSON，scalar-first q与camera-frame meter t；另有後續binary mask包 | 後續包domain/編碼/來源需實查；單物體binary≠BASTION多instance label；官方projection旋轉方向必驗 |
| [SPEED-UE-Cube](research-speed-ue-cube-dataset.md) | PNG＋camera.json／train/validation/test JSON；作者preprocess以STL投影推bbox／11keypoints | projected box≠visible box；論文mask/depth是future，不能虛構已發布；body/model原點需對齊 |
| [SwissCube](research-swisscube-dataset.md) | RGB＋BOP scene_camera／scene_gt／scene_gt_info、每物體0/255 mask_visib、split TXT | BOP model→CV camera R、mm t；obj_id是model identity，非global track ID；沒有證據sample含depth/amodal/FPS |

**Inference／決策：**canonical PNG/JSONL保留，versioned adapter各自處理units、pose direction/origin、mask/class/track IDs與FOV定義。[TRAINING_DATA_SPEC.md](TRAINING_DATA_SPEC.md)是任務與輸出規格；[DATA_CONTRACTS.md](DATA_CONTRACTS.md)把新增欄位明示為planned，既有v1 schema不自動接收。

## E1：模型讀的是 image 和 target，不是把 mask 當普通 RGB 輸入

**source-supported**：TorchVision Dataset 的 `__getitem__` 回傳 `(image, target)`。image 是 `[3,H,W]`；target 含 `boxes:[N,4]` 的 XYXY、`labels:[N]`（0 是背景）、唯一 `image_id`，評估另用 `area`、`iscrowd`；instance segmentation 使用 `masks:[N,H,W]`。範例把 instance label 圖逐一比較 ID，轉成 uint8 的每物體二值 mask，並一起變換 image/boxes/masks。

來源：[TorchVision 官方教學，Defining the Dataset / Writing a custom dataset](https://docs.pytorch.org/tutorials/intermediate/torchvision_tutorial.html#defining-the-dataset)，頁面 Last Updated 2025-09-05，適用 torchvision >=0.16；精確位置為欄位列表及 `PennFudanDataset.__getitem__`。讀取時文件標示 Tutorials 2.14.0+cu130。教學列表寫 iscrowd uint8，但程式使用 int64；應以所選模型和 evaluation adapter 的版本測試為準。

**inference**：BASTION 的 instance ID 不應當 class label；同一類的兩個衛星可有兩個 instance ID，卻同是 class「satellite」。真值是訓練 target，推論時通常只有 RGB（另有任務明確指定的輔助感測器輸入）。

**project-validated**：本筆記未安裝或執行 TorchVision，未驗證 BASTION loader；來源證據不能替代 loader 測試。

## E2：COCO RLE 保存每個二值像素，適合洞與分離零件

**source-supported**：官方 `pycocotools.mask` 提供 encode/decode、area、toBbox；輸入 masks 為 uint8 `[H,W,N]`、column-major（Fortran order）。RLE 是交替 0/1 區段長度的表示；bbox 是零起算 XYWH。

來源：[COCO 官方 mask.py](https://github.com/cocodataset/cocoapi/blob/master/PythonAPI/pycocotools/mask.py#L3-L54)，精確位置：檔首 RLE 說明、In the API the following formats、encode/decode 函數；檔案自述 Toolbox version 2.0（2015），查證的是 master 當日版本，未鎖 commit。

**inference**：由逐像素編碼可推出二值 mask 的內部洞和不連通部分都能保存，不需把一物體拆成多個 instance。把輪廓改成單一外圈 polygon 可能填掉洞；RLE 往返相等應逐像素驗證。不要用肉眼顯示版取代 ID 原檔。

限制：RLE 只保存可見 mask，不能自行恢復被遮住的 amodal 形狀；壓縮大小隨邊界複雜度變化。JSON 的 counts 若由 Python API 回傳 bytes，需明確轉 ASCII 字串再序列化。特定 trainer 是否接受非 crowd RLE，仍須實測；不能由 COCO API 支援推論所有 trainer 支援。

**project-validated**：本筆記未執行 pycocotools 往返測試。

## E3：Tracking 需要跨幀 identity；MOT 與 segmentation 格式不同

**source-supported**：MOTChallenge 作者論文 C.2 區分 frame、identity、bbox、有效旗標、class、visibility。MOT16/17 ground truth 是 9 欄；座標／frame 為 1 起算。TrackEval 官方格式文件的 submission 範例則是 10 欄 `frame,id,left,top,width,height,conf,x,y,z`，2D 不用的 x/y/z 可為 -1。MOTS 格式另有 frame/id/class/height/width/RLE。

來源：[MOTChallenge 作者論文 2010.07548v2，2020-12-08，C.2 Data format](https://arxiv.org/html/2010.07548#A3.SS2)；[TrackEval 官方 MOTChallenge-format.txt](https://github.com/JonathonLuiten/TrackEval/blob/master/docs/MOTChallenge-format.txt#L6-L33)。MOT 官方 instructions 網頁當次讀取失敗，故使用作者論文及官方 evaluation repo，未採用第三方教學。

**inference**：BASTION 應保持 `(sequence_id, observer_id, frame_index, object_id)` 可串接，frame label ID 另存映射。COCO 每幀 annotation id 不能取代跨幀 track id。多觀測者的 global identity 可另外保存，但單相機 MOT adapter 必須定義 sequence 邊界。

限制：MOT 是行人 benchmark 的格式／評估約定，衛星資料只能借用結構，不能冒稱符合其 target class 與 visibility 語意。可見像素數除以 bbox 面積不是遮擋比例；未有完整投影 mask 時應標 unknown。ground truth 和 submission 欄位不同，不能混寫。

**project-validated**：未生成 MOT export，未跑 TrackEval。
