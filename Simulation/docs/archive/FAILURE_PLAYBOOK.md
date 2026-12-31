> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# 失敗紀錄與再次遇到時的處理方式

## F12：把入鏡測試誤當星座軌道場景／背景數量上限（2026-10-14）

使用者要Starlink-like低軌星座＋10獨立軌道，不是把近距物體按camera offsets安排在畫面裡。最初close fly-by／close observer pair雖用RK4推進，仍不符合場景目的；撤下作為現行入口，診斷產物不算接受成果。修正：由5×10軌道配置、10組獨立a/e/plane/phase產生r/v，速度由Kepler狀態決定，不由pixel placement設定；[軌道與事件驗收](STARGAZE_EVENTS.md)。

**project-validated：**第一次50-body native跑法以`invalid_scenario #/backgrounds`失敗，原限制僅4背景；49其他衛星＋Earth/Moon/stars/Sun需要53個。修正為最多64opaque background/fleet packages，native仍保留package/pose驗證。50個observer contract舊上限3亦擴至50。無事件視角不建立encoder，已用實際native camera控制確認0 MP4，不能只把幾何candidate当「已看到」。

時間陷阱：shared world幀17可能對应clip幀0；native舊mailbox要求local index／time連續，不能直接塞global17作第一幀。明示world↔clip對照，星曆／相機／物體仍取同一global snapshot；不為每個camera重算另一個物理世界。此輪先batch監看／replay，不冒稱50路realtime GPU影像檢測。

## F11：用PNG碼值判斷光度／Unreal會自動轉型JSON布林（2026-10-14）

**project-validated：**同一平面Sun5→10時，PNG平均219.62→237.33，並非2倍；EV+4使PNG255但scene值不變。修正：optional SceneColor HDR／PFM輸出，2倍光強、cos60°、曝光獨立、暗場與高亮>1的relative response已通過。[數值、來源與限制](P3_LINEAR_HDR_RESULTS.md)。不要反推PNG gamma就冒称radiometric calibration，因為tone mapping／clipping／dither仍在。

**project-validated：**native rejection首試`diagnostic_linear_hdr="true"`被UE `TryGetBoolField`自動接受，實際生成兩幀而非報錯。原因在native parser的型別轉換，修正為先檢查`HasTypedField<EJson::Boolean>`再取值，字串與數字都不接受。session內改HDR flag須新建capture topology，不能靜默忽略；拒絕測試見linear-results。PFM是relative engine values、不是新真值；實際材質／sensor校準仍未完成。

## F10：有RTX設定卻沒有target投射陰影（2026-10-14）

**project-validated：**原persistent renderer的Sun `CastShadows=false`，RGB SceneCapture未要求ray tracing，已知blocker的預測陰影ROI比值1.015（陰影區與亮區一樣亮）。不是模型所有背面都應該有直射光。**source-supported：**UE capability／capture／light／mesh caster gates見[installed-code evidence](research-p3-self-shadow.md)。修正：explicit target-only Sun shadows、RGB ray request、背景與labels排除、記錄RHI；保持GI None，RTX測試停用CSM/VSM/contact影響。結果：ROI0.000456，blocker移開後1.00042，mask未變；CSM control亦通過。[結果與重現](P3_SELF_SHADOW_RESULTS.md)。Earthshine／Moon遮擋仍未做，不能稱完整光照校準。

**診斷陷阱：**移動blocker時也會移動其相機投影，原clear ROI可被擋住；先驗ID再選不被擋的reference，不能把ID2當receiver ID1。Native capability記錄只有初始化首幀，回歸工具應讀首幀並驗後續queue mode固定。低exposure金屬roughness1落入LDR底；兩case用相同宣告display exposure再比較反射寬度，不能把碼值當linear radiance。詳見material reference的clipping限制。

更新：2026-10-14（Asia/Taipei）。這份文件集中保存已知故障、失敗嘗試與必要拒絕測試；不是全部歷史日誌的逐字副本。關鍵結果已摘錄在此，刪除「待刪除」不會刪掉本文或 `docs/validation` 中的報告。

