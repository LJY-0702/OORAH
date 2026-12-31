#requires -Version 5.1
[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [string]$OutputDisk = '',
    [int]$MinFreeGB = 60,
    [string]$Repository = 'LJY-0702/BASTION'
)

$ErrorActionPreference = 'Stop'

# Windows PowerShell 5.1 turns a native command's stderr into a terminating error under
# $ErrorActionPreference = 'Stop', even when redirected. Run native tools with 'Continue' and use $LASTEXITCODE.
function Invoke-Native([scriptblock]$Block) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Block } finally { $ErrorActionPreference = $previous }
}

# 解析基礎目錄
$toolsDir = $PSScriptRoot
$simDir = [System.IO.Path]::GetFullPath((Join-Path $toolsDir '..'))
$repoDir = [System.IO.Path]::GetFullPath((Join-Path $simDir '..'))
$cacheDir = Join-Path $simDir '.setup-cache'
$downloadsDir = Join-Path $cacheDir 'downloads'

if (-not (Test-Path -LiteralPath $cacheDir)) {
    New-Item -ItemType Directory -Path $cacheDir -Force | Out-Null
}
if (-not (Test-Path -LiteralPath $downloadsDir)) {
    New-Item -ItemType Directory -Path $downloadsDir -Force | Out-Null
}

if ([string]::IsNullOrEmpty($OutputDisk)) {
    $OutputDisk = Join-Path $simDir 'outputs'
} else {
    if (-not [System.IO.Path]::IsPathRooted($OutputDisk)) {
        $OutputDisk = [System.IO.Path]::GetFullPath((Join-Path $repoDir $OutputDisk))
    } else {
        $OutputDisk = [System.IO.Path]::GetFullPath($OutputDisk)
    }
}

$items = New-Object System.Collections.Generic.List[object]
$totalItems = 14
$itemIndex = 0
$currentItemName = ''

function Report-Item($name, $status, $detail) {
    $items.Add([ordered]@{
        name   = $name
        status = $status
        detail = $detail
    })
    $pct = "$([math]::Round(($itemIndex / $totalItems) * 100))%"
    if ($status -eq 'ok') {
        Write-Host "[$itemIndex/$totalItems $pct] $name：OK，跳過"
    } elseif ($status -eq 'installed') {
        Write-Host "[$itemIndex/$totalItems $pct] $name：已安裝"
    } elseif ($status -eq 'missing') {
        Write-Host "[$itemIndex/$totalItems $pct] $name：缺少：$detail"
    } else {
        Write-Host "[$itemIndex/$totalItems $pct] $name：錯誤：$detail" -ForegroundColor Red
    }
}

function Save-ReportAndHalt($fatalItemName, $fatalError) {
    $items.Add([ordered]@{
        name   = $fatalItemName
        status = 'error'
        detail = $fatalError
    })
    $pct = "$([math]::Round(($itemIndex / $totalItems) * 100))%"
    Write-Host "[$itemIndex/$totalItems $pct] $fatalItemName：錯誤：$fatalError" -ForegroundColor Red

    $missingList = @($items | Where-Object { $_.status -eq 'missing' } | ForEach-Object { $_.name })
    $report = [ordered]@{
        checked_utc = [DateTime]::UtcNow.ToString('o')
        check_only  = [bool]$CheckOnly
        items       = $items.ToArray()  # @(List[object]) fails on Windows PowerShell 5.1
        missing     = @($missingList)
        ok          = $false
    }
    $json = $report | ConvertTo-Json -Depth 5
    $reportPath = Join-Path $cacheDir 'environment-check.json'
    [System.IO.File]::WriteAllText($reportPath, $json + "`n", (New-Object System.Text.UTF8Encoding($false)))
    exit 1
}

