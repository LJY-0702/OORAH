#requires -Version 5.1
<#
BASTION lab menu (Windows PowerShell 5.1 and PowerShell 7).
Started by BASTION-Lab.cmd at the repository root (double-click, or the desktop shortcut made by BASTION-Lab-Setup.cmd).
Every long step writes a log to Simulation\outputs\lab-logs\ and remembers its results in Simulation\outputs\lab-state.json,
so later steps (acceptance run, resume, results package) find the benchmark and run folders by themselves.
Without questions, for a remote caller: -Job <name> [-Restart] runs one job of lab-jobs.json, -Send pushes lab-reports\ to a new
lab/<date>-jobs branch. The exit code says whether it worked (list: 03 section 3).
#>
[CmdletBinding()]
param([string]$Choice = '', [string]$Job = '', [switch]$Restart, [switch]$Send)

$ErrorActionPreference = 'Stop'
$Repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$Sim = Join-Path $Repo 'Simulation'
$Py = Join-Path $Sim '.setup-cache\python313-embed\python.exe'
$Outputs = Join-Path $Sim 'outputs'
$Logs = Join-Path $Outputs 'lab-logs'
$StatePath = Join-Path $Outputs 'lab-state.json'
$Spec = Join-Path $Sim 'scenarios\specs\v1-acceptance-5x50-3h.json'
$AcceptanceSeconds = 10800
$BugRoot = Join-Path $Repo 'lab-reports'

function Invoke-Native([scriptblock]$Block) {
    $previous = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $Block } finally { $ErrorActionPreference = $previous }
}

# What native programs print, as plain text: Windows PowerShell 5.1 wraps their stderr in error records and shows those in red.
# Only the exit code says whether a command failed.
filter ConvertTo-Text {
    $line = "$_"
    if ($line -eq 'System.Management.Automation.RemoteException') { $line = '' }  # how PowerShell 5.1 shows an empty stderr line
    $line
}

# The progress line of adapter/provenance.py: marked lines are drawn over one another and never go to the log.
$ProgressLine = '##progress## '; $ProgressEnd = '##progress-end## '
$script:Bar = ''        # the text on the progress line now, '' when there is none
$script:BarWidth = 0    # its width in columns
$script:BarTenth = ''   # last 10 % shown when the output is not a console

function Get-Width([string]$Text) {  # Chinese characters take two columns
    $n = 0; foreach ($c in $Text.ToCharArray()) { $n += $(if ([int]$c -ge 0x2E80) { 2 } else { 1 }) }; return $n
}

function Show-Progress([string]$Text) {
    $script:Bar = $Text
    if ([Console]::IsOutputRedirected) {
        $tenth = $Text -replace '^(.*?)(\d?)\d(\.\d+)?%.*$', '$1$2'
        if ($tenth -ne $script:BarTenth) { $script:BarTenth = $tenth; Write-Host $Text }
        return
    }
    $limit = 79; try { $limit = $Host.UI.RawUI.WindowSize.Width - 1 } catch { }
    while ((Get-Width $Text) -gt $limit) { $Text = $Text.Substring(0, $Text.Length - 1) }
    $width = Get-Width $Text
    Write-Host ("`r" + $Text + (' ' * [math]::Max(0, [math]::Min($script:BarWidth, $limit) - $width))) -NoNewline
    $script:BarWidth = $width
}

# Take the progress line away, so the next message starts on a line of its own.
function Clear-Progress {
    if ($script:BarWidth) { Write-Host ("`r" + (' ' * $script:BarWidth) + "`r") -NoNewline }
    $script:Bar = ''; $script:BarWidth = 0
}

function Write-Utf8([string]$Path, [string]$Text) {
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding $false))
}

function Get-State {
    if (Test-Path -LiteralPath $StatePath) { return (Get-Content -LiteralPath $StatePath -Raw -Encoding UTF8 | ConvertFrom-Json) }
    return [pscustomobject]@{}
}

function Set-StateValue([string]$Name, $Value) {
    $s = Get-State
    $s | Add-Member -NotePropertyName $Name -NotePropertyValue $Value -Force
    New-Item -ItemType Directory -Force -Path $Outputs | Out-Null
    Write-Utf8 $StatePath ($s | ConvertTo-Json -Depth 5)
}

function Ask-YesNo([string]$Question) {
    $a = Read-Host "$Question (Y/N)"
    return ($a -match '^[Yy]')
}

function Stamp { return (Get-Date -Format 'yyyyMMdd-HHmmss') }

