#requires -Version 7.0
param(
    [string]$Output=(Join-Path $PSScriptRoot ('..\outputs\alpha-suite-'+[Guid]::NewGuid().ToString('N'))),
    [string[]]$Cases=@('rotation-alpha','crossing-alpha','partial-occlusion-alpha','occlusion-reappearance-alpha','fov-return-alpha'),
    [int]$TimeoutSeconds=1800
)
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$videoLock=Get-Content (Join-Path $root 'dependencies/ffmpeg.lock.json') -Raw | ConvertFrom-Json
$encoder=Join-Path $root ('.setup-cache/ffmpeg/'+[IO.Path]::GetFileNameWithoutExtension($videoLock.name)+'/bin/ffmpeg.exe')
$runtime=Join-Path $root 'dist/runtime-proof/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe'
$arguments=@('-B',(Join-Path $root 'adapter/alpha_suite.py'),'--output',$Output,'--runtime',$runtime,'--ffmpeg',$encoder,'--timeout',"$TimeoutSeconds")
foreach($caseName in $Cases){$arguments+=@('--scenario',(Join-Path $root "scenarios/$caseName.json"))}
& (Join-Path $root '.setup-cache/python313-embed/python.exe') @arguments
if($LASTEXITCODE -ne 0){throw 'One or more alpha cases failed; inspect suite.json and the indicated run manifests.'}
