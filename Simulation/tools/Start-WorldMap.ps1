#requires -Version 7.0
param(
    [string]$Scenario=(Join-Path $PSScriptRoot '..\scenarios\stargaze-gmat-50-10.json'),
    [string]$WorldState='',
    [string]$Run='',
    [int]$DurationSeconds=600,
    [int]$Port=8766
)
$ErrorActionPreference='Stop'
$simulationRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$mapPython=Join-Path $simulationRoot '.setup-cache\python313-embed\python.exe'
if($Run){
    & $mapPython -X utf8 -B (Join-Path $simulationRoot 'tools\serve_world_map.py') --run $Run --port $Port
    if($LASTEXITCODE -ne 0){throw 'World progress server failed'}
    return
}
if(-not $WorldState){
    & (Join-Path $PSScriptRoot 'Setup-Gmat.ps1')
    $mapRun=Join-Path $simulationRoot ('outputs\gmat-map-'+[Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $mapRun | Out-Null
    $mapScenario=Get-Content -LiteralPath $Scenario -Raw | ConvertFrom-Json
    $mapScenario.duration_s=$DurationSeconds;$mapScenario.fps=1
    $mapScenario.scenario_id='gmat-map-'+[Guid]::NewGuid().ToString('N')
    $mapBase=[IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($Scenario))
    foreach($mapPackage in $mapScenario.model_packages){
        $mapPackage.manifest=[IO.Path]::GetRelativePath($mapRun,[IO.Path]::GetFullPath((Join-Path $mapBase $mapPackage.manifest)))
    }
    foreach($mapField in @('earth_manifest','starfield_manifest','moon_manifest')){
        if($mapScenario.environment.PSObject.Properties.Name -contains $mapField){
            $mapScenario.environment.$mapField=[IO.Path]::GetRelativePath($mapRun,[IO.Path]::GetFullPath((Join-Path $mapBase $mapScenario.environment.$mapField)))
        }
    }
    $mapScenarioPath=Join-Path $mapRun 'scenario.json'
    $mapScenario | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $mapScenarioPath -Encoding utf8NoBOM
    $WorldState=Join-Path $mapRun 'worldstate.jsonl'
    & $mapPython -B (Join-Path $simulationRoot 'dynamics\worker.py') --generate --scenario $mapScenarioPath --output $WorldState
    if($LASTEXITCODE -ne 0){throw "GMAT map propagation failed: $mapRun"}
}
Write-Host "Open http://127.0.0.1:$Port ; Ctrl+C stops the local map server."
& $mapPython -B (Join-Path $simulationRoot 'tools\serve_world_map.py') --worldstate $WorldState --port $Port
if($LASTEXITCODE -ne 0){throw 'World map server failed'}