function Require-Python {
    if (-not (Test-Path -LiteralPath $Py)) {
        Write-Host '找不到 Python（Simulation\.setup-cache\python313-embed）。請先執行選項 1「環境檢查與安裝」。' -ForegroundColor Red
        return $false
    }
    return $true
}

# BUG.md files with their write times, to see whether a step wrote a new one.
function Get-BugReports {
    return @(Get-ChildItem -LiteralPath $BugRoot -Recurse -Filter 'BUG.md' -ErrorAction SilentlyContinue | ForEach-Object { "$($_.FullName)|$($_.LastWriteTimeUtc.Ticks)" })
}

# Run the Python tool with live output on screen and a copy in the log file. Returns the exit code.
# A failure always leaves a BUG.md: the one the tool wrote, or one made from the log. $NotStarted: exit codes that say nothing was run.
function Invoke-Py([string]$LogName, [string[]]$Arguments, [int[]]$NotStarted = @()) {
    New-Item -ItemType Directory -Force -Path $Logs | Out-Null
    $log = Join-Path $Logs ("$LogName-" + (Stamp) + '.log')
    Write-Host ("執行：python " + ($Arguments -join ' ')) -ForegroundColor DarkGray
    Write-Host "日誌：$log" -ForegroundColor DarkGray
    $quoted = @($Arguments | ForEach-Object { if ($_ -match '\s') { "`"$_`"" } else { $_ } }) -join ' '
    Add-Content -LiteralPath $log -Value "# command: & `"$Py`" -X utf8 -B $quoted" -Encoding UTF8
    $before = Get-BugReports
    $env:BASTION_PROGRESS_PARENT = "$PID"  # ask our own child for marked progress lines
    $script:Bar = ''; $last = ''; $script:BarTenth = ''
    $started = Get-Date
    $previous = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $global:LASTEXITCODE = 1
    try {
        Push-Location $Repo
        & $Py -X utf8 -B @Arguments 2>&1 | ConvertTo-Text | ForEach-Object {
            $line = $_
            if ($line.StartsWith($ProgressLine)) { $last = $line.Substring($ProgressLine.Length); Show-Progress $last; return }
            if ($line.StartsWith($ProgressEnd)) { $last = ''; $line = $line.Substring($ProgressEnd.Length) }
            Clear-Progress
            Write-Host $line; Add-Content -LiteralPath $log -Value $line -Encoding UTF8
        }
        $code = $LASTEXITCODE
    } catch {
        $code = 1; Clear-Progress
        Write-Host "$_" -ForegroundColor Red; Add-Content -LiteralPath $log -Value "error: $_" -Encoding UTF8
    } finally { Pop-Location; $ErrorActionPreference = $previous; Remove-Item Env:\BASTION_PROGRESS_PARENT }
    Clear-Progress
    if ($last) { Write-Host "中斷時的進度：$last"; Add-Content -LiteralPath $log -Value "中斷時的進度：$last" -Encoding UTF8 }
    if ($code -eq 0) { Write-Host '完成。' -ForegroundColor Green; return $code }
    if ($NotStarted -contains $code) { Write-Host "沒有開始（exit $code），原因在上面；沒有 BUG.md。" -ForegroundColor Yellow; return $code }
    Write-Host "失敗（exit $code）。" -ForegroundColor Red
    $new = @(Get-BugReports | Where-Object { $before -notcontains $_ })
    if ($new.Count -eq 0) {
        $wall = [string][math]::Round(((Get-Date) - $started).TotalSeconds)
        $global:LASTEXITCODE = 1
        try {
            Invoke-Native { & $Py -X utf8 -B (Join-Path $Sim 'tools\write_bug_report.py') --log $log --exit-code $code --wall-seconds $wall --out-root $BugRoot 2>&1 } | Out-Null
        } catch { Write-Host "$_" -ForegroundColor Red }
        $new = @(Get-BugReports | Where-Object { $before -notcontains $_ })
    }
    if ($new.Count -gt 0) {
        foreach ($n in $new) { Write-Host "失敗原因：$($n.Split('|')[0])" -ForegroundColor Yellow }
        Write-Host '用選項 6 把它帶回本機。' -ForegroundColor Yellow
    } else { Write-Host '連 BUG.md 都寫不出來；選項 6 仍會帶回這一步日誌的最後 200 行。' -ForegroundColor Red }
    return $code
}

# Checks before options 3 and 4. Lists what is wrong and changes nothing.
function Test-Ready([int]$MinFreeGB) {
    $problems = @()
    $global:LASTEXITCODE = 1
    # Same rule as the runner (adapter/provenance.py): lab-reports/ may differ.
    $dirty = @(Invoke-Native { & git -C $Repo -c core.quotepath=false status --porcelain -- . ':(exclude)lab-reports' 2>&1 } | ForEach-Object { "$_" })
    if ($LASTEXITCODE -ne 0) { $problems += '讀不到 git 狀態：'; $problems += $dirty }
    elseif ($dirty.Count -gt 0) {
        $problems += '程式資料夾有改動，執行會被拒絕。請先確認這些檔案要不要留（選單不會幫你還原）：'
        $problems += $dirty
    }
    $on = Get-GitText @('-C', $Repo, 'symbolic-ref', '-q', '--short', 'HEAD')
    if ($on -like 'lab/*') { $problems += "目前停在結果分支 $on，不是程式版本，續跑會被拒絕。請先用選項 7 切回原本的 tag。" }
    $free = [math]::Round((Get-PSDrive -Name ([IO.Path]::GetPathRoot($Outputs).Substring(0,1))).Free / 1GB)
    if ($free -lt $MinFreeGB) { $problems += "輸出磁碟只剩約 $free GB，需要 $MinFreeGB GB 以上。" }
    # Only this program's own processes: any Unreal world, and Python started from this folder.
    $left = @(Get-Process -Name 'BastionSim*', 'python*' -ErrorAction SilentlyContinue |
        Where-Object { $_.ProcessName -like 'BastionSim*' -or ($_.Path -and $_.Path.StartsWith("$Sim\", [StringComparison]::OrdinalIgnoreCase)) })
    if ($left.Count -gt 0) {
        $problems += '還有上次留下的程序，請先在工作管理員結束它們：'
        $problems += @($left | ForEach-Object { "  $($_.ProcessName)（PID $($_.Id)）" })
    }
    if ($problems.Count -eq 0) { return $true }
    Write-Host '還不能開始：' -ForegroundColor Red
    foreach ($p in $problems) { Write-Host "  $p" -ForegroundColor Red }
    return $false
}

function Show-Header {
    Clear-Host
    $tag = Get-GitText @('-C', $Repo, 'describe', '--tags', '--always')
    Write-Host '============================================================' -ForegroundColor Cyan
    Write-Host '  BASTION 實驗室選單' -ForegroundColor Cyan
    Write-Host "  程式版本：$tag" -ForegroundColor Cyan
    Write-Host "  資料夾：$Repo" -ForegroundColor Cyan
    $s = Get-State
    if ($s.benchmark) { Write-Host "  最近的跑分：$($s.benchmark)" }
    if ($s.acceptance_run) { Write-Host "  最近的驗收執行：$($s.acceptance_run)" }
    Write-Host '============================================================' -ForegroundColor Cyan
}

function Step-Environment {
    Write-Host '檢查並補齊環境（已安裝且雜湊正確的會跳過；缺的會下載）。'
    $p = Join-Path $Sim 'tools\Ensure-LabEnvironment.ps1'
    $previous = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & powershell -NoProfile -ExecutionPolicy Bypass -File $p; $code = $LASTEXITCODE } finally { $ErrorActionPreference = $previous }
    if ($code -eq 0) { Write-Host '環境全部通過。' -ForegroundColor Green }
    else { Write-Host '環境還有項目沒通過，請看上面標「錯誤」或「缺少」的行（結果也寫在 Simulation\.setup-cache\environment-check.json）。' -ForegroundColor Yellow }
}

# The tool itself gives back the old result when hardware, runtime and rules are unchanged; -Force measures again.
function Step-Benchmark([switch]$Force) {
    if (-not (Require-Python)) { return $false }
    Write-Host '硬體跑分：硬體沒變就沿用上次的結果（幾秒），否則重新量測（目標 5 分鐘以內，第一次還要先錄封包）。重新量測前請在工作管理員確認沒有殘留的 BastionSim-Win64-Shipping.exe 或 python.exe。'
    $base = Join-Path $Outputs ('bench-' + (Stamp)); $out = $base; $n = 1
    while (Test-Path -LiteralPath $out) { $n++; $out = "$base-$n" }  # two starts in the same second
    $toolArgs = @('Simulation\tools\benchmark_hardware.py', '--output', $out)
    if ($Force) { $toolArgs += '--force' }
    $code = Invoke-Py 'benchmark' $toolArgs
    if ($code -ne 0) { Set-StateValue 'benchmark' ''; return $false }  # an older result must not stand in for the failed one
    Set-StateValue 'benchmark' $out
    $b = Get-Content -LiteralPath (Join-Path $out 'benchmark.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    Write-Host ("建議設定：consumer_workers={0}  capture_capacity={1}  spool_capacity={2}  parallel_worlds={3}  瓶頸={4}" -f `
        $b.recommendations.consumer_workers, $b.recommendations.capture_capacity, $b.recommendations.spool_capacity, $b.recommendations.parallel_worlds, $b.recommendations.bottleneck) -ForegroundColor Green
    return $true
}

# Option 2: after an old result, offer to measure again.
function Step-BenchmarkMenu {
    if (-not (Step-Benchmark)) { return }
    $b = Get-Content -LiteralPath (Join-Path (Get-Benchmark) 'benchmark.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($b.reused -and (Ask-YesNo "這是 $($b.reused.measured_at) 的結果。要強制重新量測嗎？")) { Step-Benchmark -Force | Out-Null }
}

function Get-Benchmark {
    $s = Get-State
    if ($s.benchmark -and (Test-Path -LiteralPath (Join-Path $s.benchmark 'benchmark.json'))) {
        return $s.benchmark
    }
    return $null
}

function Step-Acceptance {
    if (-not (Require-Python)) { return }
    if (-not (Test-Ready 60)) { return }
    if (-not (Step-Benchmark)) { return }  # a few seconds when nothing changed
    $bench = Get-Benchmark
    $b = Get-Content -LiteralPath (Join-Path $bench 'benchmark.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $free = [math]::Round((Get-PSDrive -Name ([IO.Path]::GetPathRoot($Outputs).Substring(0,1))).Free / 1GB)
    Write-Host ''
    Write-Host 'v1 驗收：5 顆觀測者 × 50 個目標、3 小時模擬、含影像。'
    Write-Host '流程：產生情境 → 3 小時執行（牆鐘時間視硬體而定，可能數小時）→ 理想層對照 → 影像幾何驗證 → 驗收報告。'
    Write-Host "使用跑分：$bench"
    Write-Host "輸出磁碟剩餘：約 $free GB"
    Write-Host '執行期間請不要讓電腦睡眠；中途中斷可以用選項 4 續跑。'
    if (-not (Ask-YesNo '開始？')) { return }
    if (Ask-YesNo '要暫時關閉睡眠（交流電）嗎？完成後請到電源設定改回') {
        Invoke-Native { & powercfg /change standby-timeout-ac 0 2>&1 } | Out-Null
        Write-Host '已關閉交流電睡眠。' -ForegroundColor DarkGray
    }
    $id = 'acceptance-' + (Stamp)
    $scenarioDir = Join-Path $Outputs "$id-scenario"
    $run = Join-Path $Outputs "$id-run"
    $ideal = Join-Path $Outputs "$id-ideal"
    Set-StateValue 'acceptance_run' $run
    Set-StateValue 'acceptance_ideal' $ideal
    Write-Host '[1/5] 產生驗收情境' -ForegroundColor Cyan
    if ((Invoke-Py 'scenario' @('Simulation\tools\build_scenario.py', '--spec', $Spec, '--output', $scenarioDir)) -ne 0) { return }
    Write-Host '[2/5] 3 小時執行（含影像）' -ForegroundColor Cyan
    $code = Invoke-Py 'acceptance-run' @('Simulation\tools\run_autonomous_world.py', '--scenario', (Join-Path $scenarioDir 'scenario.json'),
        '--output', $run, '--duration', "$AcceptanceSeconds", '--config', (Join-Path $bench 'run-config-recommended.json'),
        '--capture-capacity', "$($b.recommendations.capture_capacity)", '--spool-capacity', "$($b.recommendations.spool_capacity)")
    if ($code -ne 0) { Write-Host '執行沒有完成。若是中斷（停電、當機），用選項 4 續跑；若是錯誤，用選項 6 帶回 BUG.md。' -ForegroundColor Yellow; return }
    Finish-Acceptance $run $ideal $bench
}

function Finish-Acceptance([string]$Run, [string]$Ideal, [string]$Bench) {
    Write-Host '[3/5] 理想層對照（不渲染，幾十秒）' -ForegroundColor Cyan
    if (-not (Test-Path -LiteralPath $Ideal)) {
        if ((Invoke-Py 'ideal' @('Simulation\tools\run_ideal_measurements.py', '--scenario', (Join-Path $Run 'scenario.json'),
            '--trajectory', (Join-Path $Run 'native\trajectory.bin'), '--output', $Ideal, '--duration', "$AcceptanceSeconds")) -ne 0) { return }
    }
    Write-Host '[4/5] 影像幾何驗證（像素誤差、進出畫面的時間、條紋長度；不渲染，幾分鐘）' -ForegroundColor Cyan
    if ((Invoke-Py 'image-geometry' @('Simulation\tools\verify_image_geometry.py', '--run', $Run)) -ne 0) {
        Write-Host '影像幾何驗證沒有通過或跑不完，驗收報告照樣產生；原因看上面與 geometry-report.md。' -ForegroundColor Yellow
    }
    Write-Host '[5/5] 驗收報告' -ForegroundColor Cyan
    $args4 = @('Simulation\tools\summarize_run.py', '--run', $Run, '--ideal', $Ideal)
    if ($Bench) { $args4 += @('--benchmark', (Join-Path $Bench 'benchmark.json')) }
    if ((Invoke-Py 'report' $args4) -ne 0) { return }
    Write-Host "驗收報告：$(Join-Path $Run 'acceptance-report.md')" -ForegroundColor Green
    Write-Host '接著用選項 6 把結果帶回本機。'
}

function Step-Resume {
    if (-not (Require-Python)) { return }
    $s = Get-State
    if (-not $s.acceptance_run -or -not (Test-Path -LiteralPath $s.acceptance_run)) { Write-Host '找不到要續跑的驗收執行（請先用選項 3 開始）。' -ForegroundColor Yellow; return }
    $m = Join-Path $s.acceptance_run 'manifest.json'
    if ((Test-Path -LiteralPath $m) -and ((Get-Content -LiteralPath $m -Raw -Encoding UTF8 | ConvertFrom-Json).status -eq 'completed')) {
        Write-Host '這次執行已經完成，直接補做理想層、影像幾何驗證與報告。'
        if (-not (Test-Ready 20)) { return }
    } elseif (-not (Test-Path -LiteralPath (Join-Path $s.acceptance_run 'resume-inputs.json'))) {
        Write-Host '這次沒有開始，請用選項 3 重新執行。' -ForegroundColor Yellow; return
    } else {
        if (-not (Test-Ready 20)) { return }
        Write-Host "續跑：$($s.acceptance_run)"
        if (-not (Ask-YesNo '開始續跑？')) { return }
        if ((Invoke-Py 'resume' @('Simulation\tools\run_autonomous_world.py', '--resume', $s.acceptance_run)) -ne 0) { return }
    }
    Finish-Acceptance $s.acceptance_run $s.acceptance_ideal (Get-Benchmark)
}

function Step-FullChecks {
    if (-not (Require-Python)) { return }
    Write-Host '實驗室完整版驗證（本機只跑過縮小版）：跑分（重複性、和完整掃描比較、5 分鐘以內）約 40 分鐘、多世界、續跑。失敗不影響驗收結果。'
    if (-not (Ask-YesNo '開始？')) { return }
    Invoke-Py 'verify-benchmark-full' @('Simulation\tools\verify_benchmark.py', '--full', '--report', (Join-Path $Outputs 'lab-verify-benchmark.json')) | Out-Null
    Invoke-Py 'verify-multi-world-full' @('Simulation\tools\verify_multi_world.py', '--full', '--report', (Join-Path $Outputs 'lab-verify-multi-world.json')) | Out-Null
    Invoke-Py 'verify-resume' @('Simulation\tools\verify_resume.py', '--report', (Join-Path $Outputs 'lab-verify-resume.json')) | Out-Null
    Set-StateValue 'full_checks' (Stamp)
}

# Run git, show its output, return its exit code (non-zero when git cannot be started).
function Invoke-Git([string[]]$GitArgs) {
    $global:LASTEXITCODE = 1
    Invoke-Native { & git @GitArgs 2>&1 } | ConvertTo-Text | ForEach-Object { Write-Host "  $_" }
    return $LASTEXITCODE
}

function Get-GitText([string[]]$GitArgs) {
    $global:LASTEXITCODE = 1
    return (@(Invoke-Native { & git @GitArgs 2>$null }) -join "`n").Trim()
}

# The last 200 lines of the newest log of each step.
function Copy-LogTails([string]$Destination) {
    $newest = @(Get-ChildItem -LiteralPath $Logs -Filter '*.log' -ErrorAction SilentlyContinue |
        Where-Object { $_.BaseName -match '^.+-\d{8}-\d{6}$' } | Group-Object { $_.BaseName -replace '-\d{8}-\d{6}$', '' } |
        ForEach-Object { $_.Group | Sort-Object Name | Select-Object -Last 1 })
    if ($newest.Count -eq 0) { return 0 }
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    foreach ($log in $newest) {
        $tail = @(Get-Content -LiteralPath $log.FullName -Tail 200 -Encoding UTF8)
        Write-Utf8 (Join-Path $Destination ($log.BaseName + '.txt')) (($tail -join "`n") + "`n")
    }
    return $newest.Count
}

# Commit lab-reports\ on top of HEAD without moving HEAD, the git index or any file: resuming needs the commit the run
# started from, and reports stay on disk until they are delivered. Returns the commit id, or '' after showing the error.
function New-ReportCommit([string]$Message = 'lab: v1 acceptance results') {
    $env:GIT_INDEX_FILE = Join-Path (Get-GitText @('rev-parse', '--absolute-git-dir')) 'bastion-lab-index'
    try {
        if ((Invoke-Git @('read-tree', 'HEAD')) -ne 0) { return '' }
        if ((Invoke-Git @('add', '-f', '--', 'lab-reports')) -ne 0) { return '' }
        $tree = Get-GitText @('write-tree')
        if ($LASTEXITCODE -ne 0) { Write-Host '  git write-tree 失敗'; return '' }
    } finally { Remove-Item Env:\GIT_INDEX_FILE }
    $identity = @()
    Get-GitText @('var', 'GIT_AUTHOR_IDENT') | Out-Null; $author = $LASTEXITCODE
    Get-GitText @('var', 'GIT_COMMITTER_IDENT') | Out-Null; $committer = $LASTEXITCODE
    if ($author -ne 0 -or $committer -ne 0) {
        Write-Host '這台電腦沒有設定 git 姓名與 email，這次提交用 BASTION Lab <lab@bastion.invalid>（不改電腦設定）。' -ForegroundColor DarkGray
        $identity = @('-c', 'user.name=BASTION Lab', '-c', 'user.email=lab@bastion.invalid')
    }
    $commitArgs = $identity + @('commit-tree', $tree, '-p', 'HEAD', '-m', $Message)
    $global:LASTEXITCODE = 1
    $out = @(Invoke-Native { & git @commitArgs 2>&1 } | ForEach-Object { "$_" })
    if ($LASTEXITCODE -ne 0) { $out | ForEach-Object { Write-Host "  $_" }; return '' }
    return [string]($out | Where-Object { $_ -match '^[0-9a-f]{40,64}$' } | Select-Object -Last 1)
}

# Push one commit to a branch and read the branch back: a successful push alone is not proof. The same commit id means
# every committed file arrived. Returns $true or $false.
function Send-Commit([string]$Commit, [string]$Branch) {
    if ((Invoke-Git @('push', 'origin', "${Commit}:refs/heads/$Branch")) -ne 0) { return $false }
    if ((Invoke-Git @('fetch', 'origin', "refs/heads/$Branch")) -eq 0 -and (Get-GitText @('rev-parse', 'FETCH_HEAD')) -eq $Commit) {
        $count = @((Get-GitText @('ls-tree', '-r', '--name-only', 'FETCH_HEAD', '--', 'lab-reports/')) -split "`n" | Where-Object { $_ }).Count
        Write-Host "  遠端 $Branch 的 lab-reports/ 有 $count 個檔。"
        return ($count -gt 0)
    }
    # git already noted the push as done; forget that, so the next attempt sends it again.
    Get-GitText @('update-ref', '-d', "refs/remotes/origin/$Branch") | Out-Null
    Write-Host "  遠端的 $Branch 和本機的提交不一致。"
    return $false
}

# Local lab/ branches with reports that no branch on GitHub contains (made by hand or by an older menu).
function Get-PendingBranches {
    return @((Get-GitText @('for-each-ref', '--format=%(refname:lstrip=2)', 'refs/heads/lab')) -split "`n" | Where-Object {
        $_ -and (Get-GitText @('ls-tree', '-r', '--name-only', "refs/heads/$_", '--', 'lab-reports/')) -and
        -not (Get-GitText @('for-each-ref', '--format=%(refname)', '--contains', "refs/heads/$_", 'refs/remotes/origin')) })
}

function Step-Package {
    Push-Location $Repo
    try {
        $s = Get-State
        # One new branch name per delivered package, also when another copy of the program already pushed one today
        # (the fetch shows it; offline, the push reports the problem).
        Get-GitText @('fetch', 'origin') | Out-Null
        $pending = @(Get-PendingBranches)
        $base = (Get-Date -Format 'yyyyMMdd') + '-v1-acceptance'
        $id = $base; $n = 1
        while (Get-GitText @('for-each-ref', '--format=%(refname)', "refs/heads/lab/$id", "refs/remotes/origin/lab/$id")) { $n++; $id = "$base-$n" }
        $branch = "lab/$id"
        $dest = Join-Path $BugRoot $id
        New-Item -ItemType Directory -Force -Path $dest | Out-Null
        $files = @()
        if ($s.acceptance_run) {
            foreach ($f in 'acceptance-report.md','acceptance-report.json','geometry-report.md','geometry-report.json','manifest.json','timing.json','validation.json','run-config.json') {
                $files += (Join-Path $s.acceptance_run $f)
            }
        }
        $bench = Get-Benchmark
        if ($bench) { $files += (Join-Path $bench 'benchmark.json') }
        $files += (Join-Path $Sim '.setup-cache\environment-check.json')
        foreach ($f in 'lab-verify-benchmark.json','lab-verify-multi-world.json','lab-verify-resume.json') { $files += (Join-Path $Outputs $f) }
        $copied = 0
        foreach ($f in $files) {
            if (Test-Path -LiteralPath $f) {
                $prefix = if ($f -like '*benchmark.json' -and $f -notlike '*lab-verify*') { 'bench-' } else { '' }
                Copy-Item -LiteralPath $f -Destination (Join-Path $dest ($prefix + [IO.Path]::GetFileName($f))) -Force; $copied++
            }
        }
        $tails = Copy-LogTails (Join-Path $dest 'logs')
        # BUG.md reports written by failed steps
        $bugs = @(Get-ChildItem -LiteralPath $BugRoot -Recurse -Filter 'BUG.md' -ErrorAction SilentlyContinue)
        if ($copied + $tails + $bugs.Count + $pending.Count -eq 0) { Write-Host '沒有可帶回的檔案。' -ForegroundColor Yellow; return }
        $contents = @("version: $(Get-GitText @('describe', '--tags', '--always'))", "files: $copied", "log tails: $tails") + @($bugs | ForEach-Object { 'bug report: ' + $_.Directory.Name })
        Write-Utf8 (Join-Path $dest 'contents.txt') (($contents -join "`n") + "`n")
        Write-Host "已複製 $copied 個檔和 $tails 份日誌結尾到 $dest；另有 $($bugs.Count) 份 BUG.md 在 lab-reports\ 底下。" -ForegroundColor Green
        Write-Host "接著會把 lab-reports\ 推到 GitHub 的新分支 $branch（只有小檔，不含影像；不會切換目前的程式版本）。"
        if ($pending.Count -gt 0) { Write-Host "以前沒推上去的分支也會一起推：$($pending -join '、')" -ForegroundColor Yellow }
        if (-not (Ask-YesNo '要現在推送嗎？')) { return }
        $failed = @()
        $commit = New-ReportCommit
        if (-not $commit) { $failed += "$branch（提交失敗，沒有推送）" }
        elseif (-not (Send-Commit $commit $branch)) { $failed += $branch }
        foreach ($p in $pending) { if (-not (Send-Commit (Get-GitText @('rev-parse', "refs/heads/$p")) $p)) { $failed += $p } }
        if ($failed.Count -gt 0) {
            Write-Host "沒有全部推上去，失敗的是：$($failed -join '、')。原因看上面的訊息（常見：還沒 gh auth login、沒有網路）。檔案都還在這台電腦上，排除原因後再選一次 6。" -ForegroundColor Red
            return
        }
        Write-Host "已推上 $((@($branch) + $pending) -join '、')，回到本機告訴 Claude 去讀它。" -ForegroundColor Green
    } finally { Pop-Location }
}

# -Job: no questions. The tool has the time limit, the disk guard and the BUG.md; Invoke-Py adds the log and the progress line.
function Invoke-LabJob([string]$Name, [bool]$StartOver) {
    if (-not (Require-Python)) { return 2 }
    if (-not (Test-Ready 20)) { return 2 }
    $jobArgs = @('Simulation\tools\run_lab_job.py', $Name)
    if ($StartOver) { $jobArgs += '--restart' }
    return (Invoke-Py "job-$Name" $jobArgs @(2))
}

# -Send: no questions. Pushes lab-reports\ to a new branch and reads it back. Jobs whose runner was killed get their BUG.md first.
function Send-LabReports {
    Push-Location $Repo
    try {
        if (Test-Path -LiteralPath $Py) { Invoke-Native { & $Py -X utf8 -B (Join-Path $Sim 'tools\run_lab_job.py') --collect 2>&1 } | ConvertTo-Text | ForEach-Object { Write-Host "  $_" } }
        if (@(Get-ChildItem -LiteralPath $BugRoot -Recurse -File -ErrorAction SilentlyContinue).Count -eq 0) { Write-Host '沒有可帶回的檔案。' -ForegroundColor Yellow; return 2 }
        if ((Invoke-Git @('fetch', 'origin')) -ne 0) { Write-Host '連不上 GitHub，沒有推送。檢查網路，或執行 gh auth login 後再試一次。' -ForegroundColor Red; return 1 }
        $base = (Get-Date -Format 'yyyyMMdd') + '-jobs'; $id = $base; $n = 1
        while (Get-GitText @('for-each-ref', '--format=%(refname)', "refs/heads/lab/$id", "refs/remotes/origin/lab/$id")) { $n++; $id = "$base-$n" }
        $commit = New-ReportCommit 'lab: job results'
        if (-not $commit -or -not (Send-Commit $commit "lab/$id")) {
            Write-Host "沒有推上去：lab/$id。原因看上面的訊息；檔案都還在這台電腦上，排除原因後再執行一次。" -ForegroundColor Red
            return 1
        }
        Write-Host "已推上 lab/$id" -ForegroundColor Green
        return 0
    } finally { Pop-Location }
}

function Step-Update {
    Push-Location $Repo
    try {
        if ((Invoke-Git @('fetch', '--tags')) -ne 0) {
            Write-Host '抓不到 GitHub 上的新 tag，下面只有這台電腦已有的。請檢查網路，或執行 gh auth login 後再選一次 7。' -ForegroundColor Red
        }
        $tags = @((Get-GitText @('tag', '--list', 'run-*', '--sort=-creatordate')) -split "`n" | Where-Object { $_ } | Select-Object -First 5)
        if ($tags.Count -eq 0) { Write-Host '找不到 run-* tag。' -ForegroundColor Yellow; return }
        Write-Host '最近的 tag：'
        for ($i = 0; $i -lt $tags.Count; $i++) { Write-Host ("  [{0}] {1}" -f ($i + 1), $tags[$i]) }
        $pick = Read-Host '輸入編號切換（直接 Enter 取消）'
        if ($pick -match '^\d+$' -and [int]$pick -ge 1 -and [int]$pick -le $tags.Count) {
            if ((Invoke-Git @('switch', '--detach', $tags[[int]$pick - 1])) -ne 0) { Write-Host '沒有切換，仍是原本的版本。原因看上面的訊息，排除後再選一次 7。' -ForegroundColor Red; return }
            Write-Host '已切換。若 runtime 版本改了，請再跑一次選項 1。' -ForegroundColor Green
        }
    } finally { Pop-Location }
}

$menu = @(
    '[1] 環境檢查與安裝（第一次一定要跑；缺的會自動下載）',
    '[2] 硬體跑分（硬體沒變就沿用上次結果，也可以選擇重新量測）',
    '[3] v1 驗收：3 小時含影像（自動接著做理想層、影像幾何驗證與報告；沒跑過分或硬體變了會先跑分）',
    '[4] 續跑中斷的驗收／補做報告',
    '[5] 實驗室完整版驗證（可選，約 1–2 小時）',
    '[6] 打包結果並推回 GitHub（帶回本機）',
    '[7] 更新程式到其他 tag',
    '[0] 離開'
)

if ($Job -or $Send) {
    $code = 0
    if ($Job) { $code = Invoke-LabJob $Job $Restart.IsPresent }
    if ($Send) { $sent = Send-LabReports; if ($code -eq 0) { $code = $sent } }  # a failed job is sent too
    exit $code
}

while ($true) {
    Show-Header
    $menu | ForEach-Object { Write-Host "  $_" }
    $c = if ($Choice) { $Choice } else { Read-Host '請選擇' }
    $Choice = ''
    switch ($c) {
        '1' { Step-Environment }
        '2' { Step-BenchmarkMenu }
        '3' { Step-Acceptance }
        '4' { Step-Resume }
        '5' { Step-FullChecks }
        '6' { Step-Package }
        '7' { Step-Update }
        '0' { return }
        default { Write-Host '請輸入 0–7。' -ForegroundColor Yellow }
    }
    Read-Host '按 Enter 回到選單' | Out-Null
}
