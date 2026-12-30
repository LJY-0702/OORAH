#requires -Version 7.0
# Project-local development setup; release bundling remains a separate milestone.
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$lock=Get-Content (Join-Path $root 'dependencies/astronomy.lock.json') -Raw | ConvertFrom-Json
$cache=Join-Path $root '.setup-cache/astronomy-wheels'
New-Item -ItemType Directory -Path $cache -Force | Out-Null
$wheelPaths=@()
foreach($item in $lock.wheels){
    $path=Join-Path $cache $item.filename
    if(!(Test-Path -LiteralPath $path)){Invoke-WebRequest -Uri $item.url -OutFile $path}
    if((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() -ne $item.sha256){throw "Astronomy wheel hash mismatch: $path"}
    $wheelPaths+=$path
}
$python=Join-Path $root '.setup-cache/python313-embed/python.exe'
& $python (Join-Path $root '.setup-cache/pip.pyz') install --no-index --no-deps --upgrade --target (Join-Path $root '.setup-cache/python313-embed/Lib/site-packages') @wheelPaths
if($LASTEXITCODE -ne 0){throw 'Astronomy setup failed'}
& $python -B (Join-Path $PSScriptRoot 'preserve_astronomy_notices.py')
if($LASTEXITCODE -ne 0){throw 'Astronomy notices failed'}
