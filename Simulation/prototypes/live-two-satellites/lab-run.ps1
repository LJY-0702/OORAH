# THROW-AWAY prototype (#159): the three lab jobs, 10 observing satellites (chosen by viewing geometry), 1 picture a second. From Simulation:
#   powershell -ExecutionPolicy Bypass -File prototypes\live-two-satellites\lab-run.ps1 -Job 1                  (1 hour, COMPLETE pictures)
#   powershell -ExecutionPolicy Bypass -File prototypes\live-two-satellites\lab-run.ps1 -Job 2                  (24 hours, events only)
# Add -EstimateOnly to see size and time first. Both refuse to leave less than -KeepFreeGB (100) free on the disk.
# Job 1: every satellite has a picture at every second of 02:30-03:30, stars only when no target; run once from a catalogue prepared from ideal
#   measurements and once from an EMPTY one (results and a recording each: false lights and false tracks are in result files and recordings),
#   then once as fast as it goes for the pictures a second. About 36,000 pictures, 18-25 GB (laptop: 0.51 MB and 0.1 s a picture and worker).
# Job 2: 24 h, only pictures with a target (decided with the truth) as before; about 65 GB (scaled from half an hour, not measured).
# Job 3: 4 hours of COMPLETE pictures from 02:30, run ONLY from an EMPTY catalogue: found and kept up from pictures alone. About 144,000 pictures,
#   73 GB. The first hour is copied from outputs\live\job1-<satellites> if Job 1's set is there (not rendered again). Rendering goes on where
#   it stopped (every 100 pictures are noted). Ideal passes, 02:30-06:30: 45 objects with 3 or more. Run time not measured; Job 1 suggests about 2 h.
# Needs Simulation\.setup-cache\python313-embed. NOT tried on the lab computer. Run time not measured there. Rerun to go on making pictures.
# Bring back outputs\live\back-job<N>.zip.
param([ValidateSet(1, 2, 3)][int]$Job = 1, [int]$Satellites = 10, [int]$Workers = 4, [double]$KeepFreeGB = 100, [switch]$EstimateOnly)
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..\..')
$py = '.setup-cache\python313-embed\python.exe'; $out = 'outputs\live'; $here = 'prototypes\live-two-satellites'; $set = "$out\job$Job-$Satellites"
New-Item -ItemType Directory -Force $out | Out-Null
$env:PYTHONUTF8 = '1'
function Invoke-Step($log, [string[]]$call) { & $py -B @call | Tee-Object "$out\$log"; if ($LASTEXITCODE) { throw "$log failed with code $LASTEXITCODE" } }
if (-not (Test-Path 'outputs\dev-world-1\native\trajectory.bin')) {
    Invoke-Step 'world.log' @('tools\build_designed_world.py', '--seed', '1', '--spec', 'scenarios\specs\designed-world-v3.json', '--output', 'outputs\dev-world-1', '--workers', '4', '--setup-cache', '.setup-cache')
}
if (-not (Test-Path 'outputs\stars-v12.npz')) {
    Invoke-Step 'stars.log' @('-c', "import sys,json,types; from pathlib import Path; sys.path.insert(0,'.'); from tools.score_m1_sensor import stars_of; a=types.SimpleNamespace(stars=Path('outputs/stars-v12.npz'),hipparcos=Path('.setup-cache/environment-assets/hipparcos.fits'),kernel=Path('environment-packages/hipparcos-starfield/de440s.bsp')); stars_of(a, json.loads(Path('outputs/dev-world-1/scenario.json').read_text(encoding='utf-8')), 8.8)")
}
$hours = @{1 = 1; 2 = 24; 3 = 4}[$Job]
$prepare = @("$here\pictures.py", '--out', $set, '--satellites', $Satellites, '--from', '2.5', '--hours', $hours, '--every', '10', '--choose-hours', '6', '--workers', $Workers, '--max-gb', '200', '--keep-free', $KeepFreeGB, '--world', 'outputs\dev-world-1', '--stars', 'outputs\stars-v12.npz')
if ($Job -eq 2) { $prepare += '--events-only' }
if ($Job -eq 3) { $prepare += '--reuse', "$out\job1-$Satellites" }
if ($EstimateOnly) { Invoke-Step "estimate-job$Job.log" ($prepare + '--estimate'); return }
Invoke-Step "pictures-job$Job.log" $prepare
$starts = @{1 = 'prepared', 'empty'; 2 = 'prepared'; 3 = 'empty'}[$Job]
if ($starts -contains 'prepared') { Invoke-Step "prepare-job$Job.log" @("$here\prepare.py", '--pictures', $set, '--out', "$set\prepared.pkl") }
$keep = @{1 = '3'; 2 = '20'; 3 = '10'}[$Job]
foreach ($start in $starts) {
    # 20 times real time: what the page shows; results (score, false lights, false tracks) are inside the recording and printed to the log
    $call = @("$here\server.py", '--pictures', $set, '--speed', '20', '--no-page', '--record', "$set\$start.json", '--keep', $keep, '--port', '8766', '--machine', '實驗室電腦')
    if ($start -eq 'prepared') { $call += '--prepared', "$set\prepared.pkl" }
    Invoke-Step "record-job$Job-$start.log" $call
    Invoke-Step "page-job$Job-$start.log" @("$here\build_page.py", "$set\$start.json", "$set\$start.html")
}
if ($Job -eq 1) {
    Invoke-Step "speed-job1.log" @("$here\run.py", '--pictures', $set, '--speed', '0', '--out', "$set\speed.json")
}
Compress-Archive -Force -Path "$set\*.json", "$set\*.html", "$out\*job$Job*.log" -DestinationPath "$out\back-job$Job.zip"
Write-Host "done: $out\back-job$Job.zip"
