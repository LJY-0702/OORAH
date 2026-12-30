#requires -Version 7.0
[CmdletBinding()]
param(
    [switch]$CatalogueDisplay,
    [double]$DurationSeconds=10,
    [string]$Output,
    [string]$RuntimePath=(Join-Path $PSScriptRoot '..\dist\runtime-p3-self-shadow\Windows\BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe')
)
$ErrorActionPreference='Stop'
$profile=if($CatalogueDisplay){'self-shadow-catalogue'}else{'self-shadow'}
$scenario=Join-Path $PSScriptRoot ('..\scenarios\persistent-p3-'+$profile+'.json')
if(-not $Output){$Output=Join-Path $PSScriptRoot ('..\outputs\p3-'+$profile+'-'+[Guid]::NewGuid().ToString('N'))}
if($CatalogueDisplay){Write-Host 'Catalogue display: accurate positions, boosted brightness; training_eligible=false.'}
else{Write-Host 'Solar-relative star brightness; grey Lambert Earthshine and uncalibrated display camera.'}
& (Join-Path $PSScriptRoot 'Start-PersistentWorld.ps1') -Scenario $scenario -RuntimePath $RuntimePath -Output $Output -DurationSeconds $DurationSeconds
