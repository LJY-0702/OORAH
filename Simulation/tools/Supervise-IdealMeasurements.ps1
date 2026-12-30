# Runs run_ideal_measurements.py until its manifest says completed.
# If the python process exits without completing (crash, reboot, killed), it is started again with --resume
# from checkpoint.json, up to -MaxRestarts times. Normally started by Start-IdealMeasurements.ps1 (hidden).
# Logs: <output>.supervisor.log (attempts, exit codes), <output>.stdout.log / <output>.stderr.log (python output).
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Scenario,
    [Parameter(Mandatory)][string]$Trajectory,
    [Parameter(Mandatory)][string]$Output,
    [double]$DurationSeconds = 0,
    [int]$CheckpointSeconds = 3600,
    [int]$MaxRestarts = 20,
    [int]$RetrySeconds = 30
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$python = Join-Path $root '.setup-cache\python313-embed\python.exe'
$runner = Join-Path $PSScriptRoot 'run_ideal_measurements.py'
$outputFull = [IO.Path]::GetFullPath($Output)
$parent = Split-Path -Path $outputFull -Parent
$leaf = Split-Path -Path $outputFull -Leaf
$log = Join-Path $parent "$leaf.supervisor.log"
$pyOut = Join-Path $parent "$leaf.stdout.log"
$pyErr = Join-Path $parent "$leaf.stderr.log"
$manifest = Join-Path $outputFull 'manifest.json'
$checkpoint = Join-Path $outputFull 'checkpoint.json'
foreach ($input in @($python, $runner, $Scenario, $Trajectory)) {
    if (-not (Test-Path -LiteralPath $input)) { throw "Missing: $input" }
}
function Write-SupervisorLog([string]$message) {
    Add-Content -LiteralPath $log -Value ("{0} {1}" -f (Get-Date).ToString('s'), $message) -Encoding utf8
}
for ($attempt = 0; $attempt -le $MaxRestarts; $attempt++) {
    $resume = Test-Path -LiteralPath $checkpoint
    $arguments = @('-X', 'utf8', '-B', ('"' + $runner + '"'), '--scenario', ('"' + $Scenario + '"'),
        '--trajectory', ('"' + $Trajectory + '"'), '--output', ('"' + $outputFull + '"'),
        '--checkpoint-seconds', $CheckpointSeconds.ToString())
    if ($DurationSeconds -gt 0) { $arguments += @('--duration', $DurationSeconds.ToString([Globalization.CultureInfo]::InvariantCulture)) }
    if ($resume) { $arguments += '--resume' }
    Write-SupervisorLog "attempt $attempt resume=$resume"
    $process = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $root -WindowStyle Hidden -PassThru -Wait `
        -RedirectStandardOutput $pyOut -RedirectStandardError $pyErr
    $code = $process.ExitCode
    if (Test-Path -LiteralPath $manifest) {
        if ((Get-Content -LiteralPath $manifest -Raw | ConvertFrom-Json).status -eq 'completed') {
            Write-SupervisorLog "completed on attempt $attempt"
            exit 0
        }
    }
    Write-SupervisorLog "attempt $attempt exited with code $code without a completed manifest; retry in $RetrySeconds s"
    Start-Sleep -Seconds $RetrySeconds
}
Write-SupervisorLog "stopped after $MaxRestarts restarts; inspect $pyErr"
exit 1
