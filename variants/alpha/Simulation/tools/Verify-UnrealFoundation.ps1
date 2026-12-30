#requires -Version 7.0
[CmdletBinding()]
param(
    [string]$Endpoint = 'http://127.0.0.1:8000/mcp',
    [string]$EditorCmd = 'C:\Program Files\Epic Games\UE_5.8\Engine\Binaries\Win64\UnrealEditor-Cmd.exe',
    [string]$ProjectDir = (Join-Path $PSScriptRoot '..\BastionSim')
)

$ErrorActionPreference = 'Stop'
$ProjectDir = (Resolve-Path -LiteralPath $ProjectDir).Path
$projectFile = Join-Path $ProjectDir 'BastionSim.uproject'
$assetPath = '/Game/Validation/MPC_BastionFoundationValidation'
$assetFile = Join-Path $ProjectDir 'Content\Validation\MPC_BastionFoundationValidation.uasset'
$runId = [guid]::NewGuid().ToString()
$runDir = Join-Path $ProjectDir "Saved\Logs\McpFoundation\$runId"
New-Item -ItemType Directory -Path $runDir -Force | Out-Null
$steps = [System.Collections.Generic.List[object]]::new()
$reportPath = Join-Path $runDir 'report.json'
$report = [ordered]@{
    schema_version = 1; run_id = $runId; status = 'running'
    started_at_utc = [DateTime]::UtcNow.ToString('o')
    endpoint = $Endpoint; asset_path = $assetPath; steps = $steps
}

