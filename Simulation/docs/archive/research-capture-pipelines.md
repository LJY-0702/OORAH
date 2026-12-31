# 持續模擬與資料擷取：成熟來源證據卡

日期：2026-10-14。模組：Evidence → Decide。範圍：只比較可套用到既有 UE 5.8 的時鐘、GPU readback、背景 I/O、同步身份及平行策略；不是新 roadmap。

決策問題：GMAT 預算軌跡後，UE 自主推進共同世界，如何在不逐幀等待 Python／PNG ack 的條件下保留 RGB、獨立 instance mask 與對應真值？來源能支持架構模式，不能证明本機 50 相機／500 物體、5 日、全流程 >1× 已達成。

## 1. CARLA：自主時鐘與 GPU 延遲

**source-supported：**[CARLA 0.9.15 Synchrony and time-step](https://carla.readthedocs.io/en/0.9.15/adv_synchrony_timestep/)，精確位置：`Fixed time-step`、`Client-server synchrony`、`Using synchronous mode`、`Possible configurations`。伺服器非同步模式不等待 client tick；配合固定模擬步長可以在硬體足夠快時超過即時。GPU camera 資料通常延遲數幀，慢 client 可能遺失或混合資料。

**source-supported：**[CARLA 0.9.15 Sensors reference](https://carla.readthedocs.io/en/0.9.15/ref_sensors/)，精確位置：camera `Basic camera attributes`／`Output attributes`。`sensor_tick` 使用模擬秒；輸出帶測量發生時的 `frame`、`timestamp`、`transform`，不是接收時的世界狀態。

**inference／採用：**軌跡取樣時钟使用固定整數樣本序號；送進 rendering 時立即冻结同序號 truth、observer ID 與相機參數。readback 回傳只能與原 packet 匹配，不能讀「現在」的角色位置。±0.5 秒按模擬時間計算。自主 Tick 與固定取樣可以相容，但有限緩衝及 GPU 工作仍可能需要明示 backpressure；非同步本身不保證 >1×。

**project-validated：**本卡沒有新增 runtime 驗證。CARLA 的碰撞物理決定性要求不能直接外推成 GMAT 軌跡內插精度。

## 2. Replicator：背景 I/O 有界佇列與排空

**source-supported：**[NVIDIA Replicator I/O Optimization Guide](https://docs.omniverse.nvidia.com/extensions/latest/ext_replicator/io_guidelines.html)，精確位置：`Threading`、`Write Threads`、`Queue Size`、`Tests`。BackendDispatch 背景編碼／寫檔，預設四個 writer threads、1000 個 tasks；生產快於寫入時會到達容量並限流。增加容量只延後飽和；範例最終完成包含等待 I/O，不應只算 dispatch 速度。

**source-supported：**[Replicator 1.11.35 Python API](https://docs.omniverse.nvidia.com/kit/docs/omni_replicator/1.11.35/source/extensions/omni.replicator.core/docs/API.html)，精確位置：`BaseBackend.schedule`、`is_done_writing`、`wait_until_done`、`orchestrator.step_async`。背景工作需注意傳入物件 lifetime；完成必須確認 queue fully processed。`step_async` 預設 `pause_timeline=True`，subframes 也暫停模擬；函式名 async 不能當成持續世界證據。

**inference／適配：**UE writer 接收具有所有權的不可變 CPU buffers；不交裸 render-target 指標。監測 packet bytes、排隊時間、峰值 RAM 及失敗；計時直到 encoder、writer、驗證與地圖全部完成。用有界容量及明示限流／失敗，禁止 silently drop。借鑑模式，不把整個 Omniverse runtime 移植到 UE。

**project-validated：**沒有本機 Replicator benchmark；官方測試硬體、解析度與工作量不等於 BASTION。

## 3. 同引擎可直接使用的 readback 機制

**source-supported：**[Epic UE 5.8 FRHIGPUTextureReadback](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/RHI/FRHIGPUTextureReadback)，精確位置：`EnqueueCopy`、`Lock(OutRowPitchInPixels, OutBufferHeight)`、`Unlock`；[FRHIGPUMemoryReadback](https://dev.epicgames.com/documentation/en-us/unreal-engine/API/Runtime/RHI/FRHIGPUMemoryReadback) 的 `IsReady`。這些是目前引擎原生 API。

**source-supported：**[TimmHess UnrealImageCapture](https://github.com/TimmHess/UnrealImageCapture)，README 明示 UE 5.5.4；精確位置：`Organize RenderRequests`、`CaptureNonBlocking`、`Save Image Data to Disk`、`Tick`。以 readback queue 等 readiness，壓縮與保存放背景 task，需確保原緩衝直到工作結束仍有效。這是教學實作，沒有 50 相機、長期 bounded-memory 或事件錄影吞吐保證。branch 是浮動來源，尚未固定 commit。

**inference／適配：**保留我們已有 SceneCapture、目標 ID 材質與 uint16 packing；替換 read-pixels／flush 耦合。按來源 row pitch 逐列複製到自有緊密 buffer，再 unlock／回收 readback slot，讓 worker 使用自有資料。RGB／主 mask／輔助 mask 同 capture packet 輸出，分別 readiness 後才提交完整 packet。不得直接假設 pitch 等於 width 或用共享 target 的當前內容作旧 packet。

若實際複製該教學的 substantial code，需保留 [MIT License 與 Timm Hess copyright](https://raw.githubusercontent.com/TimmHess/UnrealImageCapture/master/LICENSE)。本研究沒有複製其程式碼。

**project-validated：**2026-10-14 原始碼檢視顯示既有 `RenderAdapter.cpp` 的同步分支包含 `FlushRenderingCommands`／`ReadPixels`；主代理同時正在新增 `EnqueueCopy` 分支。檔案有新分支不等於已成功運行。

## 4. AirSim：可參考配對，不能誤稱已非同步

**source-supported：**[Microsoft AirSim RenderRequest.cpp](https://raw.githubusercontent.com/microsoft/AirSim/main/Unreal/Plugins/AirSim/Source/RenderRequest.cpp)，浮動 main，擷取日期如上。精確位置：`getScreenshot` lines 18–116：在 `OnEndDraw` callback 取 camera pose、送 `CaptureSceneDeferred`，但呼叫者仍以 `wait_signal_->waitFor(5)` 等待。`ExecuteTask` lines 127–165 使用 `ReadSurfaceData`／`ReadSurfaceFloatData` 後 signal。safe path 的 `ReadPixels` 註解指出强制 flush。

**inference／決策：**可借鑑 capture-time pose 綁定，不採用它作自主 world＋非同步 GPU ring 的 drop-in 修復。即使 render command 被 enqueue，API caller 等待仍會串行化外部驅動流程。來源也沒有證明其 wall-clock timestamp 能替代我們的 simulation frame ID。

**project-validated：**未執行 AirSim，未複製原始碼；未固定 commit，因此不要宣稱已鎖版本。

## 5. 平行世界／GPU：成熟的是分工，不是免費加速

**source-supported：**[CARLA Multi-GPU](https://carla.readthedocs.io/en/latest/adv_multigpu/)，latest 文件，精確位置：`Primary server`、`Secondary servers`、`Synchronous mode`。primary 執行 physics 並同步 scene；secondary 分擔 sensors rendering，通常各對應專用 GPU。secondary 加入後採同步固定步長。這是同一世界的 sensor 分工，並非多個互不相依世界。

**inference／適配：**GMAT 的獨立世界可以程序平行預算，Unreal 的獨立世界使用隔離程序／輸出／PID／GPU 選擇；同 GPU 多程序仍競爭 VRAM 與吞吐。單世界拆相機到多 GPU 還需要一致轨跡／frame IDs／camera ownership及資料匯合，不是開一個旗標就完成。本轮先保留多世界程序接口，並分別報告 per-world 與總體速度；不得用總量掩蓋單世界未 >1×。

**project-validated：**本卡沒有硬體 GPU inventory 或多世界測試，容量與同時運行數仍未知。

## 有界結論與下一個判別測試

**inference／採用並驗證：**採用原生 readback＋不可變 packet＋有界背景 writer 的既有模式，GMAT 預算與 UE 自主時鐘分離；保留原 RGB/mask/truth，不用更換整套引擎作捷徑。AI 不作錄影開關。

worked example：capture frame 30（t=1.0s）在 CPU Tick 33 才 ready，保存的仍必須是 frame 30 的影像／相機／truth；事件首次入鏡 frame 30 時回收已渲染的 frame 15–29，出鏡後另存15幀。主世界可能已走到33，但不能把33真值寫入30或倒回去重畫。多 readback 與 writer 正在處理不表示資料可以無限积压。

**待 project-validated：**刻意延遲 writer 時 world Tick 仍前進；RGB、兩種 masks、truth 以同序號完全配對；所有 buffers 有界且沒有靜默丟幀。再量測同條件 50／500 真實事件與完整5日，全流程 `simulated_seconds / total_wall_seconds > 1`。若 GPU、encoder 或磁碟飽和，來源結論仍成立，但 >1× 尚未證明；需實測調整排程、分工或硬體，不能省略相機／單像素目標。