目前模組：**Challenge**。已完成：P1 星曆接口與 bounded P2 持續世界的驗證。缺少：P3 模型正背面、物理光照與材質驗收。推薦下一步：固定相機、姿態與光向，先做已知法線平面的判別實驗。

證據標籤：**source-supported** 指可定位的程式或文件行為；**project-validated** 指本機實跑結果；**inference** 指尚未被實驗證明的原因或推論。`passed: true` 必須連同 scope 閱讀，不能自動解讀成畫質或物理正確。

## 先依症狀找案例

| 症狀或錯誤 | 查哪一節 | 狀態 |
| --- | --- | --- |
| 第 30 幀停住；queue JSON 的 `file_unreadable` | F01 | 暫時讀取鎖已修正 |
| 首幀全黑、面逐漸出現、mask 全黑 | F02 | P2 首幀與分離擷取已驗證；舊 S 根因未完全定位 |
| 太陽能板背面黑；開 Lumen 後整顆黑 | F03 | 尚未解決，P3 待驗收 |
| DLL load failed、程式啟動被擋 | F04 | 歷史政策阻擋已定位；換機仍需檢查 |
| 編碼器不見、影片無效、影格缺少、時刻錯誤 | F05–F08 | 拒絕行為已驗證；先修輸入與依賴 |

## F01：持續世界中途讀不到下一幀 JSON

**位置／症狀：**第一次 300 幀 P2 在完成 30 幀後失敗，`queue/000030.json` 報 `file_unreadable: Cannot read JSON file`。檔案之後可讀，不能僅憑錯誤碼判成檔案不存在。

**project-validated：**可控的 Windows sharing lock 鎖住下一個 mailbox 檔案 0.3 秒。修正前：只完成 1／2 幀，exit 2；修正後：完成 2／2 幀，exit 0。正式重跑完成 300／300 幀。

**inference：**原第 30 幀事件符合暫時讀取競態；受控鎖測試證明同類故障與修正有效，但不證明原事件是哪個程序持鎖。

**處理：**先核對錯誤 location。目前 `RunCoordinator.cpp` 僅對「正在等的 mailbox input」之暫時 `file_unreadable` 重試，最多 5 秒；同一幀完成 ACK 才能繼續。缺 required package 或壞 JSON 不套此重試。禁止跳幀、補前一幀或直接標成 completed。

**再次驗證：**用 `tools/verify_live_file_lock.py` 重跑受控鎖回歸，再用正式 300 幀輸出確認數量與 ID 同步。先讀工具參數，不把舊輸出覆寫成新成功結果。

**證據：**[鎖修正前後結果](../validation/persistent-mailbox-lock.json)、[300 幀驗收](../validation/persistent-world.json)。原失敗日誌已移到根目錄「待刪除」下的 `Simulation/outputs/p2-persistent-m2x-300/rendered/observer-1/native-session.json`；關鍵錯誤與 completed_frames=30 已摘錄於本節。

## F02：首幀全黑、物體逐面出现或遮罩全黑

**症狀：**使用者提供的 S 影片首幀全黑，之後方塊的面逐步出现，背景也不符合原 M2X。另有早期 frozen replay 同一引擎影格替換材質後 mask 全黑的紀錄。兩件事不可直接歸成同一原因。

**project-validated：**早期遮罩擷取在跨引擎影格後可正常讀回；見 [里程碑紀錄](NEXT_MILESTONES.md) 的「目前結束的 Checkpoint A」。P2 改成持續 Actor、獨立 RGB／mask capture 與 label mesh，不替換 RGB 的 PBR 材質。300 幀驗收中首幀目標 7168 pixels、非黑背景 364041 pixels，實際檢視首／中／尾幀保留 Earth 與 Landsat。

**source-supported：**目前 `RenderAdapter.cpp` 在變換／擷取之間等待引擎 tick，第一幀有可見亮目標 gate；`RunCoordinator.cpp` 首次 warmup 2 秒。這些是目前防護，不能反推舊 S 的唯一根因。

