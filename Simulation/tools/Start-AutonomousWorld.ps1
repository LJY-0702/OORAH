#requires -Version 5.1
# Runs in Windows PowerShell 5.1 and PowerShell 7 (launch.json is written as UTF-8 without BOM through .NET).
[CmdletBinding()]
param(
    [string]$Scenario=(Join-Path $PSScriptRoot '..\outputs\population-campaign-active\world-01.json'),
    [string]$Output=(Join-Path $PSScriptRoot '..\outputs\population-five-day-autonomous'),
    [double]$Days=5,
    [double]$DurationSeconds=0,
    [string]$PreparedFrom='',
    [int]$CaptureCapacity=8,
    [int]$SpoolCapacity=64,
    [string]$Config="",
    [string]$Resume='',
    [switch]$Wait,
    [switch]$AllowDirty,
    [string]$BugReportDir='',
    [string]$Runtime=''
)
$ErrorActionPreference='Stop'
$worldRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$worldRuntime=Join-Path $worldRoot 'dist\runtime-autonomous-async-v8\Windows\BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe'
if($Runtime){$worldRuntime=[IO.Path]::GetFullPath($Runtime)}
$worldPython=Join-Path $worldRoot '.setup-cache\python313-embed\python.exe'
foreach($worldInput in @($worldRuntime,$worldPython)){if(-not(Test-Path -LiteralPath $worldInput)){throw "Missing tool: $worldInput"}}

if($Resume){
    $worldResume=[IO.Path]::GetFullPath($Resume)
    if(-not(Test-Path -LiteralPath $worldResume)){throw "Resume directory does not exist: $worldResume"}
    $worldOutput=$worldResume
    $worldArguments=@('-X','utf8','-B',('"'+(Join-Path $PSScriptRoot 'run_autonomous_world.py')+'"'),
        '--resume',('"'+$worldResume+'"'),
        '--runtime',('"'+$worldRuntime+'"'))
    if($BugReportDir){$worldArguments+=@('--bug-report-dir',('"'+[IO.Path]::GetFullPath($BugReportDir)+'"'))}
    if($AllowDirty){$worldArguments+='--allow-dirty'}
    $worldProcess=Start-Process -FilePath $worldPython -ArgumentList $worldArguments -WorkingDirectory $worldRoot -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $worldOutput 'stdout.log') -RedirectStandardError (Join-Path $worldOutput 'stderr.log')
    [pscustomobject]@{pid=$worldProcess.Id;output=$worldOutput;status='launched_not_completed'} | ConvertTo-Json -Compress
}else{
    $worldOutput=[IO.Path]::GetFullPath($Output)
    if($PreparedFrom -and -not $PSBoundParameters.ContainsKey('Scenario')){$Scenario=Join-Path $PreparedFrom 'scenario.json'}
    $worldScenario=(Resolve-Path -LiteralPath $Scenario).Path
    if($Days -le 0 -or [double]::IsNaN($Days) -or [double]::IsInfinity($Days)){throw 'Days must be finite and positive'}
    if($DurationSeconds -lt 0 -or [double]::IsNaN($DurationSeconds) -or [double]::IsInfinity($DurationSeconds)){throw 'Duration must be finite and nonnegative'}
    if($CaptureCapacity -lt 1 -or $CaptureCapacity -gt 128 -or $SpoolCapacity -lt 1 -or $SpoolCapacity -gt 4096){throw 'Invalid recording capacity'}
    if(Test-Path -LiteralPath $worldOutput){throw "Output already exists; choose a new directory: $worldOutput"}
    $worldDuration=if($DurationSeconds -gt 0){$DurationSeconds}else{$Days*86400}
    $worldScenarioData=Get-Content -LiteralPath $worldScenario -Raw -Encoding utf8 | ConvertFrom-Json
    $worldLaunch=[ordered]@{status='launching_not_completed';pid=$null;scenario=$worldScenario;
        scenario_sha256=(Get-FileHash -LiteralPath $worldScenario -Algorithm SHA256).Hash.ToLower();
        runtime=$worldRuntime;runtime_sha256=(Get-FileHash -LiteralPath $worldRuntime -Algorithm SHA256).Hash.ToLower();
        duration_s=$worldDuration;observer_count=@($worldScenarioData.observers).Count;population=@($worldScenarioData.objects).Count;minimum_visible_mask_pixels=1;
        pre_roll_s=0.5;post_roll_s=0.5;world_clock='autonomous Unreal';trajectory_source='one-time GMAT precompute';
        speed_requirement='capture inactive only >1x';waits_for_per_frame_ack=$false;ai_controls_recording=$false;
        automatic_map='capture/map/index.html';progress='world/progress.json';final_manifest='manifest.json';total_timing='timing.json';resume_supported=$true;
        prepared_from=$PreparedFrom;capture_capacity=$CaptureCapacity;spool_capacity=$SpoolCapacity;recording_clock_throttles_on_full_queue=$true}
    New-Item -ItemType Directory -Path $worldOutput | Out-Null
    if($PreparedFrom){
        $preparedNative=(Resolve-Path -LiteralPath (Join-Path $PreparedFrom 'native')).Path
        $preparedDestination=Join-Path $worldOutput 'native'
        New-Item -ItemType Directory -Path $preparedDestination,(Join-Path $worldOutput 'world') | Out-Null
        foreach($preparedFile in @('scene.json','world.json','manifest.json')){Copy-Item -LiteralPath (Join-Path $preparedNative $preparedFile) -Destination (Join-Path $preparedDestination $preparedFile)}
        # Sensor mode (V2-13): the runner refuses a prepared world whose sensor files are missing or do not match -Config.
        foreach($preparedFile in @('sensor.json','sensor-stars.npz')){
            $preparedSensor=Join-Path $preparedNative $preparedFile
            if(Test-Path -LiteralPath $preparedSensor){Copy-Item -LiteralPath $preparedSensor -Destination (Join-Path $preparedDestination $preparedFile)}
        }
        New-Item -ItemType HardLink -Path (Join-Path $preparedDestination 'trajectory.bin') -Target (Join-Path $preparedNative 'trajectory.bin') | Out-Null
    }
    [IO.File]::WriteAllText((Join-Path $worldOutput 'launch.json'),($worldLaunch | ConvertTo-Json -Depth 5),(New-Object Text.UTF8Encoding $false))
    $worldArguments=@('-X','utf8','-B',('"'+(Join-Path $PSScriptRoot 'run_autonomous_world.py')+'"'),
        '--scenario',('"'+$worldScenario+'"'),'--output',('"'+$worldOutput+'"'),'--launched',
        '--runtime',('"'+$worldRuntime+'"'),'--duration',$worldDuration.ToString([Globalization.CultureInfo]::InvariantCulture),
        '--capture-capacity',$CaptureCapacity.ToString(),'--spool-capacity',$SpoolCapacity.ToString())
    if($Config){$worldArguments+=@('--config',('"'+(Resolve-Path -LiteralPath $Config).Path+'"'))}
    if($PreparedFrom){$worldArguments+='--prepared'}
    if($BugReportDir){$worldArguments+=@('--bug-report-dir',('"'+[IO.Path]::GetFullPath($BugReportDir)+'"'))}
    if($AllowDirty){$worldArguments+='--allow-dirty'}
    $worldProcess=Start-Process -FilePath $worldPython -ArgumentList $worldArguments -WorkingDirectory $worldRoot -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $worldOutput 'stdout.log') -RedirectStandardError (Join-Path $worldOutput 'stderr.log')
    $worldLaunch.pid=$worldProcess.Id;$worldLaunch.status='launched_not_completed';$worldLaunch.process_start_utc=$worldProcess.StartTime.ToUniversalTime().ToString('o')
    [IO.File]::WriteAllText((Join-Path $worldOutput 'launch.json'),($worldLaunch | ConvertTo-Json -Depth 5),(New-Object Text.UTF8Encoding $false))
    [pscustomobject]@{pid=$worldProcess.Id;output=$worldOutput;duration_s=$worldDuration;status='launched_not_completed'} | ConvertTo-Json -Compress
}

