#requires -Version 7.0
param(
    [switch]$ProbeLegacy,
    [string]$Report = (Join-Path $PSScriptRoot '..\docs\validation\windows-runtime-preflight.json')
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$state = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy' -ErrorAction SilentlyContinue).VerifiedAndReputablePolicyState
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
$results = [Collections.Generic.List[object]]::new()
function Invoke-RuntimeProbe($name,$file,$arguments) {
    $file = [IO.Path]::GetFullPath($file)
    if (-not (Test-Path -LiteralPath $file)) {
        $results.Add([ordered]@{name=$name;status='missing';file=[IO.Path]::GetRelativePath($root,$file);fix='Set up the pinned dependency or build the worker bundle.'})
        return
    }
    $signature = (Get-AuthenticodeSignature -LiteralPath $file).Status.ToString()
    $entry = [ordered]@{name=$name;file=[IO.Path]::GetRelativePath($root,$file);sha256=(Get-FileHash -LiteralPath $file).Hash.ToLowerInvariant();signature=$signature}
    try {
        $start = [Diagnostics.ProcessStartInfo]::new($file)
        $start.UseShellExecute=$false
        $start.CreateNoWindow=$true
        $start.RedirectStandardOutput=$true
        $start.RedirectStandardError=$true
        foreach ($argument in $arguments) { $start.ArgumentList.Add($argument) }
        $process = [Diagnostics.Process]::Start($start)
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(15000)) { $process.Kill(); $process.WaitForExit(); $entry.status='timeout' }
        else { $entry.exit_code=$process.ExitCode; $entry.status=if($process.ExitCode -eq 0){'passed'}else{'failed'} }
        $entry.stdout=$stdout.GetAwaiter().GetResult().Replace($root,'{Simulation}')
        $entry.stderr=$stderr.GetAwaiter().GetResult().Replace($root,'{Simulation}')
        $process.Dispose()
    } catch { $entry.status='launch_failed'; $entry.cause=$_.Exception.Message.Replace($root,'{Simulation}') }
    if($entry.status -ne 'passed') { $entry.fix='Check correlated Code Integrity 3077/3089 events. A policy block is not a build/dependency retry problem.' }
    $results.Add($entry)
}
Invoke-RuntimeProbe 'worker' (Join-Path $root 'dist\checkpoint-b-release\runtime\python.exe') @('-B',(Join-Path $root 'dist\checkpoint-b-release\dynamics\worker.py'),'--probe')
$videoLock = Get-Content (Join-Path $root 'dependencies\ffmpeg.lock.json') -Raw | ConvertFrom-Json
$videoDir = Join-Path $root ('.setup-cache\ffmpeg\'+[IO.Path]::GetFileNameWithoutExtension($videoLock.name)+'\bin')
Invoke-RuntimeProbe 'ffmpeg' (Join-Path $videoDir 'ffmpeg.exe') @('-version')
if($ProbeLegacy) {
    Invoke-RuntimeProbe 'basilisk_import' (Join-Path $root '.setup-cache\python313-embed\python.exe') @('-B','-c','from Basilisk.architecture import messaging; print("BASILISK_IMPORT_OK")')
    Invoke-RuntimeProbe 'ffprobe' (Join-Path $videoDir 'ffprobe.exe') @('-version')
}
$events = @()
$logStatus = 'read'
try {
    $events = @(Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-CodeIntegrity/Operational';Id=3077;StartTime=(Get-Date).AddDays(-7)} -MaxEvents 100 -ErrorAction Stop | ForEach-Object {
        $xml=[xml]$_.ToXml(); $fields=@{}
        foreach($data in $xml.Event.EventData.Data){$fields[$data.Name]=$data.'#text'}
        $file=$fields['File Name']
        $marker='\BASTION\Simulation\'
        $index=$file.IndexOf($marker,[StringComparison]::OrdinalIgnoreCase)
        if($index -ge 0) {
            [ordered]@{time_utc=$_.TimeCreated.ToUniversalTime().ToString('o');event_id=3077;record_id=$_.RecordId;
                file='Simulation/'+$file.Substring($index+$marker.Length).Replace('\','/');
                policy=$fields['PolicyName'];policy_guid=$fields['PolicyGUID'];file_sha256=$fields['SHA256 Flat Hash']}
        }
    })
} catch { $logStatus='unavailable: '+$_.Exception.Message }
$editor = Join-Path $root 'BastionSim\Binaries\Win64\UnrealEditor-BastionSim.dll'
$editorInfo = [ordered]@{status='not_probed';reason='Editor startup/DLL loading needs a separate minimal Editor process; an exe signature alone is insufficient.'}
if(Test-Path -LiteralPath $editor) {
    $editorInfo.signature=(Get-AuthenticodeSignature -LiteralPath $editor).Status.ToString()
    $editorInfo.sha256=(Get-FileHash -LiteralPath $editor).Hash.ToLowerInvariant()
    $editorInfo.prior_matching_blocks=@($events | Where-Object {$_.file_sha256 -eq $editorInfo.sha256}).Count
}
$blocked=@($results | Where-Object {$_.status -ne 'passed'})
$reportData=[ordered]@{evidence_label='project-validated';scope='Read-only state and short actual launch/import probes; no security setting changed';
    checked_at_utc=[DateTime]::UtcNow.ToString('o');smart_app_control_state=$state;
    state_meaning='0=off,1=enforced,2=evaluation per Microsoft testing guide';
    process_is_administrator=$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator);
    code_integrity_log_status=$logStatus;probes=@($results);editor=$editorInfo;recent_blocks=$events;
    all_selected_probes_passed=($blocked.Count -eq 0);
    limitation='A historical block/signature does not predict future reputation or every dynamically loaded DLL. Probe the exact dependency before long work.'}
$reportFolder=Split-Path -Parent ([IO.Path]::GetFullPath($Report))
New-Item -ItemType Directory -Path $reportFolder -Force | Out-Null
$reportData | ConvertTo-Json -Depth 7 | Set-Content -LiteralPath $Report -Encoding utf8
Write-Host "SAC state: $state; selected failed/missing probes: $($blocked.Count); report: $Report"
if($blocked.Count -gt 0) { exit 2 }