**處理：**先把 camera／pose／光向固定，對照 RGB 與 mask：mask 有物體而 RGB 黑，轉查 F03；mask 也沒有，查相機、模型載入、幾何、culling 与擷取時序。首幀與後續幀分開檢視，不能刪掉第一幀來冒充修正。

**限制：**`--allow-empty-start` 只供本來就該空白或暗的物理場景。不能用它掩蓋日照 demo 初始化故障。舊 S「逐面出现」的根因仍未被独立證明；不把該版本當作完成品質。

**證據：**[P2 300 幀驗收](../validation/persistent-world.json)、[persistent renderer](../../BastionSim/Source/BastionSim/Runtime/RenderAdapter.cpp)。舊 S 輸出已移到「待刪除」；需要查看時依搬移清單定位。

## F03：太陽能板背面黑、Lumen 預覽整顆目標黑

**位置／症狀：**Landsat 轉到某些姿態時背面看不到；舊光照預覽反而令整顆目標全黑。2026-10-14已完成下述bounded修正；完整物理光照／BRDF仍未驗收，舊Lumen預覽仍失敗。

**2026-10-14 project-validated更新：**[P3本輪對照與處理](P3_APPEARANCE_RESULTS.md)、[300幀證據](../validation/p3-render.json)。source NORMAL／core PBR恢復且geometry max delta=0；同第100幀nearblack由39.22%→normal-only30.95%→source-PBR22.16%→加入finite-disk grey Lambert Earthshine0%。300幀max nearblack=0、300 masks与原P2逐像素相同。已知法線平面front亮/back暗成立。這不是「所有黑面都該亮」，也不是實測BRDF；新入口`Start-QualityPreview.ps1`，不可套用舊Lumenflag。

**海面／星空處理更新：**只關大氣未解海面暗部，改明示display tone toe0／EV2.5後指定blue patches達34/37而clouds不clipped。星點用正確Hipparcos方向，solar-relative曝光可看不到星；另一gain20顯示模式明示非training，isolated-star centroid在首／中／尾均<1px。不能以拉亮星空來宣稱sensor校準。當前NASA source沒有texture images，原「textures omitted」通用notice不能作丟失texture的證據。

**project-validated：**Shipping frozen M2X 同一幀，baseline mask 有 7168 target pixels，其中 405 pixels 的 RGB 黑；Lumen preview 的 mask 完全相同，但 7168 target pixels 全黑。397819 RGB pixels 發生變化。[報告](../validation/rgb-lighting-preview.json) 的 `passed: true` 只表示幾何／labels／RGB 變化檢查通過，**不表示外觀接受或光度正確**。

**inference：**該對照中的黑目標有幾何覆蓋，不能說成整個物體沒載入；但不能據此排除特定薄面背面 culling。法線、單面薄板、材質、曝光、直接光、陰影與 GI 都仍需區分；「用了 Unreal／RTX 所以自然正確」不是驗收證據。

**處理與預期結果：**

1. 用已知法線平面與固定光向測正反面，先判定幾何是否存在；mask 缺面才優先查 winding、normal、背面 culling。
2. 同姿態使用診斷材質對照原材質；診斷面可見而原面黑，縮小到材質／光照問題。診斷結果不得充當最後寫實畫面。
3. 回到 M2X baseline，每次只改直接光、陰影、GI 或曝光其中一項；RGB 改善必須配合同步 mask 與同姿態前後圖。
4. 驗證自遮擋、正背面和 Earth eclipse，才把設定納入預設；同一假設三次修正失敗就停止重試，改做能區分原因的實驗。

**目前保留：**P2 沿用 M2X 直接光，RGB 加 FXAA，mask 不做 AA；GI／反射未啟用。這不等同物理校準或寫實材質已完成。光照預覽僅供診斷，不合併為接受的預設。

**證據：**[光照對照報告](../validation/rgb-lighting-preview.json)、[P3 驗收規畫](CONSTELLATION_DESIGN.md)。保留的診斷輸出為 `Simulation/outputs/rgb-lighting-comparison`、`rgb-lighting-shipping-v2`；診斷 runtime 為 `Simulation/dist/runtime-lighting-preview`。

