#requires -Version 7.0
$ErrorActionPreference='Stop'
$gmatSimulation=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$gmatLock=Get-Content (Join-Path $gmatSimulation 'dependencies\gmat-runtime.lock.json') -Raw | ConvertFrom-Json
$gmatCache=Join-Path $gmatSimulation '.setup-cache\gmat'
$gmatZip=Join-Path $gmatCache $gmatLock.filename
$gmatInstall=Join-Path $gmatSimulation $gmatLock.local_install
New-Item -ItemType Directory -Force -Path $gmatCache | Out-Null
if(-not(Test-Path -LiteralPath $gmatZip)){
    $gmatPage=(Invoke-WebRequest $gmatLock.url).Content
    $gmatMatch=[regex]::Match($gmatPage,'data-release-url="([^"]+)"')
    $gmatDownload=[System.Net.WebUtility]::HtmlDecode($gmatMatch.Groups[1].Value)
    if(-not $gmatDownload.StartsWith('https://downloads.sourceforge.net/project/gmat/')){throw 'Official SourceForge download link not found; no unverified fallback.'}
    Invoke-WebRequest $gmatDownload -OutFile $gmatZip
}
if((Get-FileHash -LiteralPath $gmatZip -Algorithm SHA256).Hash.ToLowerInvariant() -ne $gmatLock.sha256){throw "GMAT archive differs from pinned hash: $gmatZip. Keep file for inspection."}
if(-not(Test-Path -LiteralPath $gmatInstall)){
    $gmatArchive=[IO.Compression.ZipFile]::OpenRead($gmatZip)
    try{
        foreach($gmatEntry in $gmatArchive.Entries){
            $gmatTarget=[IO.Path]::GetFullPath((Join-Path $gmatInstall $gmatEntry.FullName))
            if(-not $gmatTarget.StartsWith($gmatInstall+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)){throw 'ZIP entry escapes GMAT destination'}
        }
    }finally{$gmatArchive.Dispose()}
    Expand-Archive -LiteralPath $gmatZip -DestinationPath $gmatInstall
}
foreach($gmatProperty in $gmatLock.binary_sha256.PSObject.Properties){
    $gmatBinary=Join-Path $gmatInstall $gmatProperty.Name
    if((Get-FileHash -LiteralPath $gmatBinary -Algorithm SHA256).Hash.ToLowerInvariant() -ne $gmatProperty.Value){throw "GMAT binary hash mismatch: $gmatBinary"}
}
& (Join-Path $gmatSimulation '.setup-cache\python313-embed\python.exe') -B (Join-Path $gmatInstall 'api\BuildApiStartupFile.py')
if($LASTEXITCODE -ne 0){throw 'GMAT startup generation failed'}
Write-Host "GMAT R2026a API ready: $gmatInstall (GUI not launched)"
