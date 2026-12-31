> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Checkpoint B: independent physical truth (M08–M10)

Date: 2026-10-13. Current module: Decide. Checkpoint B completed. Acceptance criteria below were fixed before running the numerical checks; results are recorded separately.

## Acceptance card

1. Circular orbit: Earth mu 398600441800000 m³/s², radius chosen for an exact 6000 s period, 6000 classical RK4 steps of 1 s. Compare every step with independent trigonometric circular position/velocity; maximum position error and final one-orbit error ≤0.01 m. Check both equatorial and inclined bases.
2. Spherical inertia and principal-axis rotation: 10 s at 1/120 s, known constant body angular rate and nonidentity initial attitude. Compare rotation matrices against independent Rodrigues rotation; angle error ≤1e-8 rad and quaternion norm error ≤1e-12. Include stationary rotation.
3. Full nondiagonal SPD inertia: 60 s at 1/120 s; rotational energy and world angular momentum relative drift ≤1e-8, quaternion norm error ≤1e-12. This conservation check does not establish accuracy for arbitrary initial conditions or high rates.
4. Integrated worker: a complete 10 s/30 FPS sequence has exactly 300 records, indices 0–299, times index/30, four RK4 steps per frame; world IDs and entity sets agree with input for three observers. Repeated and relocated runs match exactly on this runtime. Invalid models, mode, singular gravity and output overwrites must fail without producing success.

## Mechanism and boundary

Translation: dr/dt=v; dv/dt=-mu r/|r|³. Rotation: I domega/dt = -omega × (I omega), and Hamilton active body-to-world quaternion derivative dq/dt = q*[omega_body,0]/2. Full SPD tensors use scaled Cholesky solves; quaternion is normalized after each completed RK4 step, never during its intermediate stages. Intermediate derivatives use the full current angular rate. The world is a fixed Earth-centered inertial approximation labelled GCRF; no EOP, J2, Earth surface, gravity-gradient torque, drag, contacts or perturbations are included.

Object inertia comes from its external model manifest. Observer translation follows the same gravity model. Because scenario v1 has no observer inertia tensor, zero observer spin remains fixed; nonzero spin is explicitly prescribed constant body rate and requires `observer_attitude_constant_body_rate` in the scenario approximation list. It is not an inferred physical inertia measurement. Ideal target-lock camera pointing is a later renderer/camera module; it does not change the observer body truth.

Initial states are preserved exactly at frame zero. The last output is t=299/30 s; no extra 10 s endpoint is emitted. The worker currently holds the validated sequence before exclusive output creation and limits sequences to 36000 frames. A truth export is not a completed rendered dataset. `--initial-state` remains a fixture; `--generate` produces `evidence_kind=simulated` with producer `bastion-stdlib-worker` v0.2.0.

## Run

```powershell
.\Simulation\tools\Build-DynamicsWorker.ps1 -OutputDir .\Simulation\dist\physics-worker
& .\Simulation\dist\physics-worker\Run-Worker.cmd --generate --scenario .\Simulation\dist\physics-worker\contracts\examples\physical-sequence.json --output .\Simulation\dist\physics-worker\worldstate.jsonl
```

The example uses three observers and original cube geometry; it is a physics fixture, not a realistic satellite asset or an Unreal-rendered video. Source credits, exact reference locations and third-party dependency inventory are in [SOURCE_CREDITS.md](../SOURCE_CREDITS.md).

Acceptance command (use fresh output/moved directories):

```powershell
& .\Simulation\.setup-cache\python313-embed\python.exe -B Simulation/tools/verify_dynamics_deployment.py --bundle Simulation/dist/physics-worker --relocated "Simulation/dist/physics worker moved" --report Simulation/docs/validation/physical-worker-deployment.json
& .\Simulation\.setup-cache\python313-embed\python.exe -B Simulation/tools/verify_physical_truth.py --bundle "Simulation/dist/physics worker moved" --original-bundle Simulation/dist/physics-worker --output "Simulation/outputs/physics acceptance" --report Simulation/docs/validation/physical-truth.json
```

## Evidence labels

**Source-supported:** equations/conventions and RK4 source references are recorded in the credits table; those sources do not validate this implementation.

**Inference:** the bounded validated solver can drive the later Unreal adapter; image projection and observation labels require their separate milestones.

**Project-validated:** [physical-truth.json](../validation/physical-truth.json): both circular bases passed with maximum position error 1.046e-6 m; analytic attitude maximum error 4.442e-12 rad; full-tensor energy/momentum drift stayed below 1e-8. Three-observer 300-record actual worker output agrees with analytic motion, repeated and relocated output matches exactly, and six invalid-input cases plus overwrite are rejected. Bundle/source code hashes agree. [physical-worker-deployment.json](../validation/physical-worker-deployment.json) validates isolated relocation and launcher. No new Unreal-rendered sequence is claimed. Missing: GCRF/body/camera-to-Unreal conversion. Next action: M11 coordinate adapter acceptance.
