#requires -Version 7.0
param([string]$OutputDir = (Join-Path $PSScriptRoot '..\dist\dynamics-worker'))
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
if (Test-Path -LiteralPath $OutputDir) { throw "Output already exists: $OutputDir. Choose a new directory." }
$lock = Get-Content (Join-Path $root 'dependencies\python-runtime.lock.json') -Raw | ConvertFrom-Json
$archive = Join-Path $root ('.setup-cache\' + $lock.name)
if (-not (Test-Path -LiteralPath $archive)) {
    $partial = "$archive.partial"
    Invoke-WebRequest -Uri $lock.url -OutFile $partial
    if ((Get-FileHash -LiteralPath $partial).Hash.ToLowerInvariant() -ne $lock.sha256) { throw 'Python archive hash mismatch' }
    Move-Item -LiteralPath $partial -Destination $archive
}
if ((Get-FileHash -LiteralPath $archive).Hash.ToLowerInvariant() -ne $lock.sha256) { throw 'Python archive hash mismatch' }
$schemaLock = Get-Content (Join-Path $root 'dependencies\schema-validator.lock.json') -Raw | ConvertFrom-Json
& (Join-Path $PSScriptRoot 'Setup-ContractValidator.ps1')
$schemaArchive = Join-Path $root ('.setup-cache\schema-validator\' + $schemaLock.filename)
New-Item -ItemType Directory -Path $OutputDir | Out-Null
Expand-Archive -LiteralPath $archive -DestinationPath (Join-Path $OutputDir 'runtime')
[IO.Compression.ZipFile]::ExtractToDirectory($schemaArchive, (Join-Path $OutputDir 'vendor'))
$python = Join-Path $OutputDir 'runtime\python.exe'
if ((Get-FileHash -LiteralPath $python).Hash.ToLowerInvariant() -ne $lock.python_exe_sha256) { throw 'Python executable hash mismatch' }
$signature = Get-AuthenticodeSignature -LiteralPath $python
if ($signature.Status -ne 'Valid') { throw 'Python executable signature is not valid' }
# ._pth isolates imports from system Python, PATH, user packages and registry.
Set-Content -LiteralPath (Join-Path $OutputDir 'runtime\python313._pth') -Value "python313.zip`n.`n../vendor`n" -Encoding ascii
New-Item -ItemType Directory -Path (Join-Path $OutputDir 'contracts'),(Join-Path $OutputDir 'dynamics') | Out-Null
Copy-Item -LiteralPath (Join-Path $root 'contracts\validate.py') -Destination (Join-Path $OutputDir 'contracts')
Copy-Item -LiteralPath (Join-Path $root 'contracts\schemas') -Destination (Join-Path $OutputDir 'contracts') -Recurse
Copy-Item -LiteralPath (Join-Path $root 'contracts\examples') -Destination (Join-Path $OutputDir 'contracts') -Recurse
New-Item -ItemType Directory -Path (Join-Path $OutputDir 'model-packages') | Out-Null
Copy-Item -LiteralPath (Join-Path $root 'model-packages\contract-cube') -Destination (Join-Path $OutputDir 'model-packages') -Recurse
Get-ChildItem -LiteralPath (Join-Path $root 'dynamics') -Filter '*.py' -File | Copy-Item -Destination (Join-Path $OutputDir 'dynamics')
Copy-Item -LiteralPath (Join-Path $root 'dynamics\Run-Worker.cmd') -Destination $OutputDir
New-Item -ItemType Directory -Path (Join-Path $OutputDir 'licenses') | Out-Null
Copy-Item -LiteralPath (Join-Path $root 'dependencies\SchemaValidator-LICENSE.txt') -Destination (Join-Path $OutputDir 'licenses')
Copy-Item -LiteralPath (Join-Path $root 'docs\SOURCE_CREDITS.md') -Destination (Join-Path $OutputDir 'licenses')
Copy-Item -LiteralPath (Join-Path $OutputDir 'runtime\LICENSE.txt') -Destination (Join-Path $OutputDir 'licenses\Python-LICENSE.txt')
$files = @(Get-ChildItem -LiteralPath $OutputDir -File -Recurse | Sort-Object FullName | ForEach-Object {
    [ordered]@{ path = [IO.Path]::GetRelativePath($OutputDir,$_.FullName).Replace('\','/'); sha256 = (Get-FileHash -LiteralPath $_.FullName).Hash.ToLowerInvariant() }
})
[ordered]@{ bundle_version = 1; worker_version = '0.2.0'; python = $lock; schema_validator = $schemaLock;
    scope = 'Independent two-body/torque-free physical truth; renderer integration pending'; files = $files } |
    ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $OutputDir 'bundle-manifest.json') -Encoding utf8
& $python -B (Join-Path $OutputDir 'dynamics\worker.py') --probe
if ($LASTEXITCODE -ne 0) { throw 'Worker probe failed; keep bundle for diagnosis' }
Write-Host "Worker bundle: $OutputDir"
