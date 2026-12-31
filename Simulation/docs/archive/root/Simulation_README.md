> 歷史入口快照：現行工作前依根目錄 01／02／03。

# BASTION Simulation

BASTION Simulation will generate time-ordered satellite-observation videos together with per-frame ground truth. The first release targets unknown-object tracking experiments: moving and rotating objects, similar objects crossing, occlusion, and reacquisition.

## Current milestone

**Current priority/entry:** `./Simulation/tools/Start-ConstellationEvents.ps1` runs [50 LEO satellites + ten independent unknown-object orbits with entry-triggered videos](../STARGAZE_EVENTS.md). All50 camera geometries share one orbital truth sequence; only optically confirmed event views save MP4. The validated10-second example detects all10 targets and stores one256-frame event clip, with49 inactive views storing none. This is a batch synthetic event workflow; Earth glint/nightlights/cloud changes and other iterations are deferred.

Optional engineering diagnostic: [linear HDR response](../P3_LINEAR_HDR_RESULTS.md) now provides untonemapped PFM for small native reference scenes. Relative light scaling/incidence/exposure checks pass; ordinary preview/training outputs do not add these large files. Real spacecraft BRDF and camera radiometry remain open.

Latest follow-up: [direct Sun self-shadow](../P3_SELF_SHADOW_RESULTS.md) now passes geometric occluder on/off/moved tests, active D3D12 ray-tracing checks and two full 300-frame regressions. `Start-QualityPreview.ps1` uses this validated runtime. Measured BRDF, Earthshine/Moon shadows and sensor calibration remain pending; prior no-shadow notes below are historical.

Latest appearance result (2026-10-14): [bounded P3 corrections](../P3_APPEARANCE_RESULTS.md) restore source normals/core PBR, add grey finite-disk Earthshine and a declared display response. Two 300-frame 1024²/30 FPS videos passed synchronized truth and unchanged-mask checks; isolated bright star positions in the catalogue display passed one-pixel checks. Run `./Simulation/tools/Start-QualityPreview.ps1`; add `-CatalogueDisplay` to view boosted true-position stars (not training imagery). Full self-shadow/BRDF/sensor calibration remains pending; older P1/P2 entries below are preserved.

Before repeating a failed run, read [失敗紀錄與處理方式](../FAILURE_PLAYBOOK.md): known symptoms, evidence, fixes, unresolved lighting issues and paths relocated during cleanup.

For model training, read [訓練資料規格](../TRAINING_DATA_SPEC.md): allowed inputs versus supervision, mask/identity mappings, export formats, dataset splits and missing synthesis coverage. Dataset adapters and training remain to be implemented.

The [four-dataset methods review](../DATASET_METHODS_REVIEW.md) compares SWiM (NASA.pdf), SPEED+, SPEED-UE-Cube and SwissCube, with source-located evidence and adoption decisions. It updates P3 material/lighting/camera work and T1–T5 training integration; these additions are planned rather than completed renderer/exporter features.

