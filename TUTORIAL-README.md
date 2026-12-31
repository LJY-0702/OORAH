# BASTION ｜從圓軌道到相機影像

先用 C++ 算一顆衛星 60 秒後在哪裡，再追到 Unreal 如何把同一時刻的世界變成影像。最後問一個更難的問題，單靠相機觀測，能推回原本的軌道嗎？

**給其他 AI**　請讀 [審查問題與原始碼索引](learn/REVIEW.md)。**看驗收**　請讀 [v1 數據](evidence/README.md)。**先看互動效果**　下載 [衛星互拍](Simulation/prototypes/mutual-sighting/index.html)，用瀏覽器開啟。

## 1　先跑 C++，不需 Unreal

從倉庫根目錄執行。範例直接呼叫 [專案的二體軌道函式](Simulation/od/cpp/orbit.cpp) `bod::propagate`。輸入是地心慣性座標下的三維位置與速度，單位是公尺和秒。選 550 公里圓軌道，初速沿 +Y，大小為 √(μ/r)。[完整範例](learn/orbit_demo.cpp) 用圓周運動解析解交叉檢查五個時間點。

**Windows**　開啟 x64 Native Tools Command Prompt。

```bat
cl /nologo /std:c++17 /utf-8 /EHsc /fp:precise /ISimulation\od\cpp learn\orbit_demo.cpp Simulation\od\cpp\orbit.cpp /Fe:orbit_demo.exe
orbit_demo.exe orbit.bin
```

**Linux 或 macOS**　可用支援 C++17 的編譯器。此處只實測 Windows MSVC。

```sh
c++ -std=c++17 -ffp-contract=off -ISimulation/od/cpp learn/orbit_demo.cpp Simulation/od/cpp/orbit.cpp -o orbit_demo
./orbit_demo orbit.bin
```

| 時間 | X（公尺） | Y（公尺） | 可觀察的現象 |
|---|---:|---:|---|
| 0 秒 | 6,928,137 | 0 | 高度要從地心距離扣掉地球半徑 |
| 60 秒 | 6,913,194.57 | 454,778.08 | Y 增加，X 已開始減少 |
| 約 1,434.75 秒 | 0 | 6,928,137 | 四分之一圈，位置朝 +Y |
| 約 5,738.99 秒 | 6,928,137 | 0 | 回到起點 |

省略檔名只印表格。指定新檔名會另外輸出 0 到 60 秒、每 2 秒一筆的 31 筆狀態。需要重跑時請取新檔名。若有 Python 3.13 與下列套件，可用專案的 [Trajectory.at](Simulation/adapter/trajectory.py) 讀回，抽查取樣點與取樣點之間的位置及速度。

```sh
python -m pip install numpy astropy jplephem fastjsonschema
python -B learn/check_track.py orbit.bin
```

**關鍵區別**　範例重用後來 M3 定軌用的 C++ 函式，速度由圓軌道關係求出。v1 世界軌跡由 GMAT 產生。兩條路在軌跡的資料格式相遇。單顆衛星的教學檔缺少觀測者、目標配置、太陽與月球，不能直接交給 Unreal 啟動整個世界。

## 2　從軌跡接上 Unreal

依序讀 [v1 受測版的差異檔](variants/v1-verified/Simulation/) 或以下現行程式。兩版渲染程式有差異。

1. [場景規格](Simulation/scenarios/specs/v1-acceptance-5x50-3h.json) → [build_scenario.py](Simulation/tools/build_scenario.py) → scenario.json。核對目標、觀測者、視角與時間。
2. [run_autonomous_world.py](Simulation/tools/run_autonomous_world.py) 串起 [prepare](Simulation/adapter/autonomous_world.py) 與 [trajectory.build](Simulation/adapter/trajectory.py)。軌跡檔頭 40 bytes，小端序 `<8sIIQdd`，依序為 BSTTRJ02、版本 2、實體數、取樣數、步長、時長。之後按時間、實體排列，每筆 6 個 double，依序 x、y、z、vx、vy、vz，各筆 48 bytes。
3. [AutonomousWorld.cpp](Simulation/BastionSim/Source/BastionSim/Runtime/AutonomousWorld.cpp) 的 Tick 呼叫 Sample，以相鄰位置和速度做三次 Hermite 插值。Apply 把世界座標映到 UE，Y 軸反向，位置從公尺換成公分。沿 CameraPose 和 Possible 看相機朝向與候選篩選。
4. [RenderAdapter.cpp](Simulation/BastionSim/Source/BastionSim/Runtime/RenderAdapter.cpp) 的 CapturePersistent 與 PollAsync 負責擷取及非同步讀回。追到 [.pkt 封包](Simulation/adapter/spool.py)、[PacketConsumer](Simulation/adapter/autonomous_world.py)、[事件](Simulation/replay/event_recorder.py) 與 [量測](Simulation/adapter/measurements.py)。
5. 用 [理想觀測](Simulation/tools/run_ideal_measurements.py) 對照 [渲染事件](Simulation/tools/compare_events.py)。[v1 報告](evidence/v1.json) 中兩者可用事件各 36、126 件。先檢查分段與門檻，不能從件數直接推論準確率。

