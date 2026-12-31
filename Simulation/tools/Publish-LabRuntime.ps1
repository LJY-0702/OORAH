#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Tag,
    [string]$RuntimeDir = '',
    [string]$OutDir = '',
    [switch]$Upload
)

$ErrorActionPreference = 'Stop'

# Windows PowerShell 5.1 turns a native command's stderr into a terminating error under
# $ErrorActionPreference = 'Stop', even when redirected. Run native tools with 'Continue' and use $LASTEXITCODE.
function Invoke-Native([scriptblock]$Block) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Block } finally { $ErrorActionPreference = $previous }
}

# 解析路徑
$toolsDir = $PSScriptRoot
$simDir = [System.IO.Path]::GetFullPath((Join-Path $toolsDir '..'))
$repoDir = [System.IO.Path]::GetFullPath((Join-Path $simDir '..'))

if ([string]::IsNullOrEmpty($RuntimeDir)) {
    $RuntimeDir = Join-Path $simDir 'dist\runtime-autonomous-async-v8'
} else {
    if (-not [System.IO.Path]::IsPathRooted($RuntimeDir)) {
        $RuntimeDir = [System.IO.Path]::GetFullPath((Join-Path $repoDir $RuntimeDir))
    } else {
        $RuntimeDir = [System.IO.Path]::GetFullPath($RuntimeDir)
    }
}

if ([string]::IsNullOrEmpty($OutDir)) {
    $OutDir = Join-Path $simDir 'outputs\release'
} else {
    if (-not [System.IO.Path]::IsPathRooted($OutDir)) {
        $OutDir = [System.IO.Path]::GetFullPath((Join-Path $repoDir $OutDir))
    } else {
        $OutDir = [System.IO.Path]::GetFullPath($OutDir)
    }
}

Write-Host "Publish-LabRuntime: Tag = $Tag"
Write-Host "Runtime 目錄: $RuntimeDir"
Write-Host "輸出目錄: $OutDir"

# 確認 Windows 目錄存在
$windowsDir = Join-Path $RuntimeDir 'Windows'
if (-not (Test-Path -LiteralPath $windowsDir)) {
    throw "Runtime Windows 目錄不存在: $windowsDir"
}

# 確認 Shipping 執行檔存在
$shippingExe = Join-Path $windowsDir 'BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe'
if (-not (Test-Path -LiteralPath $shippingExe)) {
    throw "Shipping 執行檔不存在: $shippingExe"
}

