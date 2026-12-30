#requires -Version 7.0
param(
    [string]$Scenario=(Join-Path $PSScriptRoot '..\scenarios\physical-render-demo.json'),
    [string[]]$Observer=@(),
    [string]$Output=(Join-Path $PSScriptRoot ('..\outputs\physical-'+[Guid]::NewGuid().ToString('N'))),
    [int]$TimeoutSeconds=900
)
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$videoLock=Get-Content (Join-Path $root 'dependencies\ffmpeg.lock.json') -Raw | ConvertFrom-Json
$ffmpeg=Join-Path $root ('.setup-cache\ffmpeg\'+[IO.Path]::GetFileNameWithoutExtension($videoLock.name)+'\bin\ffmpeg.exe')
$runtime=Join-Path $root 'dist\runtime-proof\Windows\BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe'
$arguments=@('-B',(Join-Path $root 'adapter\physical_replay.py'),'--scenario',$Scenario,'--runtime',$runtime,'--ffmpeg',$ffmpeg,'--output',$Output,'--timeout',"$TimeoutSeconds")
foreach($selectedObserver in $Observer){$arguments+=@('--observer',$selectedObserver)}
& (Join-Path $root '.setup-cache\python313-embed\python.exe') @arguments
if($LASTEXITCODE -ne 0){throw 'Physical generation failed; inspect its indicated location and manifest.'}
