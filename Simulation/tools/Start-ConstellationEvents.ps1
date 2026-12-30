#requires -Version 7.0
param(
    [string]$Scenario=(Join-Path $PSScriptRoot '..\scenarios\stargaze-gmat-50-10.json'),
    [string]$RuntimePath=(Join-Path $PSScriptRoot '..\dist\runtime-image-detector-v2\Windows\BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe'),
    [string]$Output=(Join-Path $PSScriptRoot ('..\outputs\constellation-events-'+[Guid]::NewGuid().ToString('N'))),
    [switch]$Pilot
)
$ErrorActionPreference='Stop'
$simulationRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$eventScenario=Get-Content -LiteralPath $Scenario -Raw | ConvertFrom-Json
if($eventScenario.dynamics.integrator -eq 'GMAT_PrinceDormand78'){
    & (Join-Path $PSScriptRoot 'Setup-Gmat.ps1')
}
$videoLock=Get-Content (Join-Path $simulationRoot 'dependencies\ffmpeg.lock.json') -Raw | ConvertFrom-Json
$ffmpegPath=Join-Path $simulationRoot ('.setup-cache\ffmpeg\'+[IO.Path]::GetFileNameWithoutExtension($videoLock.name)+'\bin\ffmpeg.exe')
$pilotArgument=@();if($Pilot){$pilotArgument=@('--pilot')}
& (Join-Path $simulationRoot '.setup-cache\python313-embed\python.exe') -B (Join-Path $simulationRoot 'adapter\event_world.py') `
    --scenario $Scenario --runtime $RuntimePath --ffmpeg $ffmpegPath --output $Output @pilotArgument
if($LASTEXITCODE -ne 0){throw "Event recording failed; inspect $Output/manifest.json"}
