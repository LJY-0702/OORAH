> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# ADR-0002: bounded standard-library dynamics worker

Status: Accepted for implementation; physical correctness remains gated by M08–M10. Date: 2026-10-12. Supersedes the Basilisk engine selection in ADR-0001 for this bounded first release; Unreal rendering and Windows deployment remain unchanged.

The pinned Basilisk 2.12.0 Windows wheel cannot import under this machine's enforced Code Integrity policy. A current attempt again produced Event 3077 for `_messagingSupport.pyd`. We will implement BASTION's declared Earth point-mass two-body translation and torque-free rigid-body rotation using classical RK4 in a separately packaged Python standard-library worker. Its producer identity is `bastion-stdlib-worker`; it is never labelled Basilisk and there is no automatic backend fallback.

## Alternatives and consequences

The [source comparison](research-dynamics-deployment.md) considers the same wheel with bundled CPython, a trusted signed Basilisk distribution, a source rebuild and Linux/WSL deployment. Bundling CPython does not resolve the observed native-extension block. No usable signed Basilisk artifact has been established; a local rebuild does not establish a policy-compatible signature. Linux adds a runtime requirement beyond the portable Windows scope. These options are deferred, rather than claimed impossible.

This choice transfers ownership of a small numerical implementation and its verification to BASTION. Keep the original circular-orbit criterion: one full orbit at a 1 s integration step, position error ≤0.01 m against an independent analytic reference. M09 must declare and meet analytic rotation, quaternion and conservation tolerances before acceptance. M10 must emit exactly 300 samples for 10 s at 30 FPS with four physics steps per frame. No threshold is weakened by this deployment decision.

## Evidence and review trigger

**Source-supported:** official CPython embeddable vendoring, Basilisk distribution/RK4 source and Microsoft enforcement-event semantics are recorded with locations in [deployment research](research-dynamics-deployment.md).

**Project-validated:** [Basilisk current block](../validation/basilisk-deployment-block.json); [worker deployment](../validation/dynamics-deployment.json). The bundle starts on this machine after relocation to a path with spaces, with no external Python discovery. It validates scene/model files and exports exact configured t=0 states as `contract_fixture`. No orbit propagation has been implemented or certified at M07.

**Inference:** the bounded implementation can meet the unchanged physics gates and later form part of a portable release. Second-machine execution is unverified. Review this ADR if M08–M10 fail after diagnosis, a required physical capability exceeds the bounded model, or a suitable signed Basilisk distribution becomes available. Policy enforcement stays enabled.