function Assert-FileHash($filePath, $expectedHash, $description) {
    if (-not (Test-Path -LiteralPath $filePath)) {
        return $false
    }
    $actualHash = (Get-FileHash -LiteralPath $filePath -Algorithm SHA256).Hash.ToLowerInvariant()
    $expectedLower = $expectedHash.ToLowerInvariant()
    if ($actualHash -ne $expectedLower) {
        $msg = "雜湊不符！$description ($filePath)。期望: $expectedLower, 實際: $actualHash。已保留檔案供檢查，不重新下載、不覆蓋。"
        Save-ReportAndHalt $currentItemName $msg
    }
    return $true
}

# Fetches one asset of a release (the repository is private, so gh must be logged in). The file is put in place only when its hash
# is right; until then it is called .partial, and the next try overwrites it. Returns what went wrong, or nothing.
function Get-ReleaseFile($tag, $asset, $target, $sha256) {
    New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
    $partial = "$target.partial"
    $out = Invoke-Native { & gh release download $tag -R $Repository -p $asset -O $partial --clobber 2>&1 }
    if ($LASTEXITCODE -ne 0) { return "gh release download 失敗（$tag 的 $asset）: $out" }
    $actual = (Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $sha256) { return "下載的檔案雜湊不符（$tag 的 $asset）。期望: $sha256, 實際: $actual。檔案留在 $partial" }
    Move-Item -LiteralPath $partial -Destination $target
}

function Invoke-SetupWithPwsh($scriptPath) {
    if (-not $pwshCmd) {
        return [ordered]@{ Success = $false; Error = "找不到 pwsh；執行 $scriptPath 需要 PowerShell 7" }
    }
    $out = Invoke-Native { & pwsh -NoProfile -ExecutionPolicy Bypass -File $scriptPath 2>&1 }
    if ($LASTEXITCODE -ne 0) {
        return [ordered]@{ Success = $false; Error = "Setup 執行失敗 (結束代碼 $LASTEXITCODE): $out" }
    }
    return [ordered]@{ Success = $true; Error = $null }
}

# (a) 系統工具檢查：只報錯，不安裝
# 1. PowerShell 7
$itemIndex++
$currentItemName = "PowerShell 7"
$pwshCmd = Get-Command 'pwsh' -ErrorAction SilentlyContinue
if ($pwshCmd) {
    Report-Item $currentItemName 'ok' "pwsh 存在"
} else {
    $detail = "找不到 pwsh。請安裝 PowerShell 7。"
    Report-Item $currentItemName $(if ($CheckOnly) { 'missing' } else { 'error' }) $detail
}

# 2. Git
$itemIndex++
$currentItemName = "Git"
$gitCmd = Get-Command 'git' -ErrorAction SilentlyContinue
if ($gitCmd) {
    $gitVer = (Invoke-Native { & git --version 2>&1 }).ToString().Trim()
    Report-Item $currentItemName 'ok' $gitVer
} else {
    Report-Item $currentItemName $(if ($CheckOnly) { 'missing' } else { 'error' }) "git 未安裝或不在 PATH 中"
}

# 3. GitHub CLI (gh)
$itemIndex++
$currentItemName = "GitHub CLI (gh)"
$ghCmd = Get-Command 'gh' -ErrorAction SilentlyContinue
if (-not $ghCmd) {
    Report-Item $currentItemName $(if ($CheckOnly) { 'missing' } else { 'error' }) "gh 未安裝或不在 PATH 中"
} else {
    $ghAuth = Invoke-Native { & gh auth status 2>&1 }
    if ($LASTEXITCODE -eq 0) {
        Report-Item $currentItemName 'ok' "gh 已登入"
    } else {
        Report-Item $currentItemName $(if ($CheckOnly) { 'missing' } else { 'error' }) "gh 驗證失敗，請執行 'gh auth login'。輸出: $ghAuth"
    }
}

