#requires -Version 7.0
[CmdletBinding()]
param(
    [string]$EngineDir = 'C:\Program Files\Epic Games\UE_5.8',
    [string]$ProjectDir = (Join-Path $PSScriptRoot '..\BastionSim'),
    [int]$MaxParallelActions = 2
)

$ErrorActionPreference = 'Stop'
$ProjectDir = (Resolve-Path -LiteralPath $ProjectDir).Path
$build = Join-Path $EngineDir 'Engine\Build\BatchFiles\Build.bat'
$project = Join-Path $ProjectDir 'BastionSim.uproject'
$logDir = Join-Path $ProjectDir 'Saved\Logs'
if (-not (Test-Path -LiteralPath $build)) { throw "UE build script missing: $build. Set -EngineDir to the installed UE 5.8.3 folder." }
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
& $build 'BastionSimEditor' 'Win64' 'Development' "-Project=$project" '-WaitMutex' '-NoHotReloadFromIDE' `
    "-MaxParallelActions=$MaxParallelActions" `
    2>&1 | Tee-Object -FilePath (Join-Path $logDir 'phase1-build.log')
if ($LASTEXITCODE -ne 0) { throw "BastionSimEditor build failed (exit $LASTEXITCODE). Inspect Saved/Logs/phase1-build.log." }
