#requires -Version 7.0
$ErrorActionPreference='Stop'
$lock=Get-Content (Join-Path $PSScriptRoot '..\dependencies\schema-validator.lock.json') -Raw | ConvertFrom-Json
$cache=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\.setup-cache\schema-validator'))
New-Item -ItemType Directory -Path $cache -Force | Out-Null
$archive=Join-Path $cache $lock.filename
if(-not (Test-Path -LiteralPath $archive)){Invoke-WebRequest -Uri $lock.url -OutFile $archive}
if((Get-FileHash -LiteralPath $archive).Hash.ToLowerInvariant() -ne $lock.sha256){throw 'Contract validator wheel hash mismatch'}
$installed=Join-Path $cache 'installed'
if(-not (Test-Path -LiteralPath (Join-Path $installed 'fastjsonschema/__init__.py'))){
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($archive,$installed)
}
Write-Host "Pinned schema validator $($lock.version) available at $installed"