## F04：Basilisk／FFmpeg DLL 被 Windows 政策阻擋

**症狀：**Basilisk `ImportError: DLL load failed`；早期 shared FFmpeg 的 `avutil-61.dll` 或編碼工具也曾被擋。Python 主程式有有效簽章，不代表動態載入的 `.pyd`／DLL 都能執行。

**project-validated：**Basilisk bsk 2.12.0 的 `_messagingSupport.pyd` 對應 Code Integrity event 3077、policy `VerifiedAndReputableDesktop`，extension `NotSigned`。preflight 對 `_ArrayMotorTorqueMsgPayload.pyd` 也取得對應阻擋。當時採明示的標準函式庫 worker；後續 `windows-after-sac-off.json` 記錄選定 probes 通過，這是另一時點的機器狀態。

**處理：**先跑 `tools/Check-WindowsRuntime.ps1`，對照同時間、同檔案的 Code Integrity 3077／3089。確認政策阻擋後，不反覆重裝 wheel 或編譯，也不自動變更安全設定。當前 worker 的 backend 必須依實際輸出標示，不能把替代實作寫成 Basilisk 已整合。

**限制：**歷史 probe 成功不保證换機或之後每個 DLL 成功。此文件不要求關閉 SAC，也未新增任何政策變更。

**證據：**[原 Basilisk 阻擋](../validation/basilisk-deployment-block.json)、[preflight 與事件](../validation/windows-runtime-preflight.json)、[後續 probes](../validation/windows-after-sac-off.json)、[worker 部署驗收](../validation/physical-worker-deployment.json)。

## F05：編碼器不存在、編碼後影片不是有效 H.264

**project-validated：**M20 刻意缺 encoder 時結果 failed；注入錯誤編碼時報 `invalid_encoded_video`，cause 為 `Encoded input is not identified as H.264`，不產生假 completed。這是錯誤注入測試，不是目前正式影片失敗。

**處理：**缺工具先查 `dependencies/ffmpeg.lock.json` 與實際 ffmpeg 路徑，必要時執行 `tools/Setup-VideoEncoder.ps1`。目前使用 `h264_mf`、`-hw_encoding 0`；先查實際 encoder 支援，不假設下載包包含 libx264。編碼程序 exit 0 仍須解碼檢查 codec、尺寸、幀數、timestamp 與 duration；寫完檔案不等於成功。

**source-supported：**`replay/live_video.py` 對 finalization 設 120 秒上限，驗證解碼結果後才回傳成功。超時先檢查程序 stderr／輸入是否完整，不任意加長到無限等待。

**證據：**[編碼／缺幀錯誤測試](../validation/alpha-failures.json)、[既有 MP4 驗收](../validation/mp4-export.json)、[目前編碼實作](../../replay/live_video.py)。歷史錯誤訊息中的通用 fix 不一定對應實際 cause；缺 encoder 應修工具路徑，不是改座標系。

## F06：required model 或 required frame 缺少

**project-validated：**live 缺 required model 回報 `file_unreadable`，location 是 `missing-package.json`，exit 2、0 completed frames、failed。M20 missing-frame 注入測試因 frame manifest 不存在而 failed。Frozen replay 也將缺必要模型回報 sequence_failed。

**處理：**依 error location 確認 package JSON、引用 GLB／貼圖和影格 manifest 是否存在且可讀。這與 F01 的 queue 暫時锁不同：不等待不存在的 required model、不跳過物體、不用其他幀補洞。修正後建立新輸出，再驗證完整數量。不同批次可繼續，但含失敗的 suite 仍需標 failed。

**證據：**[live 缺模型測試](../validation/persistent-world-failures.json)、[M20 failure contract](../validation/alpha-failures.json)、[frozen replay 缺模型](../validation/sequence-replay.json)。

## F07：frame index／snapshot ID／timestamp 對不上

**project-validated：**wrong timestamp 與 wrong snapshot 兩個 live 注入案例，均 `live_time_mismatch`、exit 2、0 completed frames、0 scene initializations。拒絕是正確行為，不應「修」成接受錯誤時間。

