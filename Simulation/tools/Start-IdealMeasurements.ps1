# Starts the v1 ideal measurement run detached (hidden window), supervised and resumable.
# New run:    -Output must not exist yet.
# Resume:     same -Output after a stop or crash (it has checkpoint.json); same settings required.
# Example (from the BASTION folder):
#   powershell -ExecutionPolicy Bypass -File .\Simulation\tools\Start-IdealMeasurements.ps1 `
#       -Scenario .\Simulation\outputs\population-five-day-autonomous-v5-20261015\scenario.json `
#       -Trajectory .\Simulation\outputs\population-five-day-autonomous-v5-20261015\native\trajectory.bin `
#       -Output .\Simulation\outputs\ideal-v1-1h -DurationSeconds 3600
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Scenario,
    [Parameter(Mandatory)][string]$Trajectory,
    [Parameter(Mandatory)][string]$Output,
    [double]$DurationSeconds = 0,
    [int]$CheckpointSeconds = 3600,
    [int]$MaxRestarts = 20
)
$ErrorActionPreference = 'Stop'
$outputFull = [IO.Path]::GetFullPath($Output)
if ((Test-Path -LiteralPath $outputFull) -and -not (Test-Path -LiteralPath (Join-Path $outputFull 'checkpoint.json'))) {
    throw "Output exists without checkpoint.json; choose a new directory: $outputFull"
}
$supervisor = Join-Path $PSScriptRoot 'Supervise-IdealMeasurements.ps1'
$parent = Split-Path -Path $outputFull -Parent
$leaf = Split-Path -Path $outputFull -Leaf
$arguments = @('-NoProfile', '-File', ('"' + $supervisor + '"'), '-Scenario', ('"' + [IO.Path]::GetFullPath($Scenario) + '"'),
    '-Trajectory', ('"' + [IO.Path]::GetFullPath($Trajectory) + '"'), '-Output', ('"' + $outputFull + '"'),
    '-DurationSeconds', $DurationSeconds.ToString([Globalization.CultureInfo]::InvariantCulture),
    '-CheckpointSeconds', $CheckpointSeconds.ToString(), '-MaxRestarts', $MaxRestarts.ToString())
$process = Start-Process -FilePath (Get-Process -Id $PID).Path -ArgumentList $arguments -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $parent "$leaf.launcher.log") -RedirectStandardError (Join-Path $parent "$leaf.launcher.err.log")
[pscustomobject]@{ supervisor_pid = $process.Id; output = $outputFull; progress = (Join-Path $outputFull 'progress.json');
    log = (Join-Path $parent "$leaf.supervisor.log") } | ConvertTo-Json -Compress
