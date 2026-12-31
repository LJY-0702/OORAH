> 歷史／專題證據：不是現行工作計畫。來源：tag `archive/local-alpha`（2026-10-13），2026-11-05 搬入 archive。現行要求依根目錄 01／02／03。

# Continuous constellation rendering: current implementation facts

Current module: Evidence. Missing: agreed constellation/view count and measured phase-level CPU/GPU timings. Next action: define one workload before choosing scheduling or compute changes.

## Project-validated: code and retained alpha evidence

These are inspected implementation facts, not a new benchmark. Paths are relative to the repository root.

| Fact | Exact location |
|---|---|
| Orbital and attitude states are propagated on CPU in Python, before native rendering starts. RK4 steps are nested over samples, substeps and bodies; state records are retained in memory. | `Simulation/dynamics/sequence.py::propagate`, lines 9–61; `Simulation/dynamics/physics.py::rk4`, line 17, `orbit_step`, line 31, `attitude_step`, line 78; `Simulation/adapter/physical_replay.py`, line 77 |
| Observers consume one shared propagated record sequence, but their renders execute sequentially. Each observer invokes one native process for its complete frame batch, rather than one process for every frame. | `Simulation/adapter/physical_replay.py::_generate`, lines 121–132; `Simulation/adapter/observer.py::render`, lines 23–45; `Simulation/replay/sequence.py::replay`, lines 140–166 |
| Each sample becomes a separate JSON scene and native job. The native coordinator loads that job, warms it for 60 engine ticks, captures it, destroys loaded actors and proceeds to the next job. | `Simulation/replay/sequence.py`, lines 143–162; `Simulation/BastionSim/Source/BastionSim/Runtime/RunCoordinator.cpp::StartJob`, lines 37–50, `FinishJob`, lines 52–59, `Tick`, lines 61–79 |
| Static mesh loading has a bounded 16-entry cache, so unchanged mesh geometry is not reparsed each frame. Actors/components, camera/lights and render targets are still created per job. | `Simulation/BastionSim/Source/BastionSim/Runtime/PackageLoader.cpp::LoadOne`, lines 65–125; `RenderAdapter.cpp::CaptureStep`, lines 40–108 and 115–148 |
| RGB and instance mask use Unreal SceneCapture render targets. Automatic per-engine-frame capture is disabled. Each pass explicitly calls `CaptureScene`, then `FlushRenderingCommands`, then reads pixel arrays onto the CPU and saves PNG. This is a synchronous orchestration path without a readback queue. | `Simulation/BastionSim/Source/BastionSim/Runtime/RenderAdapter.cpp`, line 53, RGB lines 115–128, mask lines 143–173; `DatasetExporter.cpp::SavePng`, lines 25–31 |
| RGB and mask capture yield for two engine ticks while the sample pose is frozen. Mask palette checking and histogram accumulation loop over every CPU pixel. | `RenderAdapter.cpp`, lines 109–110, 137–140, 161–173 |
| MP4 is encoded after all frame PNGs have been generated and validated. The implementation explicitly selects Windows Media Foundation software encoding (`h264_mf`, `-hw_encoding 0`), then decodes the video for frame/timing verification. | `Simulation/replay/sequence.py`, lines 173–217; `Simulation/replay/video.py::encode`, lines 43–65, return metadata lines 87–93 |

Retained functional alpha evidence: `Simulation/docs/validation/local-alpha.json` records 2,100 observer frames, five scenes and seven views. `Simulation/docs/LOCAL_ALPHA.md`, “已完成驗收”, records the successful suite taking 2,912.725 seconds (48 min 33 sec), against 70 seconds of combined output-video duration. This is approximately 0.72 delivered observer frames per wall-clock second for that suite; it includes propagation, adaptation, native work, file operations, validation and encoding, not GPU-only throughput. Rotation view replay totals are 380.555, 344.124 and 365.701 seconds for 300 frames each. “本輪效能與修正” records a 20-frame pilot improving from 107.549 to 33.82 seconds after mesh caching and native PNG decoding, with labels unchanged. That combined intervention does not isolate each optimization's contribution.

## Inference

The repeated 60-tick warmup, per-job object creation, two synchronous capture/readback passes, CPU PNG work and software encoding provide concrete reasons GPU activity may occur in short bursts between CPU or coordination work. These are candidates for bottlenecks, not measured shares. The retained timings do not show that RK4 is the dominant cost.

Low overall GPU utilization alone cannot establish a need for GPU dynamics: moving a small propagation workload to GPU would not remove serialized warmups, host-side scene assembly, synchronous capture readback, disk output or software encoding. Also, this implementation's CPU dynamics does not mean its images are CPU rasterized: images go through Unreal's SceneCapture rendering path. Which physical GPU/driver/backend was active is not established by this code inspection alone.

Numerical simulation necessarily advances discrete states and video necessarily samples images. The product distinction to resolve is whether the user rejects the current stop/load/capture/reassemble workflow, requires continuously resident scene evolution and concurrent observation, or additionally rejects per-frame file output. These are different acceptance criteria.

## Source-supported

No new external API or performance claim is asserted here. Existing Unreal/glTFRuntime/Pillow credits remain in `Simulation/docs/SOURCE_CREDITS.md`. This fact record derives from project implementation and retained project results; API-level redesign must cite primary documentation when chosen.

## Unknown / missing completion criterion

No retained profiler trace partitions physics, JSON/asset setup, game/render thread work, GPU rendering, GPU wait/readback, PNG, disk, validation or video encoding. No measured multi-view concurrency, memory budget, GPU engine utilization, or Starlink-scale throughput exists. Read-only CIM hardware inventory was denied by the current sandbox; no elevation or benchmark was performed. Target laboratory hardware remains unspecified here.

Recommended next action: ask for the total constellation size, concurrently rendered camera count, output resolution/FPS, and whether continuously simulated states may be sampled for dataset output. Use these to define one workload and its success threshold before selecting an architecture.
