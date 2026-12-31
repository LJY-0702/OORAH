> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# M06: physical data contracts v1

2026-10-14 event workflow：v1 scenario／worldstate observer上限由3擴充為50，保留原1／3視角相容性；scenario observer可選`body_model_id`並檢查模型引用。unknown instance IDs仍是獨立真值，native mask值1–10另映射，不把50已知fleet混成未知target。event clip的annotation保持global frame/time，native mailbox／MP4用local clip frame/time，`capture-links.jsonl`明示對照。[實作與驗收](STARGAZE_EVENTS.md)。

2026-10-14 linear diagnostic addition：native replay內部optional `render_profile.diagnostic_linear_hdr` boolean，defaultfalse。true才寫RGB float32 little-endian bottom-to-top PFM（GPU來源RGBA16f）；不是v1 scenario／Observation正式欄位、不是新training ground truth、沒有改mask與JSONL格式。Native manifest列出診斷檔與encoding，capture／RT count明示3而非2；切換flag被session topology guard拒絕。[量測與讀取工具](P3_LINEAR_HDR_RESULTS.md)。

2026-10-14 implemented optional v1 field: `environment.illumination.target_shadow_mode` enum `none` / `shadowmap_sun` / `raytraced_sun`, default `none`. The live adapter forwards it into native `render_profile`; changing it during a persistent session is rejected. Root run manifest records requested mode; first native frame records actual RHI/capture/shadow capability. Unsupported ray-tracing capability fails explicitly. Camera, worldstate, labels and truth formats unchanged. See [validated bounded scope](P3_SELF_SHADOW_RESULTS.md).

Updated: 2026-10-14. Current module: Decide. Existing v1 contracts and P1/P2 evidence remain valid; the research-derived training extensions below are **planned, not schema-supported yet**.
Missing: versioned training export contract and adapter round-trip. Next action: T1 small fixtures; P3 physical appearance remains a separate gate. Historical M06 details below describe their original milestone, not the current product state.

2026-10-14 implementation addition: strict scenario v1 now accepts optional `environment.illumination.film_toe` (finite 0..1) and `earthshine_enabled` (boolean), retaining all old required fields/default behavior. Runtime internal scene profile accepts up to64 finite rotation/intensity Earth lights and freezes their topology through the run; invalid values fail. This is not the planned general training schema. P3 run manifests declare sensor_calibrated, catalogue_display_only and training_eligible; see [P3 results](P3_APPEARANCE_RESULTS.md).

## Compatibility and responsibilities

Every physical document has `contract: bastion.<kind>` and `schema_version: 1`. Normative Draft-7 schemas are in `contracts/schemas`; `contracts/definitions.py` regenerates them. The existing proof files also have version 1 but different coordinate/physics scope. They stay legacy proof inputs. Named contracts prevent those local poses from silently becoming GCRF data.

| Kind | Owns |
|---|---|
| model | Stable model ID; package-local GLB/hash; center-of-mass body frame and body-from-asset transform; dimensions, mass, inertia and their provenance; notices/permissions |
| scenario | Expected model IDs/references, instances/required flags, object/observer initial states, camera/mount/pointing/exposure, epoch, seed, duration/FPS and dynamics assumptions |
| worldstate | Immutable sampled object/observer physical states, frame/time/epoch, dynamics/producer/version and evidence kind |
| observation | Separate available inputs and supervised target truth; distance/relative velocity/range rate, existence, local mask-to-global-ID mapping, visible counts/boxes |
| run | Lifecycle, input hash/seed, expected/actual frame counts, required/loaded models, artifact hashes and errors with location/cause/fix |

At M06 the renderer did not consume physical contracts; M11–M13 subsequently added adapters and P1/P2 now produce worldstate/observation/celestial records. This document retains the M06 rules; current implementation status is in [CONSTELLATION_DESIGN.md](CONSTELLATION_DESIGN.md).

## Frames, units and time

World position/velocity is GCRF meters and m/s; frame/epoch approximation is declared in dynamics. Body axes are right-handed X-forward/Y-left/Z-up, origin at center of mass. Angular velocity is body-frame rad/s. Hamilton quaternion order is `xyzw`, body-to-world. Invalid nonunit input is rejected rather than normalized silently.

