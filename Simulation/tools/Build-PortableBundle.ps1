#requires -Version 7.0
[CmdletBinding()]
param(
    [string]$Output = (Join-Path $PSScriptRoot '..\dist\local-alpha-portable'),
    [string]$VcVars = 'C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\VC\Auxiliary\Build\vcvars64.bat',
    [switch]$OnlineEncoder
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$Output = [IO.Path]::GetFullPath($Output)
if (Test-Path -LiteralPath $Output) { throw "Output already exists: $Output" }
if (-not (Test-Path -LiteralPath $VcVars)) { throw "Compiler environment missing: $VcVars" }
$videoLock = Get-Content (Join-Path $root 'dependencies\ffmpeg.lock.json') -Raw | ConvertFrom-Json
$ffmpegFolder = '.setup-cache\ffmpeg\' + [IO.Path]::GetFileNameWithoutExtension($videoLock.name)
$required = @('dist\runtime-proof\Windows', '.setup-cache\python313-embed', '.setup-cache\schema-validator\installed')
if (-not $OnlineEncoder) { $required += $ffmpegFolder }
foreach ($item in $required) {
    if (-not (Test-Path -LiteralPath (Join-Path $root $item))) { throw "Bundle input missing: $item" }
}
$bundle = Join-Path $Output 'Simulation'
New-Item -ItemType Directory -Path $bundle | Out-Null
$folders = @('adapter', 'assets', 'contracts', 'dynamics', 'replay', 'model-packages', 'environment-packages', 'dependencies', 'scenarios') + $required
foreach ($item in $folders) {
    $destination = Join-Path $bundle $item
    New-Item -ItemType Directory -Path (Split-Path $destination) -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $root $item) -Destination $destination -Recurse
}
New-Item -ItemType Directory -Path (Join-Path $bundle 'docs') | Out-Null
Copy-Item -LiteralPath (Join-Path $root 'docs\SOURCE_CREDITS.md') -Destination (Join-Path $bundle 'docs')
@{
    runtime = 'dist/runtime-proof/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe'
    ffmpeg = (($ffmpegFolder -replace '\\', '/') + '/bin/ffmpeg.exe')
    encoder_first_run_download = [bool]$OnlineEncoder
    vc_runtime_first_run_setup = [bool]$OnlineEncoder
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $bundle 'portable-tools.json') -Encoding utf8NoBOM
$source = Join-Path $root 'launcher\PortableLauncher.cpp'
$build = Join-Path $Output 'build-launcher.cmd'
@"
@echo off
call "$VcVars" >nul
if errorlevel 1 exit /b 2
cl /nologo /std:c++17 /EHsc /MT /O2 "$source" /Fe:"$Output\BastionSim.exe" /Fo:"$Output\PortableLauncher.obj"
"@ | Set-Content -LiteralPath $build -Encoding ascii
& $env:ComSpec /d /c $build
if ($LASTEXITCODE -ne 0) { throw "Launcher compilation failed: $build" }
@'
BASTION local alpha development bundle (not a final redistribution release).
Run from this folder:
  .\BastionSim.exe --scenario .\Simulation\scenarios\rotation-alpha.json --output .\datasets\rotation
Use --help for observer selection and timeout. The output must not already exist.
Unreal, Python, astronomy data, schema validator, Pillow and FFmpeg are bundled.
No Editor, MCP, system Python or PATH configuration is used during generation.
Source credits/notices are inside Simulation. Hipparcos inputs retain ESA's NC restriction.
Visual fidelity and sensor photometry remain approximate. Shadows and RGB AA currently disabled.
M22 moved/offline execution, M23 second-PC validation and M24 release are pending.
FFmpeg source/build/relink compliance bundle remains a release requirement.
'@ | Set-Content -LiteralPath (Join-Path $Output 'README.txt') -Encoding utf8NoBOM
$records = @(Get-ChildItem -LiteralPath $Output -File -Recurse | ForEach-Object {
    @{ path = [IO.Path]::GetRelativePath($Output, $_.FullName); bytes = $_.Length; sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant() }
})
@{ status = 'assembled'; redistribution_ready = $false; files = $records } | ConvertTo-Json -Depth 5 |
    Set-Content -LiteralPath (Join-Path $Output 'bundle-manifest.json') -Encoding utf8NoBOM
Write-Host "Local development bundle: $Output"
