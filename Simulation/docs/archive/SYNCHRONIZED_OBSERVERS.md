> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# M16–M17: shared truth, synchronized views and tracking scenarios

Updated: 2026-10-13. Current module: Decide.
Status: M16–M17 complete; actual 300-frame three-view and crossing acceptance passed.
Missing for local alpha: M18–M20 disappearance cases, 1024² five-case scale and workflow robustness.
Next action: group M18–M20 into the next bounded local-alpha goal.

## One command, all declared observers

From the BASTION root with the existing development runtime:

```powershell
.\Simulation\tools\Generate-PhysicalSequence.ps1 -Scenario .\Simulation\scenarios\rotation-three-observers.json
```

By default every declared observer is rendered (1–3). To select two:

```powershell
.\Simulation\tools\Generate-PhysicalSequence.ps1 -Scenario .\Simulation\scenarios\rotation-three-observers.json -Observer observer-1,observer-3
```

For the similar-object crossing case:

```powershell
.\Simulation\tools\Generate-PhysicalSequence.ps1 -Scenario .\Simulation\scenarios\similar-objects-crossing.json
```

Each case contains 300 samples, 30 FPS, 10 seconds and 512×512 imagery. Timeout defaults to 900 seconds **per observer**, not the entire multi-view run. The original single-observer call remains available; old single-view `inputs/scene.json` and `inputs/samples.jsonl` paths are preserved. Multi-view inputs live under `inputs/<observer-id>/`.

## Outputs and invariants

| Path | Meaning |
|---|---|
| `worldstate.jsonl` | One shared propagation containing all declared observers and targets; never re-propagated per view |
| `rendered/<observer-id>/` | The selected observer's ordered frozen RGB/masks and H.264 preview |
| `observations/<observer-id>/annotations.jsonl` | Per-view physical labels including that observer's navigation state, camera transform, target range and relative motion |
| `annotations.jsonl` | Combined labels ordered by frame index then observer ID; target world states are identical across views |
| `synchronization.json` | Shared WorldState hash, selected view IDs, frame count/time rule, global target IDs and pointing modes |

Only all selected views completing successfully can make the root run `completed`. Counts stay zero until that view's rendering, encoding and annotation export succeed; a later view failure leaves earlier artifacts available while marking the **whole selected run failed**. Rendering does not silently omit a selected observer. Root manifest image/frame/hash validation covers every selected view.

Model/environment packages and source notices are copied once per run. `adapter/physical_replay.py` handles the run and shared propagation; `adapter/observer.py::ObserverRenderer` owns camera replay and per-view labels. `adapter/environment.py` records an observer ID with each local origin, while Earth orientation/time are common. No Unreal core or native runtime rebuild is needed for M16/M17.

## Scenarios and expected evidence

| Scenario | Configuration | Completion criterion |
|---|---|---|
| `rotation-three-observers` | One NASA Landsat 7 geometry instance, ID 3101; three observer origins separated by metre-scale offsets; principal body-X spin 0.55 rad/s | Each view has 300 frames at `i/30`, the same target truth and ID; observer navigation/camera transforms differ. Accumulated rotation ~5.4816667 rad over the sampled interval; visible shape extent changes by ≥5 pixels. |
| `similar-objects-crossing` | Two identical Bennu-shaped instances, IDs 4101/4102; initial depth 24/30 m, lateral offset −4/+4 m, relative lateral velocity +0.8/−0.8 m/s | Projected horizontal ordering reverses around frame 150 / 5 s; both IDs are visible at the endpoints and remain present through overlap. Minimum world center separation stays >5 m, so this is image crossing, not collision. |
| Two-view selection smoke | One frame from observer-1 and observer-3 of the rotation configuration | Exactly the selected two views, correct observer navigation state and identical target truth; observer-2 is not silently included |

These are original synthetic initial conditions, not per-frame animation tracks. The existing two-body/torque-free worker produces the sampled motion. Ideal target lock in the rotation case explicitly uses truth; it is not a learned or measured pointing/association algorithm. The crossing case uses fixed inertial pointing. Near-field scale is chosen for recognizable pixel sizes, not a claim about typical real observation geometry.

## Evidence labels and limits

**Source-supported:** all prior mathematical references and NASA/HYG/Kenney model/environment owners, versions, exact locations, licenses and modifications remain in [SOURCE_CREDITS.md](../SOURCE_CREDITS.md). This milestone adds original orchestration/scenario code, not a new external implementation or model.

**Inference:** shared truth plus calibrated geometric transforms provide supervised data for future tracking/association research. This does not prove a trained model can recover a unique orbit from a single optical entry, and does not supply sensor radiometry, measured spacecraft inertia, real ephemerides or estimated navigation errors.

**Project-validated:** [synchronized-scenarios.json](../validation/synchronized-scenarios.json) records passing `tools/verify_synchronized_scenarios.py` evidence: common time/WorldState, correct observer-specific navigation, cross-view stable labels, actual 300-frame video decode counts, principal-axis rotation, visible shape change, projected crossing, endpoint image ordering and physical separation. It does not rerun SAC, the orbit-integrator accuracy sweep or the old cube pixel comparison. Runtime SHA-256 matches the M14–M15 Shipping executable; no native rebuild was needed.

Measured result: three rotation videos contain 900 observer frames and one crossing video contains 300. Rotation accumulates 5.481666666662334 rad versus 5.481666666666667 expected; bbox extent changes by 61/67/60 pixels across the three views. Crossing occurs at frame 150 (5.0 s), with minimum center separation 5.999866766354472 m and both IDs visible at both endpoints. Two-view selection was exercised with one frame per selected view; this smoke check is not a claim that a second pair of full-length videos was generated.

Actual development-machine replay/export time was 333.021 / 319.693 / 321.113 seconds for the rotation views and 317.711 seconds for crossing: 1291.538 seconds (21 minutes 32 seconds) total. This includes mask decoding/box export and video validation, not only GPU capture. These are measured runs, not future throughput guarantees. Full-size output measurements may justify optimizing export during M19; no optimization or rerendering was introduced here.

Delivered run folders: `outputs/rotation-three-observers-m17` and `outputs/similar-objects-crossing-m17`. Each has `rendered/<observer-id>/preview.mp4`; root WorldState, synchronization metadata and per-view/combined observations accompany the videos. Source notices were prepared before these final runs.

The 1024×1024 five-scenario acceptance remains M19, workflow/batch robustness M20, and portable/second-machine release M21–M24. Geometric invisible-reason classification and bounded disappearance/reappearance cases remain M18. Existing Earth, light, static star, COM/mass/inertia and sensor approximations are unchanged and retained in the output.

## Decision record

Adopt the already validated renderer/physics and render selected views sequentially from a single propagated sequence. This isolates the new behavior to observer selection, label export and synchronization metadata. Review the decision if full-scale resource measurements show a bottleneck or a selected view can complete while root synchronization fails. Next bounded goal after acceptance: M18–M20, the remaining disappearance cases and complete local alpha workflow.