`body_from_asset` maps asset into body; `body_from_camera` maps CV camera into observer body. Translation is meters in the destination frame. Camera axes are X-right/Y-down/Z-forward. Matrices are row-major for column vectors; right-handed GCRF-to-CV rotation has determinant +1. This differs from earlier left-handed UE-local proof metadata.

Sample time is `frame_index/fps` after UTC `epoch_utc`. Complete WorldState count is `duration_s*fps`, no duration endpoint. Production default stays 10 s/30 FPS/300 records; the contract fixture has only one initial sample. Physics steps per frame is four; two-body mode selects RK4, calibration selects given samples.

## Distance, orbit and hidden truth

`truth.relative_reference` defines **observer body-origin/center-of-mass** relative position, velocity, range and range rate. At the same epoch:

```text
dp = target.position - observer.position
dv = target.velocity - observer.velocity
range = norm(dp)
range_rate = dot(dp, dv) / range
```

These are not pixel speed or the derivative of coordinates in a rotating camera. Optical center is separately reconstructed from true camera extrinsics. A nonzero mount offset must be included when evaluating optical-center range against body-origin labels; the fixture co-locates camera and observer origin.

Orbit truth is position/velocity at the epoch plus gravity/dynamics model, sufficient to define the selected-model trajectory without singular classical elements. M08–M10 must actually integrate and validate it. Candidate orbits/admissible regions belong to **Estimate**, separate future algorithm results; they cannot overwrite WorldState.

Existing hidden objects retain state/range/velocity; zero visible pixels implies null visible box, not nonexistence. Visibility reason may be visible/occluded/out-of-view/unloaded/unknown; zero mask alone cannot determine the cause. Nonexistent objects have null physical state/derived labels and `not_present`. Global IDs may exceed 255; per-observer `mask_value` is unique 1–255, background 0.

Target truth is supervision/evaluation, not inference input. Navigation source is explicitly truth/simulated measurement/measured; true observer state remains separate for physical labels. Oracle navigation/camera must agree with truth. This preserves the boundary for later noise modelling.

## Reproduce validation

```powershell
.\Simulation\tools\Setup-ContractValidator.ps1
& .\Simulation\.setup-cache\python313-embed\python.exe Simulation/contracts/validate.py Simulation/contracts/examples/scenario.json --check-files
& .\Simulation\.setup-cache\python313-embed\python.exe Simulation/contracts/validate.py Simulation/contracts/examples/worldstate.jsonl --scenario Simulation/contracts/examples/scenario.json --check-files
& .\Simulation\.setup-cache\python313-embed\python.exe Simulation/contracts/validate.py Simulation/contracts/examples/observation-occluded.json
& .\Simulation\.setup-cache\python313-embed\python.exe Simulation/contracts/migration.py Simulation/scenarios/proof-occlusion.json
```

Pure-Python fastjsonschema is pinned; validation is offline and default injection disabled. Additional checks cover finite numbers, unit quaternions (squared-norm tolerance 1e-8), symmetric positive-definite inertia, unique IDs, references, complete sample count/time/initial state, rigid camera matrices, relative label consistency and visible boxes. Completed run records require validation, all necessary models, all frame counts and image indices, required artifact kinds, and no errors.

`--check-files` is strict file preflight, checking every declared model manifest/asset/notice or run artifact/hash. It is distinct from optional-failure policy of a running generator. It does not certify full glTF conformance, orbital accuracy, actual imagery or decoded video. Package asset/notice paths stay inside the package; scene references may locate packages outside the scene folder. Packages cannot provide executable hooks.

`valid_contract` means structure/numerical consistency, not validated simulation or a valid complete dataset. JSONL verification checks the complete scenario frame count, indices, epoch/FPS/dynamics, entity sets and initial states. Errors return code/location/cause/fix and exit 2.

## Examples and migration

The contract cube copies original CC0 2 m geometry, assumes 1 kg and estimates uniform-cube inertia 2/3 kg m² per axis. These are labelled derived/synthetic/estimated, not measured satellite properties. All physical/observation examples are `contract_fixture`; the visible/hidden labels illustrate the schema rather than claim a rendered physical scene.