Latest result (2026-10-13): P1 Solar System snapshots and the bounded P2 persistent M2X world passed. Run `./Simulation/tools/Start-PersistentWorld.ps1` from the repository root. One body-fixed observer records 300 synchronized RGB/mask/truth frames at 1024² and 30 FPS, while the existing Earth, Moon, catalogue and added Sun representation remain loaded. The producer advances incrementally and encodes video during rendering. See [results, setup and limits](../CONSTELLATION_DESIGN.md#p1p2-實作結果與操作入口) and [validation](../../validation/persistent-world.json). Planetary body orientation, complete eight-planet imagery, calibrated lighting, GUI and 50 observers remain later stages. The following paragraph is an older checkpoint; [NEXT_MILESTONES.md](../NEXT_MILESTONES.md) gives current progress.

M01–M17: the Windows Shipping renderer generates 300-frame, 30 FPS physical videos for 1–3 selected observers from one shared WorldState. Three synchronized rotation views and one similar-object crossing view passed acceptance at 512×512, with WGS84 Earth, HYG stars and traceable NASA/Kenney target packages. Target/environment packages, scene configuration and core coordination remain separate. Remaining disappearance cases, five-case 1024² scale and portable release are pending. See [synchronized observers/scenarios](../SYNCHRONIZED_OBSERVERS.md), [source credits](../../SOURCE_CREDITS.md), and [current progress](../NEXT_MILESTONES.md).

## Planned command line

Current synchronized observation cases (all declared observers by default):

```powershell
.\Simulation\tools\Generate-PhysicalSequence.ps1 -Scenario .\Simulation\scenarios\rotation-three-observers.json
.\Simulation\tools\Generate-PhysicalSequence.ps1 -Scenario .\Simulation\scenarios\similar-objects-crossing.json
```

Use `-Observer observer-1,observer-3` to select two of the declared views. Each run has one shared `worldstate.jsonl`, per-view videos/observations and `synchronization.json`; the combined annotations are ordered by frame index then observer ID. See [operation and evidence](../SYNCHRONIZED_OBSERVERS.md).

The shorter environment/model demonstration remains available:

```powershell
.\Simulation\tools\Generate-PhysicalSequence.ps1 -Scenario .\Simulation\scenarios\earth-model-demo.json
```

The bounded demo is 2 s/30 FPS and exports GCRF truth and physical observation labels. Source packages are already included; rebuilding from upstream originals uses `Setup-EnvironmentAssets.ps1`, not ordinary dataset generation. Earth appearance, stellar brightness and target physical parameters include explicit approximations. See [environment/models](../ENVIRONMENT_MODELS.md).

Full physical exchange contracts and legacy migration rules are defined in [DATA_CONTRACTS.md](../DATA_CONTRACTS.md). They specify distance/relative-velocity/orbit state labels and hidden-target truth, now emitted by the physical rendering adapter.

The isolated [dynamics worker bundle](../DYNAMICS_WORKER.md) generates validated two-body/torque-free [physical truth](../PHYSICAL_TRUTH.md): 300 samples at 30 FPS, three observers and relocation/repeatability acceptance. [ADR-0002](../ADR-0002-dynamics-worker.md) records the explicit standard-library choice after the Basilisk import block. Physics-to-Unreal integration now supports synchronized selected-observer videos. Authors, exact upstream references and asset provenance are recorded in [source credits](../../SOURCE_CREDITS.md).

The development sampled-replay front end is available now:

```powershell
.\Simulation\tools\Replay-Sequence.ps1
```

It consumes separate JSONL truth samples and writes ordered frozen frames, truth, visible boxes/camera/object matrices, H.264 preview and a sequence manifest. First run `Setup-VideoEncoder.ps1`; `-FramesOnly` omits MP4. See [sampled replay](../SEQUENCE_REPLAY.md), [video export](../VIDEO_EXPORT.md) and [labelled development sample](../FRAME_ANNOTATIONS.md). It requires the local Python runtime and Shipping package; use the physical command above for dynamics-driven scenarios. The portable launcher remains pending.

From an unpacked Windows release directory:

```powershell
.\BastionSim.exe --scenario .\scenarios\demo.json --output .\outputs
```

The release is intended to run without Unreal Editor, Docker, or a system Python installation. It will carry its required runtime dependencies and write a new run directory instead of overwriting existing data.

## First-release boundaries

- Each batch supports one to three observers. Each observer receives a separate video, with synchronized timestamps and shared world-coordinate truth.
- The generator records stable instance IDs across observers and occlusion. It does not implement cross-observer association or a tracking model.
- Each run will contain lossless RGB frames, instance masks, JSONL annotations, an MP4 preview, and a manifest with versions, seeds, asset hashes, and validation results.
- Earth-scale truth remains in meters. Rendering uses a local origin around each observer and converts units only at the Unreal adapter boundary.
- The initial dynamics model is two-body gravity plus torque-free rigid-body rotation. It is not a high-fidelity Earth-orientation or sensor-noise model.

## Module boundaries

| Module | Responsibility |
|---|---|
| RunCoordinator / PackageLoader | Parse CLI and scenario, validate packages, coordinate a run |
| DynamicsWorker | Produce sampled world truth independently of Unreal |
| UnrealRenderAdapter | Replay truth, load external GLB packages, render RGB and masks |
| DatasetExporter / Validator | Write frames, annotations, video, manifest, and consistency checks |
| EditorAutomation | Development-only editor setup and checks; never required by a release run |

The executable contracts, coordinate conventions, and platform decision are recorded in `docs/ADR-0001-platform-and-runtime.md`. Current phase and blockers are in `docs/IMPLEMENTATION_STATUS.md`.
