> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Packaged runtime proof

Current module: Decide. Missing: none for this bounded static Shipping proof.
Recommended next action: select the next dynamics/sequence milestone against the existing roadmap.

## Current verdict: PASSED bounded acceptance

Shipping compilation, packaging, external GLB loading, frozen RGB/mask output, load failures and exit status pass on this machine. See [acceptance and failure history](../validation/runtime-proof.json). This is one static frame, not the complete video dataset tool.

Three bounded mask fixes initially failed: Lighting, independent target and independent capture actor. After stopping fixes, runtime observations proved the shader map, Unlit flag, parameter values and material slots valid. Applying labels before warmup produced nonempty HDR, distinguishing same-frame replacement from shader/parameter availability.

The final renderer captures RGB, substitutes labels, yields across two engine ticks, then captures HDR IDs and restores original materials. Static mesh transforms and camera stay frozen at the configured timestamp throughout. **Project-validated:** same-frame replacement gave zero pixels; yielding gives correct pixels. **Inference:** render-state settling explains the difference; the precise UE internal mechanism has not been isolated. Do not generalize this synchronization method to moving/animated geometry.

Mixed and existing-output batches return 2; pure success returns 0. Windows graceful engine exit discarded the nonzero requested code. Failed queues now force termination of their own dedicated process only after GPU readbacks, atomic manifest writes and model cleanup finish. This skips final engine destructor/config cleanup on failed queues; successful queues exit normally. It does not terminate an interactive Editor.

Fresh Editor DLL loading is also blocked by Code Integrity Event 3077 / GetLastError 4551. Compilation succeeds; the Shipping executable starts. No security policy was changed.

## Bounded goal

A Windows Shipping executable loads external model packages and one separate scene definition, then writes one RGB PNG, one visible-instance PNG, and a manifest at one frozen timestamp. Models can be added after packaging without changing core code or cooked content. Missing required models fail the batch; the same process continues to later jobs.

## Module interfaces

| Module | Interface and owned implementation |
|---|---|
| RunCoordinator | CLI/batch scheduling, warmup and result coordination |
| ScenarioConfig | JSON input, schema/version/pose/ID validation; meters to renderer centimeters |
| PackageLoader | Manifest, package-local paths, GLB scope checks, mesh creation, provenance/errors |
| RenderAdapter | Opaque capture session; frozen RGB, label settling over engine ticks, HDR capture, palette checks and material restoration |
| DatasetExporter | New output directory, PNG encoding, atomic manifest completion |

`Source/BastionSim/Runtime` contains the implementations. The coordinator contains no model-specific definitions. `model-packages` owns geometry and provenance; `scenarios` owns positions, initial rotations, camera, and timestamp. The proof uses local X-forward/Y-right/Z-up axes, not an Earth inertial frame. Dynamics and body-frame normalization remain future gates.

## Commands from repository root

```powershell
.\Simulation\tools\Build-UnrealEditor.ps1
```

The commands below describe the creation workflow. Fresh project Editor DLL loading is currently blocked on this machine; compilation alone does not make this command usable:

```powershell
& 'C:\Program Files\Epic Games\UE_5.8\Engine\Binaries\Win64\UnrealEditor-Cmd.exe' `
  "$PWD\Simulation\BastionSim\BastionSim.uproject" -run=pythonscript `
  "-script=$PWD\Simulation\tools\create_runtime_assets.py" -unattended -nullrhi -nosound
.\Simulation\tools\Package-UnrealRuntime.ps1
.\Simulation\tools\Verify-PackagedRuntime.ps1
```

Close Editor after saving wanted work before rebuilding DLLs. Verification uses a local Python interpreter (default ignored setup-cache; override `-PythonExe`); the packaged renderer itself does not need Python. Build and package logs are under `BastionSim/Saved/Logs`; packages under ignored `dist/runtime-proof/Windows`; acceptance outputs under ignored `runs/runtime-proof/<run-id>`.

To render an individual scene with the Shipping executable:

```powershell
.\Simulation\dist\runtime-proof\Windows\BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe `
  /Game/Runtime/BastionRuntime "-BastionScenario=$PWD\Simulation\scenarios\proof-occlusion.json" `
  "-BastionOutput=$PWD\Simulation\outputs\my-new-run" -RenderOffscreen -unattended -nosound
```

Output must be a new directory. Exit is 2 if any job fails and 0 only if all succeed. Failed jobs write `manifest.json` with code/location/message if their output directory could be created. Existing outputs are refused; repeated-run acceptance confirms their manifests are unchanged.

Use `Package-UnrealRuntime.ps1 -SkipCook` only for code changes with unchanged cooked assets. It takes approximately 75 seconds on this machine; the first full cook/package took 13 minutes 16 seconds.

## Expected acceptance (defined before execution)

1. External packages copied after packaging render with unchanged executable and pak hashes.
2. Mask has only exact uint8 IDs: R=id, G=B=0, background=0. RGB and mask dimensions match.
3. Independent ray/box visibility matches interior pixels; allow one raster boundary pixel. ID 3 is fully occluded and has zero visible pixels.
4. Missing and corrupt required packages fail; later valid scene succeeds in the same process. Optional missing model is recorded but does not fail the batch.
5. Existing output manifests are unchanged on a repeated run.

## Supported range and evidence labels

**Source-supported:** Runtime loader, cooking, and capture API records are in [research-runtime-render-proof.md](research-runtime-render-proof.md). glTFRuntime is vendored at commit `cef7be26f803b1728508218957ea9d1baf01400d`, MIT license retained.

**Inference:** Material-label capture should preserve visible occlusion for static opaque geometry; pixel acceptance must demonstrate it. Color output and labels use the same frozen transforms and camera, with sequential render passes. This is not a motion or temporal-rendering guarantee.

**Project-validated:** Final run `93cc05d6-7005-4d01-8fa1-cbbe7a2be238` passes all acceptance groups. Counts: background 242,222; ID 1 16,002; ID 2 3,920; fully occluded ID 3 zero. The independent ray/box calculation has **zero pixel mismatches**, even before the allowed one-pixel boundary tolerance. Three frozen masks are identical across jobs and processes; RGB is nonempty and original colors return after labels. Missing/corrupt required manifests fail with locations, later valid jobs succeed, optional errors are recorded, process exits are 2/0 as appropriate, repeated manifests stay unchanged, and executable/IoStore hashes stay unchanged after adding external package folders.

The original cubes are 2 m, created with `create_proof_models.py`, CC0. They measure projection rather than satellite realism. The proof rejects transparency, two-sided materials, URI/external resources, skins/animations, and node transforms. IDs are 1..255. No Earth/star accuracy, dynamics, trajectory, MP4, multi-observer output, offline second-machine portability or throughput target has passed yet.

## Future model acquisition

User-requested categories: Earth, star fields, satellites, asteroids, bananas, bicycles and other unusual space objects. Prefer accurately documented free assets; each package must record source, exact license, redistribution and dataset-use permission, dimensions and fidelity limits. Free download alone is insufficient. Background reference frames/epochs and star-catalog provenance require their own later validation.
