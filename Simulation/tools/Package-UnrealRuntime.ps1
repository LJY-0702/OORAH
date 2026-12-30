#requires -Version 7.0
[CmdletBinding()]
param(
    [string]$EngineDir = 'C:\Program Files\Epic Games\UE_5.8',
    [string]$ProjectDir = (Join-Path $PSScriptRoot '..\BastionSim'),
    [string]$ArchiveDir = (Join-Path $PSScriptRoot '..\dist\runtime-proof'),
    [switch]$SkipCook
)
$ErrorActionPreference = 'Stop'
$ProjectDir = (Resolve-Path -LiteralPath $ProjectDir).Path
$ArchiveDir = [IO.Path]::GetFullPath($ArchiveDir)
$uat = Join-Path $EngineDir 'Engine\Build\BatchFiles\RunUAT.bat'
$log = Join-Path $ProjectDir 'Saved\Logs\runtime-package.log'
$cookArgument = if ($SkipCook) { '-skipcook' } else { '-cook' }
& $uat BuildCookRun "-project=$ProjectDir\BastionSim.uproject" -noP4 -platform=Win64 `
    -clientconfig=Shipping -build $cookArgument -stage -pak -archive "-archivedirectory=$ArchiveDir" `
    '-map=/Game/Runtime/BastionRuntime' '-CookDir=/glTFRuntime' '-unattended' '-utf8output' `
    '-UbtArgs=-MaxParallelActions=2' 2>&1 | Tee-Object -FilePath $log
if ($LASTEXITCODE -ne 0) { throw "Runtime packaging failed (exit $LASTEXITCODE). Inspect $log" }
$notices = Join-Path $ArchiveDir 'Windows\ThirdPartyNotices'
New-Item -ItemType Directory -Path $notices -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $ProjectDir 'Plugins\glTFRuntime\LICENSE') `
    -Destination (Join-Path $notices 'glTFRuntime-LICENSE.txt') -Force
Write-Host "Runtime package: $ArchiveDir"
