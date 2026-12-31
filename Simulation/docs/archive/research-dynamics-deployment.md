> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# M07: dynamics worker deployment evidence

Date: 2026-10-12 (Asia/Taipei). Current module: Evidence → Decide.

## Task card

Question: can pinned Basilisk 2.12.0 run as an offline, bundled Windows x64 worker under the current enforced Code Integrity policy? If its native extensions remain blocked, which bounded alternative preserves the declared two-body / torque-free rigid-body RK4 model and original acceptance criteria?

Intended use: inform a recorded ADR and the worker deployment gate. This note does not change the engine or certify numerical dynamics. Scope excludes policy changes, paid certificate acquisition, Docker/WSL installation, and model asset changes. Stop when official distribution/support conditions, local failure evidence, and candidate tradeoffs are explicit.

Existing artifacts: [ADR-0001](ADR-0001-platform-and-runtime.md), [ENVIRONMENT](ENVIRONMENT.md), [NEXT_MILESTONES](NEXT_MILESTONES.md), [DATA_CONTRACTS](DATA_CONTRACTS.md). Resume from these records rather than treating wheel availability as a fresh success claim.

## Source-supported evidence cards

| ID / primary source and exact location | Supported claim | Conditions, limits, unknowns |
|---|---|---|
| E1: [PyPI bsk 2.12.0](https://pypi.org/project/bsk/2.12.0/), `Requires`, `Release files`, Windows wheel SHA-256/provenance | The release supports Python >=3.9,<3.15; publishes `bsk-2.12.0-cp39-abi3-win_amd64.whl`, SHA-256 `4e1d27a830e11a24e6ba5eab49ef63382de135e5fbbadf37ee6ef2a3236615cd`. Windows x64/ABI3 is a distribution compatibility claim. | PyPI publishing attestation verifies artifact provenance; it does not establish Windows Authenticode signing or allowance by this machine's policy. Neither the stable ABI nor a newer Python removes native-extension policy checks. |
| E2: [Basilisk Install](https://avslab.github.io/basilisk/Install.html), `Prebuilt wheel availability`, `Basilisk Support Data` | Windows 10/11 x86_64 wheels are documented. Source builds are available. Large optional support data may download automatically when used. | The site identifies itself as 2.12.0 on inspection; the pinned wheel remains authoritative. A portable offline bundle must include every actually required dependency/data file and prevent first-run downloads. Source rebuilds change binaries but do not document a signing-policy solution. |
| E3: [CPython 3.13 Windows guide](https://docs.python.org/3.13/using/windows.html#the-embeddable-package), §4.4 and §4.4.1 | The embeddable ZIP is designed for another application, isolates the runtime, and supports vendored packages and explicit launchers. Runtime packages should be supplied with the application; regular pip management is unsupported. | Microsoft C Runtime remains an application deployment responsibility. Embedding Python does not waive checks on imported native DLL/PYD files. This describes a supported packaging method, not BASTION's second-machine success. |
| E4: [Microsoft App Control event IDs](https://learn.microsoft.com/en-us/windows/security/application-security/application-control/app-control-for-business/operations/event-id-explanations), `App Control block events for executables, dlls, and drivers`, rows 3077 and 3089 | 3077 records an enforced policy block. 3089 supplies correlated file signature information; ActivityID links the records. | A policy name alone does not prove policy ownership or an administratively available exception. Diagnose the exact process, file, policy and signature instead of inferring a Python installation fault. |
| E5: [Microsoft Smart App Control signing](https://learn.microsoft.com/en-us/windows/apps/develop/smart-app-control/code-signing-for-smart-app-control), `Obtain a code signing certificate from a trusted provider` | Trusted-provider certificates are a documented signing path for Smart App Control. | This source describes Smart App Control specifically; the local policy owner is not independently established. Self-signing, hashing or PyPI attestations are not established substitutes. A suitable signed distribution would still require local execution acceptance. |
| E6: [Basilisk v2.12.0 RK4 source](https://raw.githubusercontent.com/AVSLab/basilisk/v2.12.0/src/simulation/dynamics/_GeneralModuleFiles/svIntegratorRK4.cpp), `getCoefficients`, lines 24–35 | Classical four-stage RK4 uses stages 0,1/2,1/2,1 and weights 1/6,1/3,1/3,1/6. | The coefficient match alone does not establish matching equations, quaternion conventions, timestamps or numerical accuracy. Do not claim a replacement is Basilisk merely because RK4 coefficients agree. |
| E7: [Basilisk spacecraft documentation](https://avslab.github.io/basilisk/Documentation/simulation/dynamics/spacecraft/spacecraft.html), `Executive Summary`, `Spacecraft Parameters Table` | Spacecraft supports translation and rotation; configuration exposes inertial position/velocity, body angular rate and body inertia. Basilisk attitude initial conditions use MRPs. | BASTION declares Hamilton `xyzw` body-to-world quaternions. Any Basilisk adapter must explicitly convert and verify orientation; representation compatibility cannot be assumed. |

## Project-validated evidence

The existing ENVIRONMENT/ADR records identify an import block at `Basilisk/architecture/messaging/_messagingSupport.pyd`, Event 3077, `VerifiedAndReputableDesktop`, policy ID `27555.1000.240208`, on 2026-10-11. This is historical project evidence of the selected package failing in the observed process. This research subtask did not rerun import or inspect new events; the main M07 acceptance must capture the current attempt separately.

M06 validated schema examples and numerical consistency, including a pure-Python fastjsonschema dependency. That does not prove a new bundled worker starts, or that an orbit solver passes.

## Inference: deployment comparison

| Candidate | Decision recommendation | Reason and required evidence |
|---|---|---|
| Same pinned wheel + bundled CPython | Attempt once with explicit paths, hashes and current event capture; retain if successful | Smallest faithful reproduction of the selected engine. Packaging solves dependency isolation, not proven policy compatibility. |
| Signed policy-compatible Basilisk distribution | Defer unless an actual trusted artifact becomes available | Preserves engine but no suitable signed artifact was established by these sources. Source rebuilding or repeated wheel installs without changed evidence are not a demonstrated remedy. |
| BASTION standard-library worker implementing only declared two-body / torque-free RK4 | Adapt-and-test through an explicit ADR if the pinned wheel still fails | Avoids the Basilisk native-extension dependency while preserving the bounded scientific model and file interface. It adds ownership of implementation and verification. It must report its own engine identity and cannot silently fall back or label results Basilisk. |
| Basilisk Linux container / WSL | Defer for initial Windows portable release | PyPI documents Linux container architectures, not a standalone Windows executable. This adds another runtime/deployment requirement and conflicts with the selected first-release portability scope. |

## Bounded decision and acceptance boundary

Recommended next action: record one current pinned-wheel import attempt and its dependency/signature evidence. If the enforced block persists, write an ADR selecting the explicit bounded standard-library worker candidate, then prove its bundled runtime launcher works without external Python/PATH. Do not change the security policy.

Worker startup completes only the M07 deployment gate. Keep the original M08 circular-orbit criterion: 1 s integration step over one orbit, position error <=0.01 m against an independent analytic reference. Keep M09's predeclared quaternion/analytic spherical-inertia rotation tolerances; this note does not invent or relax those numeric thresholds. M10 still requires exactly 300 samples at 30 FPS over 10 s, `t=index/fps`, four physics steps per frame, and reproducibility within declared tolerances. A runtime self-check is not acceptance of these physical claims.

Missing completion criterion: current project evidence of bundled-worker launch plus a recorded engine decision. Current module: Decide. Next action: perform that bounded M07 launch probe; numerical physics acceptance remains M08–M10.

## GMAT source review — 2026-10-14

Current module: Evidence → Decide. Question: can GMAT replace the custom orbit solver through a small persistent step adapter, while retaining Unreal and the existing SI WorldState contract? Stop when the relevant upstream interfaces, release pin, attribution and a bounded local probe are explicit. This section supersedes no human requirement and adds no parallel roadmap.

### Source-supported

| Primary source / exact location | Finding / boundary |
|---|---|
| [NASA R2026a release](https://github.com/nasa/GMAT/releases/tag/R2026a), release commit [08c2a2aae0b5fed077b2e7b4fda992ff54386c60](https://github.com/nasa/GMAT/commit/08c2a2aae0b5fed077b2e7b4fda992ff54386c60) | Published release exists. Pin this release and downloaded artifact hashes; GitHub `main` contains next-release development and is not a reproducible binary selection. |
| [Propagator.hpp](https://github.com/nasa/GMAT/blob/main/src/base/propagator/Propagator.hpp), declarations `Step(Real dt)`, `GetState`, `GetJ2KState`, `GetStepTaken`, `UpdateSpaceObject`; [PropSetup.hpp](https://github.com/nasa/GMAT/blob/main/src/base/propagator/PropSetup.hpp), `AddPropObject` / `PrepareInternals` | Native source exposes persistent propagation/state access. This is interface evidence from the inspected main source, not proof that every method is exported by a particular Python wrapper. |
| Conway / McGreevy, [AAS 20-580, Using the GMAT API](https://www.thinksysinc.com/resources/downloads/GMAT_API.pdf), pp.5–7, Listing 3 | Authors demonstrate initializing once, adding spacecraft to the propagation container, preparing internals, obtaining the integrator and calling `Step(60)`. This is an R2020a example; use the chosen release's shipped API examples to verify compatibility. The article's listing has inconsistent `integrator`/`gator` names, so do not copy it verbatim. |
| [CoordinateConverter.hpp](https://github.com/nasa/GMAT/blob/main/src/base/coordsystem/CoordinateConverter.hpp), `Convert` overloads and `GetLastRotationDotMatrix` | Coordinate conversion takes epoch and both coordinate systems, with position/velocity state conversion. A bare rotation of position is not evidence of correct velocity conversion. Time-dependent frames need the full state conversion. |
| [Apache-2.0 license at release commit](https://github.com/nasa/GMAT/blob/08c2a2aae0b5fed077b2e7b4fda992ff54386c60/License.txt), §4(a–d); source copyright headers | Redistribution requires the license, retained relevant notices, modified-file notices when modified, and applicable NOTICE contents. Credit NASA GSFC / GMAT contributors and file-specific Thinking Systems notices. Preserve separate third-party licenses in any bundled release. |

### Inference: smallest adoption

Use an isolated GMAT orbit worker, not a reimplementation of its C++ integrator and not a wholesale replacement of Unreal. Initialize the 50 observers and 10 targets once; advance all objects to a common requested time; read positions/velocities; convert and return the existing WorldState. Keep camera, rendering, masks, event recorder and attitude implementation separate until corresponding GMAT attitude capabilities are demonstrated.

Explicit boundaries: GMAT Cartesian states use km / km/s at the integration boundary; convert both by 1000 to SI. Configure an Earth-centered ICRF output and verify it against the declared GCRF realization; do not silently relabel EarthMJ2000Eq/J2000 as GCRF. Use GMAT time conversion from the declared UTC epoch to its internal time scale, not Unix seconds as A1Mjd. Check the achieved epoch/step, because adaptive internal integration does not by itself guarantee the requested frame boundary. Start with the same Earth point-mass force model/constants as the current reference before adding J2, drag, SRP or third bodies.

Acceptance probe: official pinned release starts under this Windows policy; one circular and one eccentric object step through 300 requested times without reinitialization; units, coordinate frame, UTC epoch, achieved times and independent analytic errors are recorded. Only after this passes should a shared 60-object worker become the selected production backend. Console/report export can supply an independent orbit reference, but whole-mission precomputation is not the user's final persistent-world requirement.

### Project-validated / unknown

The current credit ledger C01 already cites GMAT PointMassForce at commit c9b78bd1c8499845cb78fde315e1f761b6b06f1c as an equation reference only. This source review did not execute GMAT or import its API; do not change that identity claim. The current shell could not resolve GitHub hosts, and release-pinned header pages were not readable through the web fetcher; accessible main headers and the release commit/license are the bounded source evidence. Local binary policy acceptance, Python ABI compatibility, chosen release's exports, frame accuracy and 60-object performance remain unknown until the probe. Current module: Decide; missing completion criterion: pinned local step probe; recommended next action: run the release's shipped propagation example once and record its actual engine/version/hash.
