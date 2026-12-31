> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Sampled sequence replay

Current module: Decide. Missing: none for the sampled three-frame replay milestone.
Next action: select the dynamics-worker deployment/accuracy gate before claiming orbital trajectories.

## Task card

Question: can independently supplied world-truth samples be replayed into ordered RGB/mask frames without changing the renderer core?

Intended use: establish the truth-file-to-sequence interface before a dynamics worker or video encoder depends on it. ADR-0001 requires truth first, rendering second. This milestone consumes truth; it does not replace Basilisk or implement orbital physics.

Scope: one fixed camera, the current opaque GLB package contract, 1–120 samples, finite strictly increasing timestamps, identical declared instance IDs at every sample, original geometric fixtures. Samples carry absolute local positions in meters and pitch/yaw/roll in degrees. Rendering remains frozen per sample.

Deliverables: reusable stdlib Python replay module; versioned JSONL example; ordered per-frame RGB/mask/manifests; consolidated truth JSONL and sequence manifest; actual Shipping execution evidence; Git record.

Completion criteria: three distinct sample states produce corresponding frame outputs; RGB and mask use the same sample timestamp/state; required failures make the sequence fail; existing output folders are refused; renderer executable remains unchanged. No MP4, moving camera, angular interpolation, dynamics accuracy or portable launcher is claimed.

## Evidence labels

**Source-supported:** ADR-0001 records the project requirement to generate world truth first and replay it through versioned files. Installed and previously exercised Shipping CLI accepts `-BastionBatch`; its implementation is `Source/BastionSim/Runtime/RunCoordinator.cpp`.

**Inference:** expanding validated truth samples into independent scene jobs should preserve per-frame synchronization through the existing frozen renderer. It reloads models per frame and may be slower than a future in-process persistent scene.

**Project-validated:** three samples at 0, 0.5 and 1 second ran through the unchanged Shipping executable in approximately 8 seconds. All 786,432 mask pixels match independently calculated ray/box visibility. ID 3 is initially fully occluded, then has 3,280 and 5,840 visible pixels. Required missing models cause all affected frames and the root sequence to fail with exit 2 and locatable errors. Existing output replay is refused without changing the root manifest. See [sequence evidence](../validation/sequence-replay.json). The existing static renderer gate is in `validation/runtime-proof.json`.

## Reproduce from repository root

```powershell
.\Simulation\tools\Replay-Sequence.ps1
```

This uses the original cube scene and `scenarios/proof-sequence.jsonl`, choosing a new UUID output directory. Default export now includes MP4; first run `Setup-VideoEncoder.ps1`, or use `-FramesOnly` for the original frame-only behavior. See [VIDEO_EXPORT.md](VIDEO_EXPORT.md). Override `-Scene`, `-Samples`, `-Output`, `-Runtime` and `-PythonExe` as needed. A new output path is mandatory. A project-local Python runtime is needed for this development replay front end; the Unreal executable itself does not depend on Python. A portable launcher is a later gate.

Each source JSONL row has version 1, consecutive `frame_index` from zero, a finite strictly increasing `timestamp_s`, and one pose for every declared instance ID. The scene owns the fixed camera, package references and required flags. Samples own time and poses. No interpolation or dynamics is performed.

Output contains `inputs/frame_*.json`, `batch.json`, `frames/<index>/rgb_000000.png`, `instance_000000.png` and per-frame manifests. Root `truth.jsonl` records the input poses/camera, loaded IDs and visibility counts. Root `manifest.json` records frame order, timestamps, paths and SHA-256 hashes. Each frame directory contains one frozen frame; the root index establishes sequence ordering despite the existing renderer's local filename ending in `000000`.

A required-frame failure marks the whole sequence failed. Completed frame files may remain for diagnosis, but no successful root manifest or completed truth file is written. Optional package errors remain in per-frame manifests and the truth lists only loaded IDs. The wrapper checks input/result state identity, PNG dimensions and exact-mask status; the independent cube geometry check is bounded fixture evidence, not automatic validation of arbitrary model accuracy.

## Decision and limits

Adopt the existing batch CLI as the first replay implementation. UE core/source and cooked content are unchanged. Package definitions, sampled truth and scene configuration remain separate. Reloading packages and warming up for every frame sacrifices throughput; consider a persistent scene only after measuring representative sequences. Frozen samples do not establish continuous motion, blur, frame-rate timing, orbital precision, MP4 or cross-machine portability.
