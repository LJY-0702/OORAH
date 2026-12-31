> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# ADR-0001: Windows-first packaged simulation runtime

- Status: Accepted with the dynamics engine selection superseded by [ADR-0002](ADR-0002-dynamics-worker.md) after M07; the original decision below is retained as history.
- Date: 2026-10-11
- Decision owner: BASTION project

## Context

The generator must create time-continuous satellite observation videos and ground truth, be movable between Windows machines, and run offline without asking users to install development tools. Development may use the Unreal Editor and Unreal MCP, but a release run must not depend on either. The earlier research notes listed Unity Perception and BlenderProc as renderer candidates; the implementation plan selected Unreal Engine for rendering and Basilisk for dynamics.

## Decision

1. Target Windows x64 first. Use Unreal Engine 5.8 for the renderer, Basilisk (`bsk==2.12.0`) for sampled dynamics, and an attached Python runtime for the DynamicsWorker.
2. Load static, opaque, PBR GLB model packages at runtime. Model packages contain a versioned manifest, asset, transform into the canonical body frame, physical properties, provenance, and license. Packages cannot execute code.
3. Keep world truth and rendering separate. Generate truth first, then replay it through the renderer using versioned files. Keep truth in meters and use a local rendering origin before conversion to Unreal centimeters.
4. Ship the required runtime dependencies in the Windows release. Docker is not a first-release runtime requirement. Reconsider the deployment target only if a recorded feasibility failure cannot be fixed within the selected Windows design.
5. Develop and validate through branches and pull requests in the single BASTION repository. Keep generated datasets, packaged releases, caches, and local editor settings out of Git. Track large source assets with Git LFS.

## Evidence and status

### Source-supported

- Epic documents packaging Unreal projects as distributable applications: [Packaging Your Project](https://dev.epicgames.com/documentation/en-us/unreal-engine/packaging-your-project).
- Epic documents Unreal MCP setup and its experimental/editor-only constraints: [Unreal MCP in Unreal Editor, version 5.8](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor?application_version=5.8).
- Basilisk 2.12.0 publishes a versioned release and Windows wheels: [release](https://github.com/AVSLab/basilisk/releases/tag/v2.12.0), [PyPI files](https://pypi.org/project/bsk/2.12.0/#files).
- The selected GLB loader documents runtime loading and packaging considerations: [glTFRuntime](https://github.com/rdeioris/glTFRuntime), [packaging notes](https://github.com/rdeioris/glTFRuntime-docs#notes-when-packaging-a-game).

### Inference

- A Windows package carrying Python, Basilisk, FFmpeg, and Unreal runtime dependencies should reduce setup differences across machines. The complete combination is not proven by the cited sources; Stage 2 and Stage 5 must test it.
- Runtime GLB loading and the instance-mask implementation are feasibility risks. An Editor preview does not satisfy the Shipping-build gate.
- Omitting Docker from the first-release runtime avoids requiring a separate container engine on the recipient machine. This is a deployment choice, not a performance claim.

### Project-validated

- Windows Code Integrity Event 3077 blocked the locally installed Basilisk 2.12.0 extension `_messagingSupport.pyd` under enforced policy `VerifiedAndReputableDesktop` (policy ID `27555.1000.240208`). This confirms the current Basilisk Python path does not run on this machine with the observed policy.
- UE 5.8.3 is installed. Earlier Editor/MCP persistence passed; the pinned glTFRuntime Editor and Shipping targets compile. The bounded static Shipping GLB/RGB/visible-mask gate now passes, including independent pixel visibility, repeated masks, required/optional failure handling, unchanged binaries and correct exits. Earlier all-background capture was resolved by yielding across engine ticks after material replacement; graceful Windows exit status was resolved after final output writes. New Editor DLL loading remains separately blocked by Code Integrity Event 3077 / error 4551. See RUNTIME_PROOF.md and validation/runtime-proof.json. GitHub origin is configured; development is recorded on codex/phase-1-foundation.

## Consequences

- The first engineering gate is a Windows Shipping build that loads a GLB added after packaging and produces correct visible-instance masks.
- The offline and cross-machine claims remain unverified until a release package runs without network access on a second compatible Windows machine.
- RGB rendering may vary by GPU. World truth, timestamps, IDs, data structure, and defined geometry tolerances must remain stable.
- The first release excludes constellation scheduling, tracking-model training, cross-observer association, RF propagation, GNSS error, and high-fidelity Earth orientation.

## Review trigger

Revisit this decision only after a documented Windows feasibility failure, a required capability outside this scope, or measured release results that violate the migration or runtime criteria.

The first review trigger is now met for the Basilisk runtime. UE 5.8 installation and the minimal project build are complete. The bounded static packaged renderer proof now passes under the current policy. Next compare a policy-compatible Basilisk distribution or a standard-library dynamics implementation against the planned truth tolerances. Any alternative remains an inference until the same acceptance scenarios and tolerances are project-validated. Do not alter or disable the Windows code-integrity policy as a workaround.
