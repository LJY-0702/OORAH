#requires -Version 7.0
param(
    [string]$Scenario=(Join-Path $PSScriptRoot '..\outputs\population-campaign-active\world-01.json'),
    [string]$Output=(Join-Path $PSScriptRoot '..\outputs\population-month-active'),
    [double]$Days=5
)
$ErrorActionPreference='Stop'
$monthRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$monthOutput=[IO.Path]::GetFullPath($Output)
$monthScenario=(Resolve-Path -LiteralPath $Scenario).Path
$monthRuntime=Join-Path $monthRoot 'dist\runtime-streaming-mask16-occlusion-v2\Windows\BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe'
$monthPython=Join-Path $monthRoot '.setup-cache\python313-embed\python.exe'
$monthEncoder=Join-Path $monthRoot '.setup-cache\ffmpeg\ffmpeg-N-127032-g6ae491a26c-win64-lgpl\bin\ffmpeg.exe'
if($Days -le 0 -or [double]::IsNaN($Days) -or [double]::IsInfinity($Days)){throw 'Days must be finite and positive'}
if(Test-Path -LiteralPath $monthOutput){throw "Output already exists; inspect its launch/progress first or choose a fresh output: $monthOutput"}
foreach($inputPath in @($monthRuntime,$monthPython,$monthEncoder)){if(-not(Test-Path -LiteralPath $inputPath)){throw "Missing required tool: $inputPath"}}
New-Item -ItemType Directory -Path $monthOutput | Out-Null
$monthArgs=@('-X','utf8','-B',('"'+(Join-Path $PSScriptRoot 'run_population_world.py')+'"'),
    '--scenario',('"'+$monthScenario+'"'),'--output',('"'+$monthOutput+'"'),
    '--runtime',('"'+$monthRuntime+'"'),'--ffmpeg',('"'+$monthEncoder+'"'),
    '--days',$Days.ToString([Globalization.CultureInfo]::InvariantCulture),'--timeout','31557600')
$monthProcess=Start-Process -FilePath $monthPython -ArgumentList $monthArgs -WorkingDirectory $monthRoot -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $monthOutput 'stdout.log') -RedirectStandardError (Join-Path $monthOutput 'stderr.log')
$monthLaunch=[ordered]@{status='launched_not_completed';pid=$monthProcess.Id;process_start_utc=$monthProcess.StartTime.ToUniversalTime().ToString('o');
    scenario=$monthScenario;scenario_sha256=(Get-FileHash -LiteralPath $monthScenario -Algorithm SHA256).Hash.ToLower();
    runtime=$monthRuntime;runtime_sha256=(Get-FileHash -LiteralPath $monthRuntime -Algorithm SHA256).Hash.ToLower();
    days=$Days;duration_s=$Days*86400;observer_count=50;minimum_visible_mask_pixels=1;pre_roll_s=0.5;post_roll_s=0.5;
    ai_controls_recording=$false;star_background='fixed_six_png_cube_faces';automatic_map='capture/map/index.html';automatic_artifact_validation=$true;
    progress='world/progress.json';final_manifest='manifest.json';total_timing='timing.json';resume_supported=$false}
$monthLaunch | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $monthOutput 'launch.json') -Encoding utf8
[pscustomobject]@{pid=$monthProcess.Id;output=$monthOutput;days=$Days;status='launched_not_completed'} | ConvertTo-Json -Compress
