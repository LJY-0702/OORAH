> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Packaged runtime rendering proof

Current module: Decide. Missing: none for the bounded static proof. Recommended next action: choose the next dynamics/sequence gate using the recorded limits.

## Research task card

- Question: can the ADR's static, opaque GLB model packages be loaded after packaging and rendered into aligned RGB and visible-instance masks on UE 5.8?
- Intended use: select the minimum renderer adapter implementation and define a gate before dataset-generation work depends on it.
- Scope: Windows x64, one frozen perspective camera, opaque static geometry, local files, a small deterministic fixture. Excludes dynamics, motion blur, temporal rendering, transparency, and throughput optimization.
- Known facts: UE/MCP foundation has passed; that does not demonstrate packaged rendering. ADR-0001 selects glTFRuntime and independent model/scenario definitions.
- Stop criterion: primary sources identify runtime APIs and cooking requirements; the proposed mask method has explicit limitations and discriminating Shipping checks.

## Evidence cards — source-supported

### E1 — Runtime loader and cooked dependencies

Source: upstream [glTFRuntime documentation](https://github.com/rdeioris/glTFRuntime-docs#notes-when-packaging-a-game), retrieved 2026-10-12; mutable `master`, not a pinned compatibility guarantee. Exact sections: Features; Loading Scenes; Materials; Errors Management; Notes when Packaging a Game.

The documented scope includes packaged GLB/static-mesh loading and PBR materials. Filesystem loading is synchronous. Loader entry points can return null; asset-level errors should be exposed. Packaging must include the plugin Content directory when materials would otherwise be absent. The docs identify dynamic materials derived from packaged base materials and a `ForceMaterial` override. These statements describe upstream capability; UE 5.8 compatibility and BASTION output correctness require local runs.

### E2 — Concrete entry point and module boundary

Source: upstream [`glTFRuntimeFunctionLibrary.h`](https://github.com/rdeioris/glTFRuntime/blob/master/Source/glTFRuntime/Public/glTFRuntimeFunctionLibrary.h), declaration `glTFLoadAssetFromFilename`, lines 31–32 in the retrieved source. Arguments are filename, relative-to-Content flag, and loader config; result is `UglTFRuntimeAsset*`. Loader config and static-mesh generation config are separate objects: do not assume the filename call alone creates scene components.

Source: [`glTFRuntime.uplugin`](https://github.com/rdeioris/glTFRuntime/blob/master/glTFRuntime.uplugin), retrieved VersionName `20260826`, lines 17–29. It separates a Runtime module supporting Win64 from an Editor module. `CanContainContent` is true; the plugin enables ProceduralMeshComponent. Pin the actual downloaded revision in the dependency record before calling the integration reproducible.

Source: [`glTFRuntimeParserMaterials.cpp`](https://github.com/rdeioris/glTFRuntime/blob/master/Source/glTFRuntime/Private/glTFRuntimeParserMaterials.cpp), `LoadMaterial_Internal`, lines 40–65. Missing alpha mode defaults to OPAQUE; BLEND and MASK have different handling. The proof must reject unsupported package features explicitly rather than silently treating transparent geometry as opaque.

### E3 — Runtime capture and output

Source: Epic [USceneCaptureComponent2D::CaptureScene, UE 5.8](https://dev.epicgames.com/documentation/en-us/unreal-engine/API/Runtime/Engine/USceneCaptureComponent2D/CaptureScene). It renders to a texture target; manual capture should not also have `bCaptureEveryFrame` enabled.

Installed source: UE 5.8.3, build 58210709, relative to `C:/Program Files/Epic Games/UE_5.8/Engine/`:

| Location | Supported claim |
|---|---|
| `Source/Runtime/Engine/Classes/Components/SceneCaptureComponent2D.h:293–299` | Runtime `CaptureScene` declaration and redundant-capture warning |
| `Source/Runtime/Engine/Classes/Components/SceneCaptureComponent.h:60–68,142–148` | ShowOnly filtering excludes other primitives; it cannot preserve their occlusion if only the target is listed |
| `Source/Runtime/Engine/Classes/Components/MeshComponent.h:121` | Runtime material replacement via `SetMaterial` |
| `Source/Runtime/Engine/Classes/Engine/EngineTypes.h:537–543` | HDR scene color, final LDR color, and deferred-only BaseColor are different capture modes |
| `Source/Runtime/Renderer/Private/SceneCaptureRendering.cpp:170–181,275–280` | BaseColor/Normal have forward-renderer restrictions/fallback; do not assume identical capture behavior across renderers |
| `Source/Runtime/Engine/Public/ImageUtils.h:334,420` | PNG compression/export functions are runtime Engine APIs |
| `Source/Runtime/Engine/Private/ImageUtils.cpp:500,557–566` | Readback flags and gamma conversion affect exported pixel values |

### E4 — Stencil is not automatically visible-instance truth

Source: Epic [Post Process Materials, UE 5.8](https://dev.epicgames.com/documentation/en-us/unreal-engine/post-process-materials-in-unreal-engine), exact sections CustomDepth, Custom Depth Stencil, Temporal Anti-Aliasing, UV and ScreenPosition. Custom depth is a separate buffer and can visualize occluded objects. Temporal AA changes pixel correspondence; scene-texture dimensions can differ from viewport dimensions.

Installed source: `Source/Runtime/Engine/Classes/Components/PrimitiveComponent.h:860–862` documents stencil values 0–255 and required custom-depth setting; setter methods at 2092–2100. A stencil-only mask therefore has a bounded label space. A visible-only postprocess method would need explicit scene/custom depth comparison and a boundary tolerance, then its own checks.

## Proposed mechanism — inference

Use a packaged base material with an instance-color parameter. Preserve all opaque geometry and its transforms, freeze state, capture RGB with original materials, replace every visible model's materials with its label material, capture labels, then restore original materials. The normal depth test should resolve overlap in the label pass. Do not capture each target in isolation: that produces an amodal silhouette when other geometry should occlude it.

For the first proof, use explicit no-AA/no-temporal-jitter/no-motion-blur/no-bloom settings, black background, fixed camera intrinsics/resolution, and a linear label render target/readback path. A cooked unlit emissive material with HDR scene-color capture is a candidate; exact byte preservation is still an inference until pixel values are checked. Disable tone mapping and gamma conversion on the label path. The RGB path may use final LDR capture; document both paths so an RGB gamma transform is not accidentally reused for IDs.

Worked example: two opaque boxes overlap at the camera center. Front box ID 1, rear box ID 2, background ID 0. At the central pixel the expected label is 1; ID 2 may appear only outside the front box's silhouette. Moving the front box aside should reveal ID 2 without adding a model-specific branch to the core. Fully hiding the rear box should yield zero pixels with label 2.

This approach is restricted to opaque static surfaces without geometry-changing material effects. Material swapping can change rendering of transparency, masked cutouts, displacement or World Position Offset; those features are outside the proof contract. Sequential capture establishes the same frozen state, not two passes at an identical GPU instant. Future temporal effects need a stronger synchronization design.

## Cooking and failure contract — inference / proposed acceptance

Cook `/glTFRuntime` content (or verify explicit referenced equivalent materials), the project label base material, the entry map and required shader permutations. Shader/material creation remains an editor/cook action; Shipping creates material instances from those cooked assets. Keep test GLBs outside cooked `.pak`/IoStore content and add or replace them only after packaging to demonstrate the runtime extension boundary.

Errors must carry package ID, input path/configuration location and cause. Null asset, null generated mesh, parser errors, missing cooked material, or output-write failure must prevent a required-model batch from reaching success. A later valid batch should remain runnable. Emit machine-readable reports independently of console visibility in Shipping.

## Minimum Challenge checks

1. Package Windows Shipping, close Editor, launch through a supported command-line entry point; create same-size RGB and label PNGs with a manifest identifying the executable/plugin/config/model hashes.
2. Add a second external GLB/package after packaging and reference it from scenario config; run the unchanged executable and obtain nonempty geometry without modifying core source or rebuilding.
3. Check overlap, full occlusion and off-screen fixtures against predicted label pixels; assert only background and declared IDs occur. Use hard interior sample pixels plus a documented edge policy rather than treating antialiased edges as exact ID truth.
4. Check pose/camera/frame index equality across each RGB/label pair and verify material restoration before the next RGB capture. Repeated frozen captures must have stable label pixels under the declared settings.
5. Run a missing/corrupt required GLB case: failed batch with locatable error and no success marker; run a valid batch afterward. Review packaged logs for missing material/shader dependencies even when process exit is zero.

## Project-validated

The pinned plugin and project Editor/Shipping targets compile. Final Shipping acceptance **passes**: external GLB/RGB/mask, zero ray/box pixel mismatches, fully occluded ID 3 at zero, three identical masks across jobs/processes, required/optional load failures, later jobs in the same process, unchanged exe/IoStore hashes and no overwrite. Mixed/overwrite queues exit 2; a successful queue exits 0. See [acceptance with failure history](../validation/runtime-proof.json).

Earlier masks were all background. Three setting/target/actor fixes failed, after which observations showed valid runtime shader map, Unlit flag, ID parameters and material slots. Before-registration labels plus warmup produced nonzero pixels. The final adapter yields across two engine ticks after RGB/material replacement and then captures correct HDR labels. **Project-validated:** this timing change resolves the observed failure. **Inference:** render-state settling is the cause; the exact internal engine path is not isolated. It only establishes synchronization of a frozen static scene, not moving geometry or identical GPU times. All diagnostic source code was removed. The saved material graph was inspected in a data-only Epic-module project. New Editor project DLL loading remains blocked by Event 3077 / error 4551.

Installed UE source additionally explains two boundaries: `Engine/Private/UnrealClient.cpp:129–149` enqueues linear readback and flushes rendering; `Renderer/Private/SceneCaptureRendering.cpp:746–750` already disables postprocessing for scene-color capture. `Engine/Private/Components/SceneCaptureComponent.cpp:823–834` flushes pending world component updates before immediate capture. These inspections have not located the all-background cause.

## Decision

Adopt the material-label adapter for the validated bounded static scope. Keep its settling/session implementation inside the renderer; the coordinator only polls Pending/Succeeded/Failed. Review if animated geometry, displacement, transparency, temporal effects or another engine/GPU invalidate the same pixel gates. Windows failed queues force their own process exit only after synchronous output completion because graceful engine exit discarded the requested code. Installed evidence: `Core/Private/Windows/WindowsPlatformMisc.cpp:1474–1521` distinguishes termination from PostQuitMessage; `Launch/Private/Launch.cpp:146–204` returns the initialization ErrorLevel. This entails skipping final engine cleanup on failed queues. Current module: Decide. Missing: none for this proof. Next action: select a separate dynamics/sequence milestone; do not infer a complete video dataset tool or cross-machine portability.
