#requires -Version 7.0
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$python=Join-Path $root '.setup-cache\python313-embed\python.exe'
& $python -c "import importlib.metadata as m; assert m.version('numpy') == '2.4.6', 'Asset rebuilding requires development NumPy 2.4.6'"
if($LASTEXITCODE -ne 0){throw 'Asset rebuilding requires NumPy 2.4.6 in the development Python cache. Ordinary generation uses committed packages and does not need NumPy or DracoPy.'}
$cache=Join-Path $root '.setup-cache\environment-assets'
New-Item -ItemType Directory -Path $cache -Force | Out-Null
$lock=Get-Content (Join-Path $root 'dependencies\environment-assets.lock.json') -Raw | ConvertFrom-Json
foreach($item in $lock){
    $file=Join-Path $cache $item.name
    if(-not(Test-Path -LiteralPath $file)){
        $partial="$file.partial"
        Invoke-WebRequest -Uri $item.url -OutFile $partial
        if((Get-FileHash -LiteralPath $partial).Hash.ToLowerInvariant() -ne $item.sha256){throw "Source hash mismatch: $($item.name)"}
        Move-Item -LiteralPath $partial -Destination $file
    }
    if((Get-FileHash -LiteralPath $file).Hash.ToLowerInvariant() -ne $item.sha256){throw "Source hash mismatch: $($item.name)"}
}
$decoder=Get-Content (Join-Path $root 'dependencies\dracopy.lock.json') -Raw | ConvertFrom-Json
$decoderFolder=Join-Path $root '.setup-cache\dracopy'
New-Item -ItemType Directory -Path $decoderFolder -Force | Out-Null
$decoderArchive=Join-Path $decoderFolder $decoder.name
if(-not(Test-Path -LiteralPath $decoderArchive)){Invoke-WebRequest $decoder.url -OutFile $decoderArchive}
if((Get-FileHash -LiteralPath $decoderArchive).Hash.ToLowerInvariant() -ne $decoder.sha256){throw 'DracoPy hash mismatch'}
$decoderInstalled=Join-Path $decoderFolder 'installed'
if(-not(Test-Path -LiteralPath $decoderInstalled)){Add-Type -AssemblyName System.IO.Compression.FileSystem;[IO.Compression.ZipFile]::ExtractToDirectory($decoderArchive,$decoderInstalled)}
& $python -B (Join-Path $root 'assets\build_packages.py')
if($LASTEXITCODE -ne 0){throw 'Asset conversion failed'}