# (b) 輸出磁碟剩餘空間：只報錯
# 4. 輸出磁碟空間
$itemIndex++
$currentItemName = "輸出磁碟空間"
$diskRoot = [System.IO.Path]::GetPathRoot($OutputDisk)
try {
    $drive = New-Object System.IO.DriveInfo($diskRoot)
    $freeGB = [math]::Round($drive.AvailableFreeSpace / 1GB, 2)
    if ($freeGB -ge $MinFreeGB) {
        Report-Item $currentItemName 'ok' "剩餘 $freeGB GB (門檻 >= $MinFreeGB GB) 位於 $diskRoot"
    } else {
        Report-Item $currentItemName 'error' "磁碟空間不足：$diskRoot 剩餘 $freeGB GB (需要 >= $MinFreeGB GB)"
    }
} catch {
    Report-Item $currentItemName 'error' "無法取得磁碟空間: $($_.Exception.Message)"
}

# (c) Python embed
# 5. Python embed
$itemIndex++
$currentItemName = "Python embed"
$pyLockPath = Join-Path $simDir 'dependencies\python-runtime.lock.json'
if (-not (Test-Path -LiteralPath $pyLockPath)) {
    Report-Item $currentItemName 'error' "找不到 lock 檔: $pyLockPath"
} else {
    $pyLock = Get-Content -LiteralPath $pyLockPath -Raw | ConvertFrom-Json
    $pyFolder = Join-Path $cacheDir 'python313-embed'
    $pyExe = Join-Path $pyFolder 'python.exe'

    if (Assert-FileHash $pyExe $pyLock.python_exe_sha256 "Python 執行檔") {
        Report-Item $currentItemName 'ok' "python.exe 驗證通過 ($($pyLock.python_exe_sha256))"
    } elseif ($CheckOnly) {
        Report-Item $currentItemName 'missing' "python.exe 不存在 ($pyExe)"
    } else {
        $pct = "$([math]::Round(($itemIndex / $totalItems) * 100))%"
        Write-Host "[$itemIndex/$totalItems $pct] $currentItemName：缺少→下載中..."
        $pyZip = Join-Path $downloadsDir $pyLock.name
        if (-not (Assert-FileHash $pyZip $pyLock.sha256 "Python 壓縮包")) {
            Invoke-WebRequest -Uri $pyLock.url -OutFile $pyZip
            [void](Assert-FileHash $pyZip $pyLock.sha256 "剛下載的 Python 壓縮包")
        }
        if (-not (Test-Path -LiteralPath $pyFolder)) {
            New-Item -ItemType Directory -Path $pyFolder -Force | Out-Null
        }
        Expand-Archive -LiteralPath $pyZip -DestinationPath $pyFolder -Force

        $pthFile = Join-Path $pyFolder 'python313._pth'
        if (Test-Path -LiteralPath $pthFile) {
            $pthText = Get-Content -LiteralPath $pthFile -Raw
            if ($pthText -notmatch 'Lib\\site-packages') {
                [System.IO.File]::AppendAllText($pthFile, "`r`nLib\site-packages`r`n")
            }
        }

        [void](Assert-FileHash $pyExe $pyLock.python_exe_sha256 "解壓後的 python.exe")
        Report-Item $currentItemName 'installed' "已安裝 Python embed 至 $pyFolder"
    }
}