function Invoke-EditorTool([string]$Toolset, [string]$Tool, [hashtable]$Arguments) {
    $request = @{
        name = 'call_tool'
        arguments = @{ toolset_name = $Toolset; tool_name = $Tool; arguments = $Arguments }
    } | ConvertTo-Json -Depth 30 -Compress
    $tracePath = Join-Path $runDir ('{0:D2}-{1}.json' -f $steps.Count, $Tool)
    $raw = & (Join-Path $PSScriptRoot 'Invoke-UnrealMcp.ps1') -Method 'tools/call' `
        -ParamsJson $request -Endpoint $Endpoint -OutputPath $tracePath
    $response = $raw | ConvertFrom-Json
    $textBlocks = @($response.result.content | Where-Object { $_.type -eq 'text' })
    if ($textBlocks.Count -ne 1) { throw "Unexpected response for $Tool; see $tracePath" }
    $value = $textBlocks[0].text | ConvertFrom-Json
    if ($value.isError -or $value.error) { throw "Tool $Tool reported an error; see $tracePath" }
    $steps.Add(@{ toolset = $Toolset; tool = $Tool; response_file = [IO.Path]::GetFileName($tracePath) })
    return $value.returnValue
}

$assetTools = 'editor_toolset.toolsets.asset.AssetTools'
$sceneTools = 'editor_toolset.toolsets.scene.SceneTools'
$previousExpectation = [Environment]::GetEnvironmentVariable('BASTION_MCP_EXPECTATION_FILE', 'Process')
$probeProcess = $null
try {
    if (-not (Test-Path -LiteralPath $EditorCmd)) { throw "Editor commandlet not found: $EditorCmd. Set -EditorCmd to the UE 5.8.3 executable." }
    $levelBefore = Invoke-EditorTool $sceneTools 'get_current_level' @{}
    $exists = Invoke-EditorTool $assetTools 'exists' @{ path = $assetPath }
    if ($exists) {
        $tags = Invoke-EditorTool $assetTools 'get_metadata_tags' @{ asset_path = $assetPath }
        if ($tags.'Bastion.ValidationOnly' -ne 'true') {
            throw "Refusing to modify existing asset without the validation ownership tag: $assetPath"
        }
    } else {
        Invoke-EditorTool 'editor_toolset.toolsets.material.MaterialTools' 'create_parameter_collection' `
            @{ folder_path = '/Game/Validation'; asset_name = 'MPC_BastionFoundationValidation' } | Out-Null
    }
    $expectedTags = @{
        'Bastion.ValidationOnly' = 'true'
        'Bastion.FoundationVersion' = '1'
        'Bastion.ProbeId' = $runId
    }
    Invoke-EditorTool $assetTools 'update_metadata_tags' @{ asset_path = $assetPath; set_tags = $expectedTags } | Out-Null
    $saved = Invoke-EditorTool $assetTools 'save_assets' @{ asset_paths = @($assetPath) }
    if ($saved -ne $true) { throw 'Unreal reported that the validation asset was not saved.' }
    $dirty = Invoke-EditorTool $assetTools 'is_dirty' @{ asset_path = $assetPath }
    if ($dirty -ne $false) { throw 'Validation asset still has unsaved changes.' }
    if (-not (Test-Path -LiteralPath $assetFile)) { throw "Saved asset file missing: $assetFile" }
    $tags = Invoke-EditorTool $assetTools 'get_metadata_tags' @{ asset_path = $assetPath }
    foreach ($key in $expectedTags.Keys) {
        if ($tags.$key -ne $expectedTags[$key]) { throw "MCP readback mismatch for $key" }
    }
    $expectedPath = Join-Path $runDir 'expected.json'
    @{
        asset_path = $assetPath; asset_file = $assetFile
        expected_class = 'MaterialParameterCollection'; expected_tags = $expectedTags
        report_path = (Join-Path $runDir 'fresh-process.json')
    } | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $expectedPath -Encoding utf8
    [Environment]::SetEnvironmentVariable('BASTION_MCP_EXPECTATION_FILE', $expectedPath, 'Process')

    $startInfo = [Diagnostics.ProcessStartInfo]::new()
    $startInfo.FileName = $EditorCmd
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.WorkingDirectory = $ProjectDir
    foreach ($argument in @($projectFile, '-run=pythonscript',
        ('-script=' + (Join-Path $PSScriptRoot 'verify_foundation_asset.py')),
        '-unattended', '-nop4', '-nosplash', '-nullrhi', '-nosound',
        '-stdout', '-FullStdOutLogOutput', ('-abslog=' + (Join-Path $runDir 'commandlet.log')))) {
        $startInfo.ArgumentList.Add($argument)
    }
    $probeProcess = [Diagnostics.Process]::Start($startInfo)
    $stdoutTask = $probeProcess.StandardOutput.ReadToEndAsync()
    $stderrTask = $probeProcess.StandardError.ReadToEndAsync()
    if (-not $probeProcess.WaitForExit(180000)) {
        $probeProcess.Kill($true)
        throw 'Fresh Editor process exceeded 180 seconds; inspect its commandlet log.'
    }
    $stdoutTask.GetAwaiter().GetResult() | Set-Content -LiteralPath (Join-Path $runDir 'stdout.log') -Encoding utf8
    $stderrTask.GetAwaiter().GetResult() | Set-Content -LiteralPath (Join-Path $runDir 'stderr.log') -Encoding utf8
    if ($probeProcess.ExitCode -ne 0) { throw "Fresh Editor process exited with code $($probeProcess.ExitCode); inspect $runDir" }
    $fresh = Get-Content -LiteralPath (Join-Path $runDir 'fresh-process.json') -Raw | ConvertFrom-Json
    if ($fresh.status -ne 'passed') { throw 'Fresh Editor process did not verify persistence.' }
    $levelAfter = Invoke-EditorTool $sceneTools 'get_current_level' @{}
    if ($levelAfter -ne $levelBefore) { throw 'Interactive Editor level changed during validation.' }
    $report.status = 'passed'
    $report['asset_sha256'] = (Get-FileHash -LiteralPath $assetFile -Algorithm SHA256).Hash.ToLowerInvariant()
    $report['asset_bytes'] = (Get-Item -LiteralPath $assetFile).Length
    $report['interactive_level_before'] = $levelBefore
    $report['interactive_level_after'] = $levelAfter
    $report['fresh_process'] = $fresh
} catch {
    $report.status = 'failed'
    $report['error'] = $_.Exception.Message
    throw
} finally {
    [Environment]::SetEnvironmentVariable('BASTION_MCP_EXPECTATION_FILE', $previousExpectation, 'Process')
    if ($probeProcess) { $probeProcess.Dispose() }
    $report['finished_at_utc'] = [DateTime]::UtcNow.ToString('o')
    $report | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $reportPath -Encoding utf8
    Write-Host "Foundation validation: $($report.status). Report: $reportPath"
}
