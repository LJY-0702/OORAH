#requires -Version 7.0
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$lock=Get-Content (Join-Path $root 'dependencies/mask-decoder.lock.json') -Raw | ConvertFrom-Json
$folder=Join-Path $root '.setup-cache/mask-decoder'
New-Item -ItemType Directory -Path $folder -Force | Out-Null
$wheel=Join-Path $folder $lock.filename
if(!(Test-Path -LiteralPath $wheel)){Invoke-WebRequest -Uri $lock.url -OutFile $wheel}
if((Get-FileHash -LiteralPath $wheel -Algorithm SHA256).Hash.ToLowerInvariant() -ne $lock.sha256){throw 'Mask decoder wheel hash mismatch'}
& (Join-Path $root '.setup-cache/python313-embed/python.exe') (Join-Path $root '.setup-cache/pip.pyz') install --no-index --no-deps --upgrade --target (Join-Path $root '.setup-cache/python313-embed/Lib/site-packages') $wheel
if($LASTEXITCODE -ne 0){throw 'Mask decoder installation failed'}