# 確保 pip.pyz 在需要時可用（固定版本與雜湊；下載失敗要說出來，否則後面的套件安裝只會報「找不到檔案」）
$pipPyz = Join-Path $cacheDir 'pip.pyz'
if ((-not (Test-Path -LiteralPath $pipPyz)) -and (-not $CheckOnly)) {
    $pipLock = Get-Content -LiteralPath (Join-Path $simDir 'dependencies\pip.lock.json') -Raw | ConvertFrom-Json
    $pipPartial = "$pipPyz.partial"
    try {
        Invoke-WebRequest -Uri $pipLock.url -OutFile $pipPartial -UseBasicParsing
        $pipHash = (Get-FileHash -LiteralPath $pipPartial -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($pipHash -ne $pipLock.sha256) { throw "雜湊不符（期望 $($pipLock.sha256)，實際 $pipHash）" }
        Move-Item -LiteralPath $pipPartial -Destination $pipPyz
    } catch {
        Write-Host "pip 下載失敗：$($pipLock.url)：$($_.Exception.Message)" -ForegroundColor Red
    }
}

# (d) GMAT、天文資料、環境素材、mask 解碼、schema 驗證器、FFmpeg
# 6. GMAT
$itemIndex++
$currentItemName = "GMAT"
$gmatLockPath = Join-Path $simDir 'dependencies\gmat-runtime.lock.json'
if (-not (Test-Path -LiteralPath $gmatLockPath)) {
    Report-Item $currentItemName 'error' "找不到 lock 檔: $gmatLockPath"
} else {
    $gmatLock = Get-Content -LiteralPath $gmatLockPath -Raw | ConvertFrom-Json
    $gmatInstall = Join-Path $simDir ($gmatLock.local_install.Replace('/', '\'))

    $allGmatOk = $true
    foreach ($prop in $gmatLock.binary_sha256.PSObject.Properties) {
        $binFile = Join-Path $gmatInstall ($prop.Name.Replace('/', '\'))
        if (-not (Assert-FileHash $binFile $prop.Value "GMAT 二進位檔 $($prop.Name)")) {
            $allGmatOk = $false
            break
        }
    }

    if ($allGmatOk) {
        Report-Item $currentItemName 'ok' "GMAT R2026a 二進位檔驗證通過 ($gmatInstall)"
    } elseif ($CheckOnly) {
        Report-Item $currentItemName 'missing' "GMAT 尚未安裝或缺少二進位檔"
    } else {
        $pct = "$([math]::Round(($itemIndex / $totalItems) * 100))%"
        Write-Host "[$itemIndex/$totalItems $pct] $currentItemName：缺少→下載中..."
        $setupRes = Invoke-SetupWithPwsh (Join-Path $toolsDir 'Setup-Gmat.ps1')
        if (-not $setupRes.Success) {
            $status = if (-not $pwshCmd) { 'missing' } else { 'error' }
            Report-Item $currentItemName $status $setupRes.Error
        } else {
            foreach ($prop in $gmatLock.binary_sha256.PSObject.Properties) {
                $binFile = Join-Path $gmatInstall ($prop.Name.Replace('/', '\'))
                [void](Assert-FileHash $binFile $prop.Value "安裝後的 GMAT 二進位檔 $($prop.Name)")
            }
            Report-Item $currentItemName 'installed' "GMAT R2026a 安裝完成"
        }
    }
}

# 7. 天文資料
$itemIndex++
$currentItemName = "天文資料"
$astroLockPath = Join-Path $simDir 'dependencies\astronomy.lock.json'
if (-not (Test-Path -LiteralPath $astroLockPath)) {
    Report-Item $currentItemName 'error' "找不到 lock 檔: $astroLockPath"
} else {
    $astroLock = Get-Content -LiteralPath $astroLockPath -Raw | ConvertFrom-Json
    $astroCache = Join-Path $cacheDir 'astronomy-wheels'
    $astropyDir = Join-Path $simDir '.setup-cache\python313-embed\Lib\site-packages\astropy'

    $allAstroOk = $true
    if (-not (Test-Path -LiteralPath $astropyDir)) {
        $allAstroOk = $false
    } else {
        foreach ($wheel in $astroLock.wheels) {
            $wPath = Join-Path $astroCache $wheel.filename
            if (-not (Assert-FileHash $wPath $wheel.sha256 "天文 wheel $($wheel.filename)")) {
                $allAstroOk = $false
                break
            }
        }
    }

    if ($allAstroOk) {
        Report-Item $currentItemName 'ok' "天文資料 wheel 與 astropy 套件驗證通過"
    } elseif ($CheckOnly) {
        Report-Item $currentItemName 'missing' "天文資料套件缺少"
    } else {
        $pct = "$([math]::Round(($itemIndex / $totalItems) * 100))%"
        Write-Host "[$itemIndex/$totalItems $pct] $currentItemName：缺少→下載中..."
        $setupRes = Invoke-SetupWithPwsh (Join-Path $toolsDir 'Setup-Astronomy.ps1')
        if (-not $setupRes.Success) {
            $status = if (-not $pwshCmd) { 'missing' } else { 'error' }
            Report-Item $currentItemName $status $setupRes.Error
        } else {
            foreach ($wheel in $astroLock.wheels) {
                $wPath = Join-Path $astroCache $wheel.filename
                [void](Assert-FileHash $wPath $wheel.sha256 "安裝後的天文 wheel $($wheel.filename)")
            }
            if (-not (Test-Path -LiteralPath $astropyDir)) {
                Save-ReportAndHalt $currentItemName "Setup-Astronomy.ps1 執行後未找到 astropy"
            }
            Report-Item $currentItemName 'installed' "天文資料套件安裝完成"
        }
    }
}

# 8. 環境素材：執行只需要 git 裡已轉換好的 environment-packages（git LFS）。原始素材只有開發時重建才需要，這裡不下載。
$itemIndex++
$currentItemName = "環境素材"
$badPackages = @()
foreach ($manifestFile in @(Get-ChildItem -Path (Join-Path $simDir 'environment-packages\*\package.json'))) {
    $package = Get-Content -LiteralPath $manifestFile.FullName -Raw | ConvertFrom-Json
    $assetFile = Join-Path $manifestFile.DirectoryName $package.asset
    if ((-not (Test-Path -LiteralPath $assetFile)) -or
        ((Get-FileHash -LiteralPath $assetFile -Algorithm SHA256).Hash.ToLowerInvariant() -ne $package.asset_sha256)) {
        $badPackages += $manifestFile.Directory.Name
    }
}
if ($badPackages.Count -eq 0) {
    Report-Item $currentItemName 'ok' "環境素材 packages 驗證通過"
} else {
    Report-Item $currentItemName 'error' "這些素材缺少或雜湊不符：$($badPackages -join ', ')。通常是 Git LFS 沒有下載，請在程式資料夾執行 git lfs install 與 git lfs pull"
}

# 9. 實驗室工作需要、但不在 git 裡的檔案（清單、雜湊與下載位置都在 lab-jobs.json）
$itemIndex++
$currentItemName = "星表檔"
$labFiles = (Get-Content -LiteralPath (Join-Path $toolsDir 'lab\lab-jobs.json') -Raw -Encoding UTF8 | ConvertFrom-Json).files
$fetched = @(); $absent = @(); $problems = @()
foreach ($file in $labFiles.PSObject.Properties.Value) {
    $target = [System.IO.Path]::GetFullPath($file.path.Replace('{sim}', $simDir))
    if (Assert-FileHash $target $file.sha256 "星表檔") { continue }
    if ($CheckOnly) { $absent += $target; continue }
    if (-not $ghCmd) { $problems += "下載 $target 需要 gh (GitHub CLI)"; continue }
    $pct = "$([math]::Round(($itemIndex / $totalItems) * 100))%"
    Write-Host "[$itemIndex/$totalItems $pct] $currentItemName：缺少→下載中..."
    $problem = Get-ReleaseFile $file.release.tag $file.release.asset $target $file.sha256
    if ($problem) { $problems += $problem } else { $fetched += $target }
}
if ($problems.Count -gt 0) {
    Report-Item $currentItemName 'error' ($problems -join '；')
} elseif ($absent.Count -gt 0) {
    Report-Item $currentItemName 'missing' "$($absent -join '、') 不存在"
} elseif ($fetched.Count -gt 0) {
    Report-Item $currentItemName 'installed' "已下載 $($fetched -join '、')"
} else {
    Report-Item $currentItemName 'ok' "星表檔驗證通過"
}

# 10. mask 解碼
$itemIndex++
$currentItemName = "mask 解碼"
$maskLockPath = Join-Path $simDir 'dependencies\mask-decoder.lock.json'
if (-not (Test-Path -LiteralPath $maskLockPath)) {
    Report-Item $currentItemName 'error' "找不到 lock 檔: $maskLockPath"
} else {
    $maskLock = Get-Content -LiteralPath $maskLockPath -Raw | ConvertFrom-Json
    $maskCache = Join-Path $cacheDir 'mask-decoder'
    $maskWheel = Join-Path $maskCache $maskLock.filename
    $pilDir = Join-Path $simDir '.setup-cache\python313-embed\Lib\site-packages\PIL'

    $maskOk = $false
    if ((Test-Path -LiteralPath $pilDir) -and (Assert-FileHash $maskWheel $maskLock.sha256 "Mask decoder wheel")) {
        $maskOk = $true
    }

    if ($maskOk) {
        Report-Item $currentItemName 'ok' "mask 解碼器 (Pillow $($maskLock.version)) 驗證通過"
    } elseif ($CheckOnly) {
        Report-Item $currentItemName 'missing' "mask 解碼器 (Pillow) 缺少"
    } else {
        $pct = "$([math]::Round(($itemIndex / $totalItems) * 100))%"
        Write-Host "[$itemIndex/$totalItems $pct] $currentItemName：缺少→下載中..."
        $setupRes = Invoke-SetupWithPwsh (Join-Path $toolsDir 'Setup-MaskDecoder.ps1')
        if (-not $setupRes.Success) {
            $status = if (-not $pwshCmd) { 'missing' } else { 'error' }
            Report-Item $currentItemName $status $setupRes.Error
        } else {
            [void](Assert-FileHash $maskWheel $maskLock.sha256 "安裝後的 mask decoder wheel")
            if (-not (Test-Path -LiteralPath $pilDir)) {
                Save-ReportAndHalt $currentItemName "Setup-MaskDecoder.ps1 執行後未找到 PIL"
            }
            Report-Item $currentItemName 'installed' "mask 解碼器安裝完成"
        }
    }
}

# 11. schema 驗證器
$itemIndex++
$currentItemName = "schema 驗證器"
$schemaLockPath = Join-Path $simDir 'dependencies\schema-validator.lock.json'
if (-not (Test-Path -LiteralPath $schemaLockPath)) {
    Report-Item $currentItemName 'error' "找不到 lock 檔: $schemaLockPath"
} else {
    $schemaLock = Get-Content -LiteralPath $schemaLockPath -Raw | ConvertFrom-Json
    $schemaCache = Join-Path $cacheDir 'schema-validator'
    $schemaArchive = Join-Path $schemaCache $schemaLock.filename
    $fastjsonInit = Join-Path $schemaCache 'installed\fastjsonschema\__init__.py'

    $schemaOk = $false
    if ((Test-Path -LiteralPath $fastjsonInit) -and (Assert-FileHash $schemaArchive $schemaLock.sha256 "Schema validator wheel")) {
        $schemaOk = $true
    }

    if ($schemaOk) {
        Report-Item $currentItemName 'ok' "schema 驗證器 (fastjsonschema $($schemaLock.version)) 驗證通過"
    } elseif ($CheckOnly) {
        Report-Item $currentItemName 'missing' "schema 驗證器缺少"
    } else {
        $pct = "$([math]::Round(($itemIndex / $totalItems) * 100))%"
        Write-Host "[$itemIndex/$totalItems $pct] $currentItemName：缺少→下載中..."
        $setupRes = Invoke-SetupWithPwsh (Join-Path $toolsDir 'Setup-ContractValidator.ps1')
        if (-not $setupRes.Success) {
            $status = if (-not $pwshCmd) { 'missing' } else { 'error' }
            Report-Item $currentItemName $status $setupRes.Error
        } else {
            [void](Assert-FileHash $schemaArchive $schemaLock.sha256 "安裝後的 schema validator wheel")
            if (-not (Test-Path -LiteralPath $fastjsonInit)) {
                Save-ReportAndHalt $currentItemName "Setup-ContractValidator.ps1 執行後未找到 fastjsonschema"
            }
            Report-Item $currentItemName 'installed' "schema 驗證器安裝完成"
        }
    }
}

# 12. FFmpeg
$itemIndex++
$currentItemName = "FFmpeg"
$ffmpegLockPath = Join-Path $simDir 'dependencies\ffmpeg.lock.json'
if (-not (Test-Path -LiteralPath $ffmpegLockPath)) {
    Report-Item $currentItemName 'error' "找不到 lock 檔: $ffmpegLockPath"
} else {
    $ffmpegLock = Get-Content -LiteralPath $ffmpegLockPath -Raw | ConvertFrom-Json
    $ffmpegFolder = Join-Path $cacheDir ('ffmpeg\' + [System.IO.Path]::GetFileNameWithoutExtension($ffmpegLock.name))
    $ffmpegExe = Join-Path $ffmpegFolder 'bin\ffmpeg.exe'

    if (Assert-FileHash $ffmpegExe $ffmpegLock.ffmpeg_exe_sha256 "FFmpeg 執行檔") {
        Report-Item $currentItemName 'ok' "FFmpeg 驗證通過 ($ffmpegExe)"
    } elseif ($CheckOnly) {
        Report-Item $currentItemName 'missing' "FFmpeg 未安裝 ($ffmpegExe)"
    } else {
        $pct = "$([math]::Round(($itemIndex / $totalItems) * 100))%"
        Write-Host "[$itemIndex/$totalItems $pct] $currentItemName：缺少→下載中..."
        $setupRes = Invoke-SetupWithPwsh (Join-Path $toolsDir 'Setup-VideoEncoder.ps1')
        if (-not $setupRes.Success) {
            $status = if (-not $pwshCmd) { 'missing' } else { 'error' }
            Report-Item $currentItemName $status $setupRes.Error
        } else {
            [void](Assert-FileHash $ffmpegExe $ffmpegLock.ffmpeg_exe_sha256 "安裝後的 FFmpeg 執行檔")
            Report-Item $currentItemName 'installed' "FFmpeg 安裝完成"
        }
    }
}

# (e) VC++ runtime：檢查 Unreal 需要的系統 DLL，失敗只報錯並印出官方網址，不安裝
# 13. VC++ runtime
$itemIndex++
$currentItemName = "VC++ runtime"
$missingDlls = @('msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll' |
    Where-Object { -not (Test-Path -LiteralPath (Join-Path ([Environment]::SystemDirectory) $_)) })
if ($missingDlls.Count -eq 0) {
    Report-Item $currentItemName 'ok' "系統 DLL 齊全"
} else {
    Report-Item $currentItemName $(if ($CheckOnly) { 'missing' } else { 'error' }) "缺少 $($missingDlls -join ', ')"
    Write-Host "微軟官方 VC++ 可轉散發套件下載頁：https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist"
    Write-Host "直接下載連結 (x64)：https://aka.ms/vs/17/release/vc_redist.x64.exe"
}

# (f) Unreal runtime：讀 runtime.lock.json 比對 exe 雜湊，缺少就 gh release download 比對 zip 雜湊後解壓比對 exe
# 14. Unreal runtime
$itemIndex++
$currentItemName = "Unreal runtime"
$runtimeLockPath = Join-Path $simDir 'dependencies\runtime.lock.json'
if (-not (Test-Path -LiteralPath $runtimeLockPath)) {
    Report-Item $currentItemName $(if ($CheckOnly) { 'missing' } else { 'error' }) "找不到 runtime.lock.json ($runtimeLockPath)。請先以 Publish-LabRuntime.ps1 打包並建立 Release。"
} else {
    $runtimeLock = Get-Content -LiteralPath $runtimeLockPath -Raw | ConvertFrom-Json
    $installToRel = $runtimeLock.install_to
    if ($installToRel.StartsWith('Simulation/')) {
        $installTo = Join-Path $repoDir ($installToRel.Replace('/', '\'))
    } else {
        $installTo = Join-Path $simDir ($installToRel.Replace('/', '\'))
    }
    $shippingExe = Join-Path $installTo 'Windows\BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe'

    if (Assert-FileHash $shippingExe $runtimeLock.runtime_exe_sha256 "BastionSim Shipping 執行檔") {
        Report-Item $currentItemName 'ok' "Unreal runtime 驗證通過 ($shippingExe)"
    } elseif ($CheckOnly) {
        Report-Item $currentItemName 'missing' "Unreal runtime 尚未安裝 ($shippingExe)"
    } else {
        $pct = "$([math]::Round(($itemIndex / $totalItems) * 100))%"
        Write-Host "[$itemIndex/$totalItems $pct] $currentItemName：缺少→下載中..."
        if (-not $ghCmd) {
            Report-Item $currentItemName 'error' "下載 Unreal runtime 需要 gh (GitHub CLI)"
        } else {
            $rtZip = Join-Path $downloadsDir $runtimeLock.asset
            if (-not (Assert-FileHash $rtZip $runtimeLock.sha256 "快取的 Unreal runtime 壓縮包")) {
                $dlOut = Invoke-Native { & gh release download $runtimeLock.tag -R $Repository -p $runtimeLock.asset -D $downloadsDir --clobber 2>&1 }
                if ($LASTEXITCODE -ne 0) {
                    Save-ReportAndHalt $currentItemName "gh release download 失敗: $dlOut"
                }
                [void](Assert-FileHash $rtZip $runtimeLock.sha256 "剛下載的 Unreal runtime 壓縮包")
            }
            if (-not (Test-Path -LiteralPath $installTo)) {
                New-Item -ItemType Directory -Path $installTo -Force | Out-Null
            }
            Expand-Archive -LiteralPath $rtZip -DestinationPath $installTo -Force
            [void](Assert-FileHash $shippingExe $runtimeLock.runtime_exe_sha256 "解壓後的 BastionSim Shipping 執行檔")
            Report-Item $currentItemName 'installed' "Unreal runtime 已安裝至 $installTo"
        }
    }
}

# 產出總結與 environment-check.json
$missingList = @($items | Where-Object { $_.status -eq 'missing' } | ForEach-Object { $_.name })
$allOk = @($items | Where-Object { $_.status -notin @('ok', 'installed') }).Count -eq 0

$report = [ordered]@{
    checked_utc = [DateTime]::UtcNow.ToString('o')
    check_only  = [bool]$CheckOnly
    items       = $items.ToArray()  # @(List[object]) in a hashtable literal fails on Windows PowerShell 5.1
    missing     = @($missingList)
    ok          = [bool]$allOk
}

$jsonText = $report | ConvertTo-Json -Depth 5
$reportPath = Join-Path $cacheDir 'environment-check.json'
[System.IO.File]::WriteAllText($reportPath, $jsonText + "`n", (New-Object System.Text.UTF8Encoding($false)))

Write-Host ""
Write-Host "環境檢查報告已寫入：Simulation/.setup-cache/environment-check.json"
if ($allOk) {
    Write-Host "[OK] 所有環境檢查項目均通過 ($($items.Count) 項 ok 或 installed)。"
    exit 0
} else {
    Write-Host "[FAIL] 環境檢查未完全通過。缺少: $($missingList.Count) 項，錯誤: $(@($items | Where-Object { $_.status -eq 'error' }).Count) 項。"
    exit 1
}
