> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# M11–M13: first physical Unreal video

Date: 2026-10-13. Current module: Decide. Completed: physical-state coordinate/camera adapter and first Shipping video. Missing: Earth/star background and realistic model packages (M14–M15). Next action: prepare those assets with explicit provenance. This checkpoint does not claim a complete satellite dataset generator.

## One command

```powershell
.\Simulation\tools\Generate-PhysicalSequence.ps1
```

Requires the already installed pinned Python/schema validator/FFmpeg and current Shipping renderer. No Unreal rebuild, Editor or SAC probe is performed by this command. Parameters: `-Scenario`, `-Observer`, `-Output`, `-TimeoutSeconds`. Choose a new output directory. Current renderer bridge allows 1–120 frames and renders the selected observer; 300 frames and synchronized multiple videos follow the later milestones.

The default original cube fixture is 2 s, 30 FPS, 512×512, 60 frames, with two-body translation and torque-free rotation. Its observer orbits too; camera uses ideal target lock and a nonzero physical mount offset. This cube is a geometric fixture, not a realistic satellite. Earth/sky are absent and light is the existing fixed renderer profile; no calibrated solar radiometry is claimed. Nominal `exposure_ev100=0` is accepted for this fixed profile; other values are rejected rather than ignored.

## Small implementation

`adapter/geometry.py` encapsulates basis, quaternion/matrix/Euler, optical center and pointing conversion. `adapter/physical_replay.py` calls the existing physics worker module, existing replay/encoder and physical-contract validator. Core UE code and Shipping binary are unchanged. Replay received one optional per-frame `camera` field; old sampled local inputs keep their existing behavior. New models require only packages and scene references.

Keep world truth in SI/GCRF double precision. For each sample use the current observer body position as render origin. Define S=diag(1,-1,1); local position is S*(r-origin) in meters. The existing UE scene parser converts it to centimeters exactly once. glTFRuntime mesh loading also scales glTF meters to centimeters exactly once.

The pinned loader already changes mesh axes using G: glTF [x,y,z]→UE [-z,x,y]. Thus an actor's rotation must be S*R_world_body*R_body_asset*Gᵀ, and its position must be S*(r_body-origin+R_world_body*t_body_asset). Using only S*R*S would omit the asset/loader basis. This adapter handles the full declared rigid asset transform without rewriting mesh vertices. Node transforms remain outside the current Shipping loader scope; load rejection remains a failed run.

Camera output uses CV right/down/forward. Mount translation rotates with the current observer body. `inertial_fixed` holds the configured initial world orientation, treating configured mount rotation as the initial ideal gimbal reference. `ideal_target_lock` points the camera's optical center toward the selected target COM using truth; roll follows initial reference up, with a deterministic fallback when parallel. These ideal gimbal modes do not model hardware limits. Nominal body-from-camera rotation is an initial pointing reference; actual world-to-camera matrices are exported every frame.

The UE camera rotation is S*R_world_CV*C, where C maps UE forward/right/up into CV coordinates. Rotation conversion uses matrices followed by the existing UE pitch/yaw/roll convention; 90-degree singular cases are explicitly handled. Ground-truth states and IDs are never replaced by rendering-local values.

## Output and failure boundary

The run contains physical `worldstate.jsonl`, formal `annotations.jsonl`, a versioned run manifest, original input scenario plus package-relative scene copy, source credits/model notices, and selected-observer PNG/masks/H.264 under `rendered/<observer>/`. Local render label 1 maps to global ID 1001 in the fixture; the mapping is recorded in `inputs/id-map.json`.

Observation truth includes GCRF state, observer-COM range, world relative velocity and radial speed, actual camera K/T, visible boxes/counts and stable IDs. Camera optical-center offset is retained in T; it is distinct from observer-COM range. Oracle observer navigation is explicitly labelled `truth`; target labels remain in the truth section, not inference inputs. Zero visible pixels preserve physical existence; visibility reason remains `unknown` until later geometric occlusion/out-of-view classification, avoiding an invented reason.

The run is completed only after worker, actual renderer replay, PNG/mask metadata, observation contracts, required models, artifact hashes/counts and decoded MP4 pass. Failures after output creation retain a failed manifest and renderer evidence. Input failures before output creation return a locatable error. Independent queue orchestration remains the later M20 integration task.

## New seam acceptance only

[physical-render.json](../validation/physical-render.json) records the actual 60-frame video: projection box error 0 px (limit 1 px), camera-coordinate discrepancy 1.48e-9 m, Euler/matrix reconstruction 5.06e-16, preserved global ID 1001→mask 1 and dynamic per-frame camera. Analytic checks cover 90-degree and arbitrary axes, nonidentity body-from-asset pose and fixed inertial pointing under observer rotation. These do not rerun SAC, full orbital acceptance or old static mask regressions.

```powershell
& .\Simulation\.setup-cache\python313-embed\python.exe -B Simulation/tools/verify_physical_render.py --output Simulation/outputs/physical-demo-m13-final --report Simulation/docs/validation/physical-render.json
```

## Credit and evidence labels

**Source-supported:** Roberto De Ioris glTFRuntime commit cef7be26f803b1728508218957ea9d1baf01400d, `Public/glTFRuntimeParser.h` lines 322–328 and `Private/glTFRuntimeParser.cpp` lines 3178–3180/3249 for default basis and position scaling; Epic UE 5.8.3 `Core/Public/Math/Matrix.inl` lines 939–956 for FBasisVectorMatrix, `RotationTranslationMatrix.h` lines 66–90 for Euler, and project ScenarioConfig.cpp `Pose` for centimeter conversion. Original adapter code references these implementations; none are copied into it. Existing MIT/engine notices and [source credits](../SOURCE_CREDITS.md) remain preserved.

**Project-validated:** the linked projection/video report and generated artifacts; unchanged Shipping binary was used. Formal annotations can be reconstructed independently of Unreal-local files.

**Inference:** this seam supports the later Earth/models/multi-video work; it does not establish realism, full 300-frame throughput or second-machine portability.
