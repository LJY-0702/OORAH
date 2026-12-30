# 給協助教學與審查的 AI

請用繁體中文，先講一顆衛星在第 60 秒的位置是怎麼算出來的，再帶我看從狀態到像素、從像素回推軌道。每一步標出檔案、函式、輸入輸出與單位。請把程式能證明的事、實測結果與推測分開。無法讀取原始碼時直接說明，勿憑檔名推論。

[閱讀起點](../README.md)　[受測版證據](../evidence/v1.json)　[受測版與現行版差異檔](../variants/v1-verified/Simulation/)

| 要檢查的假設 | 從哪裡找反例 |
|---|---|
| 只靠 C++ 二體模型就能代表完整世界嗎？ | [範例](orbit_demo.cpp) 和 [propagate](../Simulation/od/cpp/orbit.cpp) 對照 [GMAT](../Simulation/dynamics/gmat_orbits.py)。核對初始條件、攝動與太陽月球。 |
| 相機看到的是同一時刻、同一位置嗎？ | [Trajectory.at](../Simulation/adapter/trajectory.py) 與 [Sample、Apply、CameraPose](../Simulation/BastionSim/Source/BastionSim/Runtime/AutonomousWorld.cpp)。試 1 秒和 60 秒，檢查時間邊界、Y 反號與公分換算。 |
| 為何雙曲線軌道有 10 件理想事件和 113 件渲染事件？ | [事件切分](../Simulation/replay/event_recorder.py) 和 [比較工具](../Simulation/tools/compare_events.py)。區分一次通過被切成多段、可見門檻不同與真實新增的觀測。缺逐幀資料時列出所需的最小對照。 |
| 拿掉物體 ID 與真值後，演算法能否做出同一判斷？ | 比較 [影像路徑](../Simulation/tools/run_image_chain.py)、[M4](../Simulation/od/m4.py)、[評分](../Simulation/od/scoring.py) 與 [已知答案對照](../Simulation/prototypes/stage-demo/oracle_bound.py)。區分展示、估計和評分。 |

請只列最值得我決定的三個落差，每個附一個最小重現和可推翻判斷的觀察結果。
