> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Implementation status

現行方向只看 [CURRENT_WORK.md](CURRENT_WORK.md)。下方按時間保留技術驗收記錄，不是多個同時有效的待辦版本。使用者最新優先為50低軌衛星／10不同軌道未知物與入鏡觸發錄影；地球反光／夜光／可控雲及其餘校準明確延期。

**Latest bounded feature:** [Stargaze-inspired event recording](STARGAZE_EVENTS.md): 50 synthetic LEO observers, 10 independently defined elliptic target orbits, one common 300-frame truth sequence, 15,000 camera checks. Actual mask/brightness-confirmed optical entry creates MP4; inactive views create none. Synthetic 550km/5-plane fleet speed7.585km/s verified against analytic orbits; source geometry/shading preserved. Batch candidate scan and persistent event replay, not50 concurrent real-time GPU streams or actual Starlink sensor calibration.

Updated: 2026-10-14. Current module: **Decide**.

## Current product state

**2026-10-14 optional linear HDR diagnostics:** raw floating-point SceneColor/PFM channel now passes 2×light, cos60°, +4EV independence, >1 highlight and channel/row-orientation controls. Actual-world frozen comparisons retain mask/target display behavior; default output remains RGB PNG+mask, with no extra PFM. [Evidence and limits](P3_LINEAR_HDR_RESULTS.md). Relative linear response is accepted; measured BRDF and absolute camera calibration are still pending.

**2026-10-14 direct Sun self-shadow:** explicit ray-traced SceneCapture, target-only caster geometry and RHI capability records now pass independently predicted blocker on/off/moved tests; CSM independent control passes too. [Latest results](P3_SELF_SHADOW_RESULTS.md). New 300-frame science preview preserves all prior masks/camera/truth. Earthshine/Moon shadows, measured spacecraft BRDF and absolute sensor calibration remain pending.

**2026-10-14 bounded P3 implementation:** source shading preserved, camera-local grey Lambert Earthshine, declared display tone and true-position star display now have two 300-frame runs and [P3 validation](P3_APPEARANCE_RESULTS.md). No nearblack target pixels in this demo versus baseline maximum39.22%, 300 masks unchanged. Full self-shadow, measured BRDF/camera calibration and T1 training adapter remain pending; previous planning entries below describe their earlier state.

**Latest project-validated:** P1 shared celestial state and bounded P2 persistent M2X world completed 300 frames / 30 FPS / 1024² / 10 seconds, with one world initialization and synchronized RGB/mask/truth. [CONSTELLATION_DESIGN.md](CONSTELLATION_DESIGN.md) is the current scope and [persistent-world.json](../validation/persistent-world.json) is the evidence. P3 physical appearance remains unaccepted; P4/P5 and second-machine acceptance remain pending.

**Latest research/document result, not implementation:** [four dataset review](DATASET_METHODS_REVIEW.md) updates P3 material/lighting/camera requirements and T1–T5 training integration. [TRAINING_DATA_SPEC.md](TRAINING_DATA_SPEC.md) and [DATA_CONTRACTS.md](DATA_CONTRACTS.md) define planned export/provenance/split/quality semantics; no new strict schema, exporter, dataset/trainer or calibrated sensor model has been implemented. The following M01–M17 table is retained as a historical checkpoint.

**M01–M17 complete:** physical-scale WGS84 Earth, HYG stars and traceable model packages now accompany 300-frame, 30 FPS synchronized observer videos. Three views of a rotating target and one view of two similar crossing objects passed new acceptance at 512×512. Target/environment packages, scene configuration and coordination stay separate. See [synchronized scenarios](SYNCHRONIZED_OBSERVERS.md); [NEXT_MILESTONES.md](NEXT_MILESTONES.md) is the primary ordered milestone list.

| Phase | Current evidence | Missing |
|---|---|---|
| Development foundation | Editor/MCP asset persistence and native loading confirmed | No new foundation work needed |
| Shipping feasibility | External GLB, frozen RGB/masks, locatable loading failures and continuing batches | Full release dependency audit |
| Contracts / physics | Versioned physical contracts, two-body/torque-free worker, GCRF rendering adapter | Higher fidelity models are later iterations |
| Local dataset generator | Three synchronized 300-frame rotation videos, one 300-frame crossing video, one shared propagation per run | Remaining disappearance cases, five 1024² scenarios and robust workflow, M18–M20 |
| Portable release | Worker relocation proof exists | Unified offline package and second Windows machine, M21–M24 |

## Evidence labels

**Source-supported:** [SOURCE_CREDITS.md](../SOURCE_CREDITS.md) identifies owners, exact source locations/versions, modifications and retained notices. It includes prior physics references and all adopted environment/target assets.

**Project-validated:** [physical truth](../validation/physical-truth.json), [environment/models](../validation/environment-models.json) and [synchronized scenarios](../validation/synchronized-scenarios.json). New evidence confirms 300 common timestamps and target states/IDs across three views, distinct observer navigation, actual rotation and non-colliding image crossing at frame 150. Shipping executable is unchanged from Checkpoint C; no SAC recheck or rebuild was required.

**Inference:** geometric/physics checks do not establish real-sensor radiometry or authentic Landsat/Bennu mass, inertia and orbit. Earth appearance and stellar brightness are declared approximations. Complete license/redistributable clearance remains part of release preparation.

## Next action

Current next action is **remaining P3 self-shadow/reference-material validation**, plus bounded **T1 adapter fixtures** before large generation. Known-plane/source-shading diagnosis passed this round. The ordered tasks and preserved historical M18–M24 requirements are in [NEXT_MILESTONES.md](NEXT_MILESTONES.md). No repeat SAC scan, old mask sweep or dynamics acceptance is required without a new regression.