Write-Host "[1/4] 計算 Shipping 執行檔 SHA-256..."
$exeSha256 = (Get-FileHash -LiteralPath $shippingExe -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Host "      BastionSim-Win64-Shipping.exe SHA-256: $exeSha256"

# 確保輸出目錄存在
if (-not (Test-Path -LiteralPath $OutDir)) {
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
}

$runtimeDirName = [System.IO.Path]::GetFileName($RuntimeDir.TrimEnd('\/'))
$zipName = "BASTION-runtime-$runtimeDirName-win64.zip"
$zipPath = Join-Path $OutDir $zipName

$lockFilePath = Join-Path (Join-Path $simDir 'dependencies') 'runtime.lock.json'
if ($Upload) {
    # -Upload never re-zips: Compress-Archive is not byte-reproducible, and the lock file committed in the tag
    # must describe exactly the uploaded asset. Use the zip made earlier and require its hash to match the lock.
    if (-not (Test-Path -LiteralPath $lockFilePath)) { throw "找不到 runtime.lock.json；請先不帶 -Upload 執行以打包並寫 lock 檔。" }
    $lockData = Get-Content -LiteralPath $lockFilePath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($lockData.tag -ne $Tag) { throw "lock 檔的 tag ($($lockData.tag)) 與 -Tag ($Tag) 不同。" }
    if ($lockData.asset -ne $zipName) { throw "lock 檔的 asset ($($lockData.asset)) 與預期檔名 ($zipName) 不同。" }
    if (-not (Test-Path -LiteralPath $zipPath)) { throw "找不到先前打包的壓縮檔: $zipPath（不要重新打包，否則雜湊會和 lock 檔不同）。" }
    $zipBytes = (Get-Item -LiteralPath $zipPath).Length
    $zipSha256 = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($zipSha256 -ne $lockData.sha256) { throw "壓縮檔 SHA-256 ($zipSha256) 與 lock 檔 ($($lockData.sha256)) 不同；停止上傳。" }
    if ($exeSha256 -ne $lockData.runtime_exe_sha256) { throw "執行檔 SHA-256 與 lock 檔不同；停止上傳。" }
    Write-Host "[2/4] 使用既有壓縮檔，雜湊與 lock 檔相符: $zipPath"
    Write-Host "[3/4] lock 檔不變（已提交於 tag）"
} else {
Write-Host "[2/4] 打包 $windowsDir -> $zipPath..."
Compress-Archive -Path $windowsDir -DestinationPath $zipPath -Force

$zipItem = Get-Item -LiteralPath $zipPath
$zipBytes = $zipItem.Length
$maxBytes = 2147483648L # 2 GiB

if ($zipBytes -gt $maxBytes) {
    throw "壓縮檔大小 ($zipBytes 位元組) 超過 GitHub Release 單一附件 2 GiB 上限 ($maxBytes 位元組)。"
}

$zipSha256 = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Host "      壓縮檔大小: $zipBytes 位元組 ($([math]::Round($zipBytes / 1MB, 2)) MB)"
Write-Host "      壓縮檔 SHA-256: $zipSha256"

$lockData = [ordered]@{
    schema_version     = 1
    tag                = $Tag
    asset              = $zipName
    bytes              = $zipBytes
    sha256             = $zipSha256
    runtime_dir        = $runtimeDirName
    runtime_exe_sha256 = $exeSha256
    install_to         = "Simulation/dist/$runtimeDirName"
}

$lockJson = $lockData | ConvertTo-Json -Depth 5
[System.IO.File]::WriteAllText($lockFilePath, $lockJson + "`n", (New-Object System.Text.UTF8Encoding($false)))
Write-Host "[3/4] 已寫入 lock 檔: Simulation/dependencies/runtime.lock.json"
}

if (-not $Upload) {
    Write-Host "[4/4] 打包完成（未指定 -Upload，不執行上傳）。"
    Write-Host ""
    Write-Host "下一步："
    Write-Host "  1. 提交 Simulation/dependencies/runtime.lock.json 並合併 PR 到 main。"
    Write-Host "  2. 建立並推送 tag '$Tag'："
    Write-Host "       git tag $Tag"
    Write-Host "       git push origin $Tag"
    Write-Host "  3. 以 -Upload 旗標重新執行發布腳本："
    Write-Host "       .\Simulation\tools\Publish-LabRuntime.ps1 -Tag $Tag -Upload"
    return
}

# 上傳模式
Write-Host "[4/4] 檢查 Git 狀態並上傳 Release 附件..."

# 確認 lock 檔已提交
$gitStatus = Invoke-Native { & git status --porcelain -- $lockFilePath 2>&1 }
if ($LASTEXITCODE -ne 0) {
    throw "git status 失敗: $gitStatus"
}
if ($gitStatus -and $gitStatus.ToString().Trim().Length -gt 0) {
    throw "runtime.lock.json 尚未提交 ($gitStatus)。請先提交並合併 PR 至 main 後再執行上傳。"
}

# 確認 tag 存在
$tagCheck = Invoke-Native { & git rev-parse $Tag 2>&1 }
if ($LASTEXITCODE -ne 0) {
    throw "Git tag '$Tag' 不存在 (git rev-parse 失敗: $tagCheck)。請先打 tag 並推送至遠端。"
}

# 透過 gh release 上傳
$notes = "BASTION Unreal runtime package for $Tag ($zipName)"
Write-Host "      檢查 GitHub Release '$Tag' 是否已存在..."
Invoke-Native { & gh release view $Tag 2>&1 } | Out-Null
if ($LASTEXITCODE -eq 0) {
    Write-Host "      Release '$Tag' 已存在，以 --clobber 上傳附件..."
    $ghOut = Invoke-Native { & gh release upload $Tag $zipPath --clobber 2>&1 }
    if ($LASTEXITCODE -ne 0) {
        throw "gh release upload 失敗: $ghOut"
    }
} else {
    Write-Host "      建立 prerelease '$Tag' 並上傳附件..."
    $ghOut = Invoke-Native { & gh release create $Tag $zipPath --prerelease --title $Tag --notes $notes 2>&1 }
    if ($LASTEXITCODE -ne 0) {
        $ghOut = Invoke-Native { & gh release upload $Tag $zipPath --clobber 2>&1 }
        if ($LASTEXITCODE -ne 0) {
            throw "gh release create/upload 失敗: $ghOut"
        }
    }
}

# 下載回暫存資料夾比對 SHA-256
Write-Host "      下載附件並驗證 SHA-256 完整性..."
$verifyDir = Join-Path $simDir '.setup-cache\verify-runtime'
if (-not (Test-Path -LiteralPath $verifyDir)) {
    New-Item -ItemType Directory -Path $verifyDir -Force | Out-Null
}

$ghDl = Invoke-Native { & gh release download $Tag -p $zipName -D $verifyDir --clobber 2>&1 }
if ($LASTEXITCODE -ne 0) {
    throw "gh release download 驗證下載失敗: $ghDl"
}

$downloadedFile = Join-Path $verifyDir $zipName
if (-not (Test-Path -LiteralPath $downloadedFile)) {
    throw "未找到下載的驗證檔案: $downloadedFile"
}

$dlSha256 = (Get-FileHash -LiteralPath $downloadedFile -Algorithm SHA256).Hash.ToLowerInvariant()
if ($dlSha256 -ne $zipSha256) {
    throw "SHA-256 驗證不符！原始雜湊: $zipSha256, 下載雜湊: $dlSha256。已保留 $downloadedFile 供檢查。"
}

Write-Host "[OK] Release 上傳並驗證成功！SHA-256 符合: $dlSha256"