Migration reporting lists retained fields and required explicit inputs. Model migration needs mass/inertia/body frame/provenance/license; scene migration additionally needs epoch, GCRF transform, velocities, angular velocities, quaternion conversion, observers and dynamics/time settings. No converter invents missing physics. Existing local proof files remain executable.

## Evidence labels

**Source-supported:** [Draft-7 specification](https://json-schema.org/specification-links#draft-7), [fastjsonschema API](https://horejsek.github.io/python-fastjsonschema/) for Draft-7 support/default control, original handoff and [ADR-0001](ADR-0001-platform-and-runtime.md) for project requirements. Terms are in root CONTEXT.md.

**Inference:** these named contracts form the future dynamics/render exchange seam. A contract does not establish a usable dynamics runtime or physical accuracy.

**Project-validated:** [data-contracts.json](../validation/data-contracts.json): six valid documents, strict model/asset preflight, one complete WorldState fixture, retained hidden truth and eleven rejected cases—mass, inertia, quaternion, nonfinite velocity, duplicate IDs, frame time, relative velocity, invisible box, false completed, legacy format, initial-state mismatch. No new propagation or rendering is claimed.

## Planned training/export contracts after the four-dataset review

**Inference / planned:** [four-paper decisions](DATASET_METHODS_REVIEW.md), [training specification](TRAINING_DATA_SPEC.md). Names below are proposed semantics, **not fields currently accepted by the strict v1 schemas**. Implement a new named training/export contract plus versioned extensions when needed; do not inject unsupported keys into production v1 records or rename existing fields silently.

| Proposed scope | Required semantics and failure policy |
| --- | --- |
| dataset/sample identity | dataset version, globally unique sample_id, world_run_id, sequence_id, observer_id, frame/snapshot/time, parent_sample_id for derivatives; frame PTS/image paths explicitly linked |
| split/provenance | split, split_group, seed/resolved sampling config, model-family/background/domain groups, generator/runtime/asset hashes, renderer/camera/sensor/augmentation version; same-world observers and all parents/derivatives stay in one split |
| target labels | candidate class versus persistent world/track identity versus local mask label; annotation_source renderer/manual/pseudo/derived; no oracle target fields exposed as inference inputs |
| visibility/quality | existence, geometric visibility, photometric observability, quality status/reason independently; unavailable values explicitly unknown, rejection ledger includes attempt/seed/reason; empty/corrupt is not interchangeable |
| geometry/pose | visible box unchanged; optional projected-model box separately tagged; canonical camera-from-body 4×4 from shared snapshot, body-to-model frame and physical origin; optional keypoint definition belongs to known model version |
| camera/render/sensor | K, dimensions, FOV definition, distortion/none, pixel convention, actual RGB lighting/capture settings, material provenance, fixed/estimated/oracle focus/exposure source, exposure/GT temporal policy; unimplemented physics never labelled calibrated |
| storage/export | canonical RGB/label path and encoding; binary/RLE/polygon adapter and conversion policy; input/supervision permissions; archive/shard index if used; each required artifact/hash/count passes before completed |

SPEED-style scalar-first pose and BOP row-major model-to-camera R / mm t require independent basis/origin/unit conversion and point reprojection, not just quaternion reordering. Pose translation to optical center differs from existing observer-COM `range_m`; preserve both semantics and offsets. BOP model_id is not a global track ID; RLE and YOLO polygons carry no implicit cross-frame identity.

Future depth, if chosen, must state camera-z depth versus Euclidean range, metric scale/units, invalid mask/value and background policy; amodal mask and per-part labels require separate outputs. No four-paper finding changes the current visible-only mask into these unimplemented products.

**Challenge / acceptance:** single and multiple instances, N=0, complete occlusion with existence retained, holes/disconnected pieces, clipping, known 90° rotations and nonzero mount/model offsets. Exact canonical mask/RLE round-trip, declared polygon loss/reject, same pixels/boxes/IDs/time, export unit/frame round-trip, split audit, chosen trainer empty-sample and forward/loss smoke. Current schema validity is not proof these additions pass.