**完整環境**　請看 [UE 專案](Simulation/BastionSim/BastionSim.uproject)、[建置](Simulation/tools/Build-UnrealEditor.ps1)、[封裝](Simulation/tools/Package-UnrealRuntime.ps1)、[GMAT](Simulation/tools/Setup-Gmat.ps1) 和 [相依版本](Simulation/dependencies/)。完整路徑需要自備相符的 Unreal 5.8、GMAT、Python 依賴、FFmpeg 與可執行 runtime。以下只示範備妥環境後的 60 秒短跑參數，輸出目錄需是新的。未在公開副本重跑這段。

```sh
python -B Simulation/tools/build_scenario.py --spec Simulation/scenarios/specs/v1-acceptance-5x50-3h.json --output Simulation/outputs/lesson-scene
python -B Simulation/tools/run_autonomous_world.py --scenario Simulation/outputs/lesson-scene/scenario.json --output Simulation/outputs/lesson-run --duration 60
```

## 3　從影像反推軌道

[合成感測器](Simulation/adapter/sensor_scene.py) 可走另一條不經 Unreal 的路徑。[影像流程](Simulation/tools/run_image_chain.py) 與 [小型流程](Simulation/tools/run_small_chain.py) 是入口。對照 [原生介面](Simulation/od/native.py) 與 [C++](Simulation/od/cpp/) 看 M1–M3 如何從影像、角度與短弧建立軌道候選，再看 [M4](Simulation/od/m4.py) 怎麼判斷短弧是否屬同一物體、[M5](Simulation/od/m5.py) 怎麼用整組觀測重新擬合。請分清提供給估計器的觀測資料、已知身分的對照實驗，以及僅供評分的真值。

## 4　HTML 在哪裡

| 原始檔 | 用法 |
|---|---|
| [衛星互拍](Simulation/prototypes/mutual-sighting/index.html) | 存成 HTML 後直接開啟，改變光行時與時間標記，看幾何配對怎麼變 |
| [投影原型](Simulation/prototypes/stage-demo/page_template.html) | [build_page.py](Simulation/prototypes/stage-demo/build_page.py) 將既有定軌結果嵌入模板，產生 stage-demo.html |
| [即時展示](Simulation/stage/page.html) | 需 [run_stage.py](Simulation/tools/run_stage.py) 與已準備的世界資料 |
| [世界地圖](Simulation/viewer/index.html) 和 [進度](Simulation/viewer/progress.html) | [serve_world_map.py](Simulation/tools/serve_world_map.py) 搭配 --run 或 --worldstate |
| [多星即時頁](Simulation/prototypes/live-two-satellites/page.html) 和 [滾動星表](Simulation/prototypes/rolling-catalogue/page_template.html) | 實驗分支。前者配合 server.py 或錄製回放，後者由 build_page.py 嵌入資料 |

## 版本與使用範圍

[v1 受測版的差異檔](variants/v1-verified/Simulation/) 對應原始版本 5082fe4。[驗收摘要](evidence/v1.json) 與本教學僅收錄在 tutorial 分支。main 收錄原主線 bc78424 的模擬程式、其他原型與不同版本的差異檔。原有私人絕對路徑與部分私庫連結已移除。公開版保留模型、星表、場景、測試、必要工具和相關研究，未附原庫歷史、內部調度、正式驗收環境與原始輸出。部分腳本需要外部資料或內部放行紀錄。請遵守[資產條款與證據限制](evidence/README.md)。
