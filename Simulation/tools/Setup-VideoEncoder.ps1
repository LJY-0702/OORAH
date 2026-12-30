#requires -Version 7.0
param([string]$CacheDir = (Join-Path $PSScriptRoot '..\.setup-cache\ffmpeg'))
$ErrorActionPreference = 'Stop'
$lock = Get-Content (Join-Path $PSScriptRoot '..\dependencies\ffmpeg.lock.json') -Raw | ConvertFrom-Json
$CacheDir = [IO.Path]::GetFullPath($CacheDir)
New-Item -ItemType Directory -Path $CacheDir -Force | Out-Null
$archive = Join-Path $CacheDir $lock.name
if (-not (Test-Path -LiteralPath $archive)) {
    $partial = "$archive.partial"
    Invoke-WebRequest -Uri $lock.url -OutFile $partial
    if ((Get-FileHash -LiteralPath $partial).Hash.ToLowerInvariant() -ne $lock.sha256) { throw "Downloaded FFmpeg hash mismatch at $partial" }
    Move-Item -LiteralPath $partial -Destination $archive
}
if ((Get-FileHash -LiteralPath $archive).Hash.ToLowerInvariant() -ne $lock.sha256) {
    throw "FFmpeg hash mismatch at $archive; obtain the pinned archive again"
}
$folder = Join-Path $CacheDir ([IO.Path]::GetFileNameWithoutExtension($lock.name))
if (-not (Test-Path -LiteralPath (Join-Path $folder 'bin\ffmpeg.exe'))) {
    Expand-Archive -LiteralPath $archive -DestinationPath $CacheDir -Force
}
$ffmpeg = Join-Path $folder 'bin\ffmpeg.exe'
if ((Get-FileHash -LiteralPath $ffmpeg).Hash.ToLowerInvariant() -ne $lock.ffmpeg_exe_sha256) { throw "Pinned FFmpeg executable hash mismatch at $ffmpeg" }
& $ffmpeg -version
if ($LASTEXITCODE -ne 0) { throw 'Pinned FFmpeg did not start' }
Write-Host "Video tools: $folder\bin"
