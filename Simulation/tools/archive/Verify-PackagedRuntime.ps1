#requires -Version 7.0
[CmdletBinding()]
param(
    [string]$PackageDir = (Join-Path $PSScriptRoot '..\dist\runtime-proof\Windows'),
    [string]$PythonExe = (Join-Path $PSScriptRoot '..\.setup-cache\python313-embed\python.exe')
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$PackageDir = (Resolve-Path -LiteralPath $PackageDir).Path
$exe = Join-Path $PackageDir 'BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe'
if (-not (Test-Path -LiteralPath $exe)) { throw "Shipping executable missing: $exe" }
$runId = [guid]::NewGuid().ToString()
$runRoot = Join-Path $root "runs\runtime-proof\$runId"
New-Item -ItemType Directory -Path $runRoot -Force | Out-Null
$binaryHash = (Get-FileHash -LiteralPath $exe).Hash
$containerHashes = @(Get-ChildItem $PackageDir -Recurse -File | Where-Object { $_.Extension -in @('.pak','.ucas','.utoc') } | Get-FileHash | Select-Object Path,Hash)
if ($containerHashes.Count -eq 0) { throw 'Cooked content containers are missing' }
# New external model folders are created AFTER packaging. Never add them to Content.
Copy-Item (Join-Path $root 'model-packages') (Join-Path $runRoot 'model-packages') -Recurse
New-Item -ItemType Directory (Join-Path $runRoot 'scenarios') -Force | Out-Null
$valid = Get-Content (Join-Path $root 'scenarios\proof-occlusion.json') -Raw | ConvertFrom-Json -AsHashtable
$valid | ConvertTo-Json -Depth 20 | Set-Content (Join-Path $runRoot 'scenarios\valid.json') -Encoding utf8
$missing = Get-Content (Join-Path $root 'scenarios\proof-missing-required.json') -Raw | ConvertFrom-Json -AsHashtable
$missing | ConvertTo-Json -Depth 20 | Set-Content (Join-Path $runRoot 'scenarios\missing.json') -Encoding utf8
$optional = Get-Content (Join-Path $root 'scenarios\proof-occlusion.json') -Raw | ConvertFrom-Json -AsHashtable
$optional.objects += @{package='../model-packages/absent/package.json';instance_id=4;required=$false;position_m=@(20,0,0);rotation_deg=@(0,0,0)}
$optional | ConvertTo-Json -Depth 20 | Set-Content (Join-Path $runRoot 'scenarios\optional.json') -Encoding utf8
$corruptDir = Join-Path $runRoot 'model-packages\corrupt'
New-Item -ItemType Directory $corruptDir -Force | Out-Null
[IO.File]::WriteAllBytes((Join-Path $corruptDir 'model.glb'), [byte[]]::new(32))
@{schema_version=1;id='corrupt';asset='model.glb';mesh_index=0;license='CC0-1.0'} | ConvertTo-Json | Set-Content (Join-Path $corruptDir 'package.json') -Encoding utf8
$corrupt = Get-Content (Join-Path $root 'scenarios\proof-missing-required.json') -Raw | ConvertFrom-Json -AsHashtable
$corrupt.objects[0].package = '../model-packages/corrupt/package.json'
$corrupt | ConvertTo-Json -Depth 20 | Set-Content (Join-Path $runRoot 'scenarios\corrupt.json') -Encoding utf8
$batchPath = Join-Path $runRoot 'batch.json'
@{jobs=@(
    @{scenario='scenarios/missing.json';output='missing'},
    @{scenario='scenarios/corrupt.json';output='corrupt'},
    @{scenario='scenarios/valid.json';output='valid'},
    @{scenario='scenarios/optional.json';output='optional'}
)} | ConvertTo-Json -Depth 20 | Set-Content $batchPath -Encoding utf8
function Invoke-ProofProcess([string]$LogPrefix, [string]$InputBatch = $batchPath) {
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $exe; $start.WorkingDirectory = $PackageDir
    $start.UseShellExecute = $false; $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true; $start.RedirectStandardError = $true
    foreach ($argument in @('/Game/Runtime/BastionRuntime',"-BastionBatch=$InputBatch",'-unattended','-RenderOffscreen','-nosound','-nosplash','-windowed','-ResX=512','-ResY=512')) { $start.ArgumentList.Add($argument) }
    $process = [Diagnostics.Process]::Start($start)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync(); $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(180000)) { $process.Kill($true); throw 'Runtime exceeded 180 seconds' }
        $stdout.GetAwaiter().GetResult() | Set-Content (Join-Path $runRoot "$LogPrefix-stdout.log")
        $stderr.GetAwaiter().GetResult() | Set-Content (Join-Path $runRoot "$LogPrefix-stderr.log")
        return @{pid=$process.Id;exit_code=$process.ExitCode}
    } finally { $process.Dispose() }
}
$report = @{schema_version=1;status='failed';run_id=$runId;started_at_utc=[DateTime]::UtcNow.ToString('o')}
$report.exe_sha256=$binaryHash.ToLowerInvariant()
$report.cooked_containers=$containerHashes
try {
    $processResult = Invoke-ProofProcess 'first'
    $report.process=$processResult
    if ($processResult.exit_code -ne 2) { throw "Expected aggregate exit code 2 for mixed successful/failed batch; got $($processResult.exit_code)" }
    $reports = @{}
    foreach($name in @('missing','corrupt','valid','optional')) { $reports[$name] = Get-Content (Join-Path $runRoot "$name\manifest.json") -Raw | ConvertFrom-Json }
    $report.manifests=$reports
    if($reports.missing.status -ne 'failed' -or $reports.missing.errors[0].code -ne 'file_unreadable') { throw 'Required missing model was not located and failed' }
    if($reports.corrupt.status -ne 'failed' -or $reports.corrupt.errors[0].code -ne 'unsupported_glb') { throw 'Corrupt GLB was not located and failed' }
    if($reports.valid.status -ne 'success' -or $reports.optional.status -ne 'success' -or $reports.optional.errors.Count -ne 1) { throw 'A valid later batch or optional-model policy failed' }
    & $PythonExe (Join-Path $PSScriptRoot 'verify_runtime_pixels.py') (Join-Path $runRoot 'valid') (Join-Path $runRoot 'scenarios\valid.json')
    if($LASTEXITCODE -ne 0) { throw 'Independent pixel verification failed' }
    & $PythonExe (Join-Path $PSScriptRoot 'verify_runtime_pixels.py') (Join-Path $runRoot 'optional') (Join-Path $runRoot 'scenarios\valid.json')
    if($LASTEXITCODE -ne 0) { throw 'Second valid job pixels or original-material restoration failed' }
    if((Get-FileHash (Join-Path $runRoot 'valid\instance_000000.png')).Hash -ne (Get-FileHash (Join-Path $runRoot 'optional\instance_000000.png')).Hash) { throw 'Frozen mask changed across valid jobs' }
    $before = @(Get-ChildItem $runRoot -Recurse -Filter manifest.json | Get-FileHash | Select-Object Path,Hash)
    $rerun = Invoke-ProofProcess 'overwrite-check'
    $report.overwrite_process=$rerun
    if($rerun.exit_code -ne 2) { throw 'Existing outputs were not refused' }
    foreach($file in $before) { if((Get-FileHash $file.Path).Hash -ne $file.Hash) { throw "Existing manifest overwritten: $($file.Path)" } }
    if((Get-FileHash $exe).Hash -ne $binaryHash) { throw 'Executable changed after adding model packages' }
    foreach($file in $containerHashes) { if((Get-FileHash $file.Path).Hash -ne $file.Hash) { throw 'Cooked content changed after adding model packages' } }
    $successBatch = Join-Path $runRoot 'success-batch.json'
    @{jobs=@(@{scenario='scenarios/valid.json';output='success-only'})} | ConvertTo-Json -Depth 20 | Set-Content $successBatch -Encoding utf8
    $successProcess = Invoke-ProofProcess 'success-only' $successBatch
    $report.success_process=$successProcess
    if($successProcess.exit_code -ne 0) { throw 'Pure successful batch did not return exit 0' }
    & $PythonExe (Join-Path $PSScriptRoot 'verify_runtime_pixels.py') (Join-Path $runRoot 'success-only') (Join-Path $runRoot 'scenarios\valid.json')
    if($LASTEXITCODE -ne 0) { throw 'Pure successful batch pixel verification failed' }
    if((Get-FileHash (Join-Path $runRoot 'valid\instance_000000.png')).Hash -ne (Get-FileHash (Join-Path $runRoot 'success-only\instance_000000.png')).Hash) { throw 'Frozen mask changed across processes' }
    $report.status='passed'; $report.process=$processResult
    $report.checks=@('External GLB packages added after packaging; unchanged exe/IoStore containers','Exact uint8 palette; analytic visibility; fully occluded ID 3 has zero pixels','Missing/corrupt required models failed; later valid job succeeded in same process; mixed exit 2, success-only exit 0','Optional failure reported; original materials restored; existing output manifests preserved','Three frozen masks identical across jobs and separate processes')
    $report.exe_sha256=$binaryHash.ToLowerInvariant()
    $report.cooked_containers=$containerHashes
    $report.pixel_validation=Get-Content (Join-Path $runRoot 'valid\pixel-validation.json') -Raw | ConvertFrom-Json
    $report.optional_pixel_validation=Get-Content (Join-Path $runRoot 'optional\pixel-validation.json') -Raw | ConvertFrom-Json
    $report.success_pixel_validation=Get-Content (Join-Path $runRoot 'success-only\pixel-validation.json') -Raw | ConvertFrom-Json
    $report.manifests=$reports
} catch { $report.error=$_.Exception.Message; throw }
finally {
    $report.finished_at_utc=[DateTime]::UtcNow.ToString('o')
    $report | ConvertTo-Json -Depth 40 | Set-Content (Join-Path $runRoot 'report.json') -Encoding utf8
    Write-Host "Packaged runtime: $($report.status). Evidence: $runRoot"
}
