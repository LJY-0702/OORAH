#requires -Version 7.0
param([string]$EditorCmd='C:\Program Files\Epic Games\UE_5.8\Engine\Binaries\Win64\UnrealEditor-Cmd.exe')
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$run=Join-Path $root ('BastionSim\Saved\Debug\policy-probe-'+[Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $run | Out-Null
$probeReport=Join-Path $run 'classes.json'
$start=[Diagnostics.ProcessStartInfo]::new($EditorCmd)
$start.UseShellExecute=$false
$start.CreateNoWindow=$true
$start.RedirectStandardOutput=$true
$start.RedirectStandardError=$true
$start.WorkingDirectory=Join-Path $root 'BastionSim'
$start.Environment['BASTION_EDITOR_POLICY_REPORT']=$probeReport
foreach($argument in @((Join-Path $root 'BastionSim\BastionSim.uproject'),'-run=pythonscript',('-script='+(Join-Path $PSScriptRoot 'verify_windows_editor.py')),'-DisablePlugins=AllToolsets,ModelContextProtocol,ModelingToolsEditorMode','-EnablePlugins=PythonScriptPlugin,GameFeatures','-unattended','-nop4','-nosplash','-nullrhi','-nosound','-stdout','-FullStdOutLogOutput',('-abslog='+(Join-Path $run 'editor.log')))) {$start.ArgumentList.Add($argument)}
$process=[Diagnostics.Process]::Start($start)
$stdout=$process.StandardOutput.ReadToEndAsync()
$stderr=$process.StandardError.ReadToEndAsync()
$timer=[Diagnostics.Stopwatch]::StartNew()
while(-not $process.WaitForExit(1000)) {if($timer.Elapsed.TotalSeconds -gt 180){$process.Kill();$process.WaitForExit();throw "Editor probe exceeded 180 seconds; logs: $run"}}
$exitCode=$process.ExitCode
$process.Dispose()
$stdout.GetAwaiter().GetResult() | Set-Content (Join-Path $run 'stdout.log')
$stderr.GetAwaiter().GetResult() | Set-Content (Join-Path $run 'stderr.log')
if(-not(Test-Path -LiteralPath $probeReport)) {throw "Editor did not produce native-class report; exit=$exitCode; logs: $run"}
$result=Get-Content -LiteralPath $probeReport -Raw | ConvertFrom-Json
$result | Add-Member exit_code $exitCode
$result | Add-Member evidence_label 'project-validated'
$result | Add-Member smart_app_control_state (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy').VerifiedAndReputablePolicyState
$result | Add-Member checked_at_utc ([DateTime]::UtcNow.ToString('o'))
$result | Add-Member project_dll_sha256 (Get-FileHash (Join-Path $root 'BastionSim\Binaries\Win64\UnrealEditor-BastionSim.dll')).Hash.ToLowerInvariant()
$result | ConvertTo-Json -Depth 6 | Set-Content (Join-Path $root 'docs\validation\windows-editor-after-sac-off.json') -Encoding utf8
if($exitCode -ne 0 -or $result.status -ne 'passed'){throw "Editor class load failed; see $run"}
Write-Host 'Editor native project and glTFRuntime classes loaded; no assets modified.'