if($Wait){
    Wait-Process -Id $worldProcess.Id
    $repoRoot=[IO.Path]::GetFullPath((Join-Path $worldRoot '..'))
    $targetBugDir=if($BugReportDir){[IO.Path]::GetFullPath($BugReportDir)}else{Join-Path $repoRoot 'lab-reports'}
    $runId=Split-Path -Leaf $worldOutput
    $bugReportPath=Join-Path (Join-Path $targetBugDir $runId) 'BUG.md'

    $manifestPath=Join-Path $worldOutput 'manifest.json'
    $isCompleted=$false
    if(Test-Path -LiteralPath $manifestPath){
        try{
            $m=Get-Content -LiteralPath $manifestPath -Raw -Encoding utf8 | ConvertFrom-Json
            if($m.status -eq 'completed'){
                $isCompleted=$true
            }
        }catch{
            $isCompleted=$false
        }
    }

    # A Python runner that died abruptly (crash, os._exit) cannot stop its Unreal world; stop it here so it does not
    # keep rendering and holding GPU memory forever.
    if(-not $isCompleted){
        $nativeInfo=Join-Path $worldOutput 'native-process.json'
        if(Test-Path -LiteralPath $nativeInfo){
            try{
                $nativePid=(Get-Content -LiteralPath $nativeInfo -Raw -Encoding utf8 | ConvertFrom-Json).pid
                $orphan=Get-Process -Id $nativePid -ErrorAction SilentlyContinue
                if($orphan -and $orphan.ProcessName -like 'BastionSim*'){Stop-Process -Id $nativePid -Force -Confirm:$false}
            }catch{}
        }
    }

    if(-not $isCompleted -and -not (Test-Path -LiteralPath $bugReportPath)){
        & $worldPython (Join-Path $PSScriptRoot 'write_bug_report.py') '--run' $worldOutput '--out-root' $targetBugDir
    }
}
