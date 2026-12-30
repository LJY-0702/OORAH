#requires -Version 7.0
param(
    [string]$RuntimePath=(Join-Path $PSScriptRoot '..\dist\runtime-lighting-preview\Windows\BastionSim\Binaries\Win64\BastionSim-Win64-Shipping.exe'),
    [string]$Scene=(Join-Path $PSScriptRoot '..\outputs\local-alpha-m18-m20-v2\01-rotation-alpha\inputs\observer-1\scene.json'),
    [string]$Output=(Join-Path $PSScriptRoot ('..\outputs\rgb-lighting-'+[Guid]::NewGuid().ToString('N')))
)
$ErrorActionPreference='Stop'
$RuntimePath=(Resolve-Path -LiteralPath $RuntimePath).Path
$Scene=(Resolve-Path -LiteralPath $Scene).Path
$Output=[IO.Path]::GetFullPath($Output)
if(Test-Path -LiteralPath $Output){throw "Use a new output directory: $Output"}
New-Item -ItemType Directory -Path $Output | Out-Null
foreach($profile in @('baseline','lumen-preview')){
    $frameOutput=Join-Path $Output $profile
    $runArguments=@('-RenderOffscreen','-unattended','-nosplash','-NoSound',
        ('-BastionScenario="'+$Scene+'"'),('-BastionOutput="'+$frameOutput+'"'))
    if($profile -eq 'lumen-preview'){$runArguments+='-BastionRgbLightingPreview'}
    $renderProcess=Start-Process -FilePath $RuntimePath -ArgumentList $runArguments -WindowStyle Hidden -PassThru
    if(-not $renderProcess.WaitForExit(120000)){
        Stop-Process -Id $renderProcess.Id
        throw "$profile exceeded 120 seconds"
    }
    if($renderProcess.ExitCode -ne 0){throw "$profile failed with exit $($renderProcess.ExitCode); inspect $frameOutput\manifest.json"}
}
& (Join-Path $PSScriptRoot '..\.setup-cache\python313-embed\python.exe') -B `
    (Join-Path $PSScriptRoot 'verify_rgb_lighting_preview.py') --root $Output --report (Join-Path $Output 'comparison.json')
if($LASTEXITCODE -ne 0){throw 'RGB comparison failed; keep captures for diagnosis'}
Write-Output "Comparison: $Output"
