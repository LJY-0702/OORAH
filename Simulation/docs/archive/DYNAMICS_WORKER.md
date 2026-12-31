> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Dynamics worker deployment (M07)

Current module: Decide. Worker v0.2.0 now completes M08–M10 [independent physical truth](PHYSICAL_TRUTH.md); M07 deployment history is retained below. Missing: M11 world-to-render coordinate adapter. Next action: implement and verify that boundary.

The recorded [engine decision](ADR-0002-dynamics-worker.md) selects a separate BASTION standard-library worker after the pinned Basilisk native import was blocked. The worker is independent of Unreal and communicates through the M06 physical contracts. Adding models does not require worker edits.

## Build and run

```powershell
.\Simulation\tools\Build-DynamicsWorker.ps1 -OutputDir .\Simulation\dist\my-worker
& .\Simulation\dist\my-worker\Run-Worker.cmd --probe
& .\Simulation\dist\my-worker\Run-Worker.cmd --initial-state --scenario .\Simulation\dist\my-worker\contracts\examples\scenario.json --output .\Simulation\dist\my-worker\initial-state.json
```

Build requires development PowerShell 7 and may download the pinned archives if absent. The resulting CMD launcher requires no external Python or PowerShell 7. Its CPython 3.13.16 archive and executable hashes are pinned; the executable's Authenticode signature is checked at build time. The clean official archive is extracted rather than copying the development installation with Basilisk packages. Fastjsonschema is vendored from its pinned pure-Python wheel. Python's isolated `._pth` supplies only bundle runtime/vendor locations; worker code locates schemas relative to itself. The package carries Python, validator and model notices plus hashes of its files.

The launcher supports `--probe`, explicit `--initial-state` fixture export, and `--generate` physical JSONL sequence export. See PHYSICAL_TRUTH.md for generation and numerical boundaries. Initial-state export remains `contract_fixture`; propagated output is `simulated`. Neither marks a rendered dataset completed. Both validate declared packages and reject existing output files. Errors contain location/cause/fix and return exit 2.

## Reproduce acceptance

Choose new output directories each time:

```powershell
& .\Simulation\.setup-cache\python313-embed\python.exe -B Simulation/tools/verify_dynamics_deployment.py --bundle Simulation/dist/my-worker --relocated "Simulation/dist/my worker moved" --report Simulation/docs/validation/dynamics-deployment.json
```

Acceptance checks all bundle file hashes, direct and CMD launch after copying to a path with spaces, empty PATH/invalid PYTHONHOME/PYTHONPATH, exact initial object/observer states, missing-model rejection, wrong-contract/argument rejection and unchanged existing output. Runtime execution contains no dependency download step. This does not mean the machine was disconnected from the network or that a second machine was tested.

## Evidence labels

**Source-supported:** [deployment research](research-dynamics-deployment.md); [Python 3.13.16 official archive/hash](https://www.python.org/downloads/release/python-31316/#files); [CPython embeddable package](https://docs.python.org/3.13/using/windows.html#the-embeddable-package).

**Project-validated:** [deployment report](../validation/dynamics-deployment.json) and [current native block](../validation/basilisk-deployment-block.json). This machine can run the isolated worker bundle; Basilisk remains blocked at the recorded import path.

**Project-validated (v0.2.0):** [physical acceptance](../validation/physical-truth.json) and [new deployment acceptance](../validation/physical-worker-deployment.json) complete M08–M10 under their stated conditions.

**Inference:** the selected worker can become part of the complete portable product. M11–M20 renderer/data integration, M21 product packaging and M22–M23 complete offline/second-machine verification remain outstanding.
