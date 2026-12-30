#requires -Version 7.0
param(
    [string]$Scene = (Join-Path $PSScriptRoot '..\scenarios\proof-occlusion.json'),
    [string]$Samples = (Join-Path $PSScriptRoot '..\scenarios\proof-sequence.jsonl'),
    [string]$Output = (Join-Path $PSScriptRoot ('..\outputs\sequence-' + [guid]::NewGuid().ToString())),
    [string]$Runtime = (Join-Path $PSScriptRoot '..\dist\runtime-proof\Windows\BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe'),
    [string]$PythonExe = (Join-Path $PSScriptRoot '..\.setup-cache\python313-embed\python.exe'),
    [int]$TimeoutSeconds = 180,
    [string]$FFmpeg = '',
    [double]$Fps = 0,
    [switch]$FramesOnly
)
$ErrorActionPreference = 'Stop'
$arguments = @((Join-Path $PSScriptRoot '..\replay\sequence.py'), '--scene', $Scene, '--samples', $Samples,
    '--runtime', $Runtime, '--output', $Output, '--timeout', $TimeoutSeconds)
if (-not $FramesOnly) {
    $lock = Get-Content (Join-Path $PSScriptRoot '..\dependencies\ffmpeg.lock.json') -Raw | ConvertFrom-Json
    $encoderFolder = Join-Path $PSScriptRoot ('..\.setup-cache\ffmpeg\' + [IO.Path]::GetFileNameWithoutExtension($lock.name) + '\bin')
    if (-not $FFmpeg) { $FFmpeg = Join-Path $encoderFolder 'ffmpeg.exe' }
    $arguments += @('--ffmpeg', $FFmpeg)
    if ($Fps -ne 0) { $arguments += @('--fps', $Fps) }
}
& $PythonExe @arguments
if ($LASTEXITCODE -ne 0) { throw "Sequence replay failed (exit $LASTEXITCODE); inspect the reported location and output manifest" }
