@chcp 65001 >nul & @powershell -NoProfile -ExecutionPolicy Bypass -Command "$t = [IO.File]::ReadAllText('%~f0', [Text.Encoding]::UTF8); $i = $t.IndexOf('#PSSTART' + '#'); Invoke-Expression $t.Substring($i)" & @pause & @exit /b
rem BASTION lab setup: download this one file from the GitHub Release page and double-click it.
rem It installs the prerequisites (with your confirmation), downloads the program, makes a desktop shortcut
rem and opens the lab menu. The PowerShell part starts after the marker line below.
rem The command must stay on the FIRST line, as one line: with LF line endings cmd loses its place in the file after
rem the first line and would run fragments of the PowerShell part. The first line ends with exit, so nothing else is read.
#PSSTART#
$ErrorActionPreference = 'Stop'
$RepoName = 'LJY-0702/BASTION'
$Tag = 'run-20261224-v1-acceptance-4'

function Invoke-Native([scriptblock]$Block) {
    $previous = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $Block } finally { $ErrorActionPreference = $previous }
}
# Run a command and show what it prints as plain text (5.1 shows native stderr in red). Only the exit code says whether it failed.
function Invoke-Shown([scriptblock]$Block) {
    $global:LASTEXITCODE = 1
    Invoke-Native $Block | ForEach-Object {
        $line = "$_".TrimEnd()
        # winget draws bars and spinners; they are not messages
        if ($line -and $line -ne 'System.Management.Automation.RemoteException' -and $line -notmatch '[\u2580-\u259F]|^[\s\-\\|/]*$') { Write-Host "  $line" }
    }
}
function Ask-YesNo([string]$Question) { return ((Read-Host "$Question (Y/N)") -match '^[Yy]') }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}

Write-Host '============================================================' -ForegroundColor Cyan
Write-Host '  BASTION 實驗室安裝' -ForegroundColor Cyan
Write-Host "  版本 tag：$Tag" -ForegroundColor Cyan
Write-Host '============================================================' -ForegroundColor Cyan

# 1. Prerequisites: Git, GitHub CLI, PowerShell 7 (installed with winget only after you agree)
$needs = @()
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { $needs += @{ Name = 'Git'; Id = 'Git.Git' } }
if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { $needs += @{ Name = 'GitHub CLI'; Id = 'GitHub.cli' } }
if (-not (Get-Command pwsh -ErrorAction SilentlyContinue)) { $needs += @{ Name = 'PowerShell 7'; Id = 'Microsoft.PowerShell' } }
if ($needs.Count -gt 0) {
    Write-Host ('缺少：' + (($needs | ForEach-Object { $_.Name }) -join '、')) -ForegroundColor Yellow
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Host '這台電腦沒有 winget，請手動安裝上面缺少的程式後再執行一次。' -ForegroundColor Red; return
    }
    if (Ask-YesNo '要用 winget 安裝嗎？（可能跳出系統管理員確認）') {
    foreach ($n in $needs) {
        Write-Host "安裝 $($n.Name)..."
        Invoke-Shown { & winget install --id $n.Id -e --source winget --accept-source-agreements 2>&1 }
        if ($LASTEXITCODE -ne 0) { Write-Host "$($n.Name) 沒有裝好（winget exit $LASTEXITCODE）。原因看上面的訊息；請手動安裝，或再執行一次這個檔案。" -ForegroundColor Red }
    }
    Refresh-Path
    }
    # Git and the GitHub CLI are required to download; PowerShell 7 is reported later by the environment check.
    if (-not (Get-Command git -ErrorAction SilentlyContinue) -or -not (Get-Command gh -ErrorAction SilentlyContinue)) {
        Write-Host '還找不到 git 或 gh（剛安裝的話請關閉視窗後重新雙擊這個檔案；沒安裝請先手動安裝）。' -ForegroundColor Yellow; return
    }
    if (-not (Get-Command pwsh -ErrorAction SilentlyContinue)) { Write-Host '注意：沒有 PowerShell 7，部分環境安裝步驟會失敗，環境檢查會列出來。' -ForegroundColor Yellow }
}

# 2. GitHub login (the repository is private)
Invoke-Native { & gh auth status 2>&1 } | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host '需要登入 GitHub（會開瀏覽器）。帳號要能看到 LJY-0702/BASTION。' -ForegroundColor Yellow
    Invoke-Native { & gh auth login --hostname github.com --git-protocol https --web }  # you answer it, so it gets the console itself
    Invoke-Native { & gh auth status 2>&1 } | Out-Null
    if ($LASTEXITCODE -ne 0) { Write-Host '登入沒有完成，請再執行一次這個檔案。' -ForegroundColor Red; return }
}
Invoke-Shown { & gh auth setup-git 2>&1 }
if ($LASTEXITCODE -ne 0) { Write-Host 'git 不能用 GitHub 的登入（gh auth setup-git 失敗）。原因看上面的訊息，排除後再執行一次這個檔案。' -ForegroundColor Red; return }

# 3. Download or update the program
$default = 'C:\BASTION'
$dir = Read-Host "安裝位置（直接 Enter 用 $default；需要 100 GB 以上空間）"
if (-not $dir) { $dir = $default }
if (Test-Path -LiteralPath (Join-Path $dir '.git')) {
    Write-Host "已有程式，更新到 $Tag..."
    Invoke-Shown { & git -C $dir fetch --tags 2>&1 }
    if ($LASTEXITCODE -ne 0) { Write-Host '更新失敗，程式還是原本的版本。原因看上面的訊息；請檢查網路後再執行一次這個檔案。' -ForegroundColor Red; return }
} else {
    if ((Test-Path -LiteralPath $dir) -and @(Get-ChildItem -LiteralPath $dir -Force).Count -gt 0) {
        Write-Host "$dir 已存在而且不是空的，請換一個位置。" -ForegroundColor Red; return
    }
    Write-Host "下載程式到 $dir..."
    Invoke-Shown { & gh repo clone $RepoName $dir 2>&1 }
    if ($LASTEXITCODE -ne 0) { Write-Host '下載失敗。原因看上面的訊息；請確認帳號能看到 LJY-0702/BASTION、網路正常，再執行一次這個檔案。' -ForegroundColor Red; return }
}
Invoke-Shown { & git -C $dir switch --detach $Tag 2>&1 }
if ($LASTEXITCODE -ne 0) { Write-Host "切換到 $Tag 失敗。原因看上面的訊息；若說有檔案被改過，先把那些檔案移到別處，再執行一次這個檔案。" -ForegroundColor Red; return }

# 4. Desktop shortcut to the lab menu
$lnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'BASTION Lab.lnk'
$shell = New-Object -ComObject WScript.Shell
$sc = $shell.CreateShortcut($lnk)
$sc.TargetPath = Join-Path $dir 'BASTION-Lab.cmd'
$sc.WorkingDirectory = $dir
$sc.Save()
Write-Host "已在桌面建立捷徑「BASTION Lab」。之後雙擊它就能打開選單。" -ForegroundColor Green

# 5. Open the menu, starting with the environment check
Write-Host '打開選單，先做環境檢查與安裝（選項 1）...'
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $dir 'Simulation\tools\lab\Lab-Menu.ps1') -Choice 1
