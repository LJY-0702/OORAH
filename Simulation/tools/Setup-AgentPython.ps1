# Builds Simulation\.setup-cache\agent-python: a small Python that sandboxed agents in any
# worktree can read, with the packages the pure verification tier needs (requirements-ci.txt).
# Needs the main checkout's python313-embed. Refuses to overwrite an existing environment.
$ErrorActionPreference = 'Stop'
$cache = Join-Path (Split-Path $PSScriptRoot -Parent) '.setup-cache'
$source = Join-Path $cache 'python313-embed'
$target = Join-Path $cache 'agent-python'
$requirements = Join-Path (Split-Path $PSScriptRoot -Parent) 'requirements-ci.txt'

if (Test-Path -LiteralPath $target) { throw "Already exists: $target (retire it with trash.py first)" }
if (-not (Test-Path -LiteralPath "$source\python.exe")) { throw "Missing base Python: $source" }

Write-Host '[1/4] Copying the base Python without its packages'
robocopy $source $target /E /XD "$source\Lib\site-packages" /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy failed: $LASTEXITCODE" }

Write-Host '[2/4] Installing the pinned packages'
$site = Join-Path $target 'Lib\site-packages'
& "$source\python.exe" "$cache\pip.pyz" install --disable-pip-version-check --no-compile --quiet --target $site -r $requirements
if ($LASTEXITCODE -ne 0) { throw "pip failed: $LASTEXITCODE" }

Write-Host '[3/4] Making the packages readable to agent sandboxes'
# pip moves files out of a private temp folder and keeps that folder's restrictive ACL.
icacls $site /reset /T /C /Q | Out-Null
if ($LASTEXITCODE -ne 0) { throw "icacls failed: $LASTEXITCODE" }

Write-Host '[4/4] Checking imports'
& "$target\python.exe" -B -c 'import numpy, PIL, astropy, fastjsonschema; print(numpy.__version__, astropy.__version__)'
if ($LASTEXITCODE -ne 0) { throw 'Import check failed' }
Write-Host "Ready: $target\python.exe"