**處理：**共用 session clock；`elapsed_s = frame_index / fps`，snapshot ID 為 `frame-%06d`。同一 snapshot 導出 worldstate、celestial、RGB、mask 與 annotation；不要各自重新讀 wall clock。核對 frame record、session fps 和相關 JSONL，修資料生產端後重跑。

**證據：**[live 時間錯誤測試](../validation/persistent-world-failures.json)、[300 幀同步驗收](../validation/persistent-world.json)。驗證工具：`tools/verify_live_failures.py`、`tools/verify_persistent_world.py`。

## F08：星曆越界、把系統質心當行星中心或虛構朝向

**project-validated：**P1 拒絕 coverage 外 epoch、不可得的精確中心、重複 body、非有限值、錯誤 elapsed／TDB 和虛構 orientation。測試記錄在 [solar-system.json](../validation/solar-system.json)。

**處理：**先核對 pinned DE440s 的 SHA256、coverage 與 SPK segment。Mars–Neptune 目前明示 `system_barycenter_proxy`；需要精確 planet center 時必須補相容資料並驗證，不改標籤來冒充中心。缺 orientation 就保持 unavailable，不能從位置直接捏造物理朝向。

**限制：**與 Astropy 同 kernel 的 30 組比較，是轉換、時間與中心接口檢查，不是獨立星曆絕對精度證明。未來 epoch 的 ERFA dubious-year 警告須連同 leap-second 假設解讀，不直接當作導入失敗或消音後當作精確。

**再次驗證：**`Simulation/.setup-cache/python313-embed/python.exe Simulation/tools/verify_solar_system.py`。位置差約 `3.052e-5 m`、速度差約 `5.145e-12 m/s` 是本次比較结果，不是通用物理誤差保證。

## F09：輸出已存在、搬移後舊路徑找不到或清理後不能編譯

**project-validated：**既有輸出被拒絕覆寫；M20 output 是既有 file 時報 WinError 183，原檔未變更。2026-10-14 清理移動 67 項、12,795,405,240 bytes，逐項確認搬移後大小相同。

**處理：**使用新的 output 目錄，保留失敗 manifest。歷史 outputs／dist 已按原相對路徑放進根目錄「待刪除」；先查該資料夾的 `搬移清單.csv`，不要把清理造成的舊路徑不存在誤認成模型故障。刪除前若需歷史原始檔，按清單還原。

**編譯限制：**UE `Intermediate` 已移走，可以重建，第一次編譯會較慢；`Saved/Cooked` 保留。`-SkipCook` 只適合目前有相容 Cook 資料的開發環境，乾淨環境需正常 Cook。不能把歷史 runtime 隨便換給 live protocol。

**目前必要檔：**P2 launcher 使用 `dist/runtime-persistent-solar-v3`、`.setup-cache/python313-embed` 與 lock 指定的 FFmpeg；M2X 仍用 `dist/runtime-proof`。缺目前 runtime 時按 [架構文件](CONSTELLATION_DESIGN.md) 的操作入口重新打包。已驗證影片保留於 `outputs/p2-persistent-m2x-300-v3/rendered/observer-1/preview.mp4`。

## 新故障追加格式與停止條件

後續直接在本檔追加 F10、F11；保留失敗原因與已否定假設，不只記最後成功。

| 欄位 | 必須記錄 |
| --- | --- |
| 現象與位置 | 日期、branch／commit、runtime hash、scenario、frame、error code／location |
| 證據與假設 | 最小日誌摘錄；分別標 source-supported、project-validated、inference |
| 判別與修正 | 預期看到什麼、實際看到什麼；一次改哪個變數 |
| 結果與限制 | 修正前後、復現／驗證工具、仍未解決什麼、資料是否已搬移 |
| 下一步 | 一個可執行動作；同一假設三次失敗就指出疑點並換判別實驗 |

開始長跑前先讀相應案例並做小樣本；只有新增變更、失敗或未解疑點時才擴大重跑。當前優先下一步仍為 **F03 的已知法線／已知光向實驗**，不把更多編碼或 mask 測試當成光照改善。
