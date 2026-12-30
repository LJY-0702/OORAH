#requires -Version 7.0
param(
    [string]$Scenario=(Join-Path $PSScriptRoot '..\scenarios\persistent-m2x-demo.json'),
    [string]$RuntimePath=(Join-Path $PSScriptRoot '..\dist\runtime-persistent-solar-v3\Windows\BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe'),
    [string]$Output=(Join-Path $PSScriptRoot ('..\outputs\persistent-solar-'+[Guid]::NewGuid().ToString('N'))),
    [string]$Observer='observer-1',
    [double]$DurationSeconds=10,
    [int]$TimeoutSeconds=900,
    [switch]$AllowEmptyStart
)
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$videoLock=Get-Content (Join-Path $root 'dependencies\ffmpeg.lock.json') -Raw | ConvertFrom-Json
$ffmpeg=Join-Path $root ('.setup-cache\ffmpeg\'+[IO.Path]::GetFileNameWithoutExtension($videoLock.name)+'\bin\ffmpeg.exe')
if(-not(Test-Path -LiteralPath $RuntimePath)){throw "Persistent runtime missing: $RuntimePath. Package the current branch into dist/runtime-persistent-solar-v3 first; old M2X runtime cannot consume this protocol."}
$startupArgument=@()
if($AllowEmptyStart){$startupArgument=@('--allow-empty-start')}
& (Join-Path $root '.setup-cache\python313-embed\python.exe') -B (Join-Path $root 'adapter\live_world.py') `
    --scenario $Scenario --runtime $RuntimePath --ffmpeg $ffmpeg --output $Output --observer $Observer `
    --duration $DurationSeconds --timeout $TimeoutSeconds @startupArgument
if($LASTEXITCODE -ne 0){throw "Persistent world failed; inspect $Output/manifest.json and rendered/$Observer/native-session.json"}
