> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# M03–M05: labelled development sample

Updated: 2026-10-14. Current module: Decide. This document's M03–M05 camera/object conventions describe the historical proof sample; current physical output uses [DATA_CONTRACTS.md](DATA_CONTRACTS.md) and [TRAINING_DATA_SPEC.md](TRAINING_DATA_SPEC.md).
Missing: T1 training adapter, optional camera-relative model pose and export consistency tests. Next action: current first-frame and hole/empty fixtures; do not reinterpret proof-local axes as GCRF.

## One command and visible outputs

With the existing development Python, Shipping package and pinned encoder installed:

```powershell
.\Simulation\tools\Replay-Sequence.ps1
```

This generates PNG, visible-instance mask, truth JSONL, annotations JSONL, MP4 and a root manifest in a new UUID directory. The first encoder installation is documented in [VIDEO_EXPORT.md](VIDEO_EXPORT.md). No manual per-frame commands or Unreal rebuild are needed. This is M04's development interface; the portable `BastionSim.exe` entry remains M21.

M05's original-cube sample shows a moving foreground object revealing another object while a different object becomes fully hidden. Samples are explicitly supplied at 0, 0.5 and 1 seconds; the video is 2 FPS/1.5 seconds. It is a watchable development checkpoint, not orbital simulation. Generated sample folders remain outside Git; the committed fixture, command, module and evidence reproduce them.

## Annotation contract

Each `annotations.jsonl` row has schema version, frame index, timestamp, camera data and every declared object. Root manifest records the file and SHA-256. Objects keep stable instance IDs, model ID when loaded, loaded flag, visible pixel count and visible box.

Boxes are pixel-edge coordinates `[xmin,ymin,xmax,ymax)`, top-left origin, obtained from actual visible mask pixels. Zero visibility produces null rather than a fabricated box. Missing optional models have `loaded=false`, count zero and null box; per-frame load errors remain available.

Camera data contains row-major K and `T_camera_from_world_m`, applied to column vectors. World is currently **proof-local X-forward/Y-right/Z-up in meters**. Camera is CV X-right/Y-down/Z-forward. Pixel centers are `(x+0.5,y+0.5)`; the principal point is `(width/2,height/2)`. Square-pixel focal length is `width/(2*tan(horizontal_fov/2))`.

For `q=T_camera_from_world_m*[x,y,z,1]`, a point with positive q.z projects as `u=fx*q.x/q.z+cx`, `v=fy*q.y/q.z+cy`. This formula describes geometric projection; clipping and visibility are represented by the actual mask, not inferred from object centers.

Each object also has `T_world_from_object_m`, `T_camera_from_object_m` and camera-relative center position. The object frame is the renderer actor frame after glTFRuntime asset-coordinate conversion. It is not yet the original plan's canonical body frame or GCRF; M06/M11 establish those contracts and conversion. Rotation input remains the current pitch/yaw/roll degrees, not a silently substituted quaternion.

## Evidence labels

**Source-supported:** installed UE 5.8.3 `Engine/Source/Runtime/Core/Public/Math/RotationTranslationMatrix.h:66–90` defines pitch/yaw/roll basis rows. `Renderer/Private/SceneCaptureRendering.cpp:600–610,1194–1209` defines horizontal FOV and aspect projection. The adapter uses those fields without overscan or custom projection. These are exact installed-source locations, not claims about other engine versions.

**Inference:** the exported matrix/K reconstruct the current frozen pinhole geometry. Sensor distortion/noise, canonical body frames, Earth-scale precision and moving observer contracts remain future work.

**Project-validated:** [frame-annotations.json](../validation/frame-annotations.json) records the three actual boxes and invisible nulls, checked with an independent PNG decoder. A second Shipping replay translates the camera to `[7,8,9]` and rotates yaw +90°, transforming object states accordingly: all masks and boxes remain identical, camera-relative centers differ by at most `2.23e-16 m`. Analytic pitch/yaw/roll sign checks also pass. Integrated replay still produces a verified MP4. No Unreal source or executable changed.

Malformed PNG, invalid palette, dimension disagreement or histogram disagreement prevents root success. Per-frame masks remain the source for boxes; no amodal/hidden-object boxes are invented. Full independent scene/physics schema validation and production workloads are outside this milestone.

## Current physical labels and planned paper-inspired exports

**Project-validated:** P2 `annotations.jsonl` has `bastion.observation`, GCRF world state, `inputs` versus `truth`, observer/camera, target identity/mask mapping and time; see [persistent-world.json](../validation/persistent-world.json). Raw PNG uint8 R stores label; G=B=0, background0. Image display may look black at label1; equality comparison yields valid binary mask.

**Inference / planned:** [four-paper review](DATASET_METHODS_REVIEW.md) motivates separate visible mask box and optional complete-model projected box. SPEED-UE-Cube author's STL-projection box is not the same quantity as BASTION visible box. Image classifier class label, COCO annotation ID, local mask value, model ID and cross-frame track identity remain distinct.

Optional pose is `T_camera_from_body=T_camera_from_world*T_world_from_body`; export additionally maps canonical COM body to external model origin/axes. SPEED+ / SPEED-UE scalar-first quaternion direction follows each official projection implementation; BOP uses model-to-CV-camera R and mm t. A reorder without origin/frame transformation is insufficient. These optional export fields have not been added to strict v1 schema.

Keypoints are defined on versioned known model geometry, with their own projection/visibility rules; unknown targets cannot assume the fixed Tango/CubeSat landmarks. Mask is visible geometry only; fully dark RGB may still have nonzero mask, and zero mask does not establish nonexistence. Photometric quality and exposure blur require new declared policies, not rewriting existing GT.
