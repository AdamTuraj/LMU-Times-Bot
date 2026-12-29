param(
    [Parameter(Mandatory = $true)]
    [string] $BackendUrl,
    [string] $LmuUrl = 'http://localhost:6397',
    [string] $Toolchain = '',
    [string] $OutputPath = ''
)

$ErrorActionPreference = 'Stop'
$backendUri = $null
$lmuUri = $null
if (-not [Uri]::TryCreate($BackendUrl, [UriKind]::Absolute, [ref] $backendUri) -or $backendUri.Scheme -notin @('http', 'https')) {
    throw 'BackendUrl must be an absolute HTTP or HTTPS URL.'
}
if (-not [Uri]::TryCreate($LmuUrl, [UriKind]::Absolute, [ref] $lmuUri) -or $lmuUri.Scheme -notin @('http', 'https')) {
    throw 'LmuUrl must be an absolute HTTP or HTTPS URL.'
}
$RecorderName = Read-Host 'Recorder name (press Enter for LMU Times Recorder)'
if ([string]::IsNullOrWhiteSpace($RecorderName)) {
    $RecorderName = 'LMU Times Recorder'
}
$RecorderName = $RecorderName.Trim()
if ($RecorderName.Length -gt 100 -or $RecorderName -match '[\p{C}]') {
    throw 'RecorderName must contain 1 to 100 printable characters.'
}
$safeFileName = $RecorderName
foreach ($character in [IO.Path]::GetInvalidFileNameChars()) {
    $safeFileName = $safeFileName.Replace([string]$character, '_')
}
$safeFileName = $safeFileName.TrimEnd([char[]]@(' ', '.'))
if ([string]::IsNullOrWhiteSpace($safeFileName)) {
    throw 'RecorderName must include at least one character that can be used in a filename.'
}
if ($safeFileName -match '^(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)') { $safeFileName = "_$safeFileName" }

$project = Join-Path (Split-Path -Parent $PSScriptRoot) 'Recorder'
$output = if ($OutputPath) {
    if ([IO.Path]::IsPathRooted($OutputPath)) { [IO.Path]::GetFullPath($OutputPath) }
    else { [IO.Path]::GetFullPath((Join-Path (Get-Location).Path $OutputPath)) }
} else { [IO.Path]::GetFullPath((Join-Path $project "dist\$safeFileName.exe")) }
if ((Test-Path -LiteralPath $output) -and (Get-Item -LiteralPath $output).PSIsContainer) {
    throw "OutputPath points to a directory: $output"
}
$previousBackendUrl = $env:LMU_BACKEND_URL
$previousLmuUrl = $env:LMU_API_URL
$previousRecorderName = $env:LMU_RECORDER_NAME
$previousCargoHome = $env:CARGO_HOME
$previousRustupHome = $env:RUSTUP_HOME
$previousPath = $env:PATH
$localTools = Join-Path (Split-Path -Parent $PSScriptRoot) '.build-tools'
$localCargo = Join-Path $localTools 'cargo\bin\cargo.exe'
$localRustup = Join-Path $localTools 'rustup'
$localMingw = Join-Path $localTools 'winlibs\mingw64\bin'
if ((Test-Path -LiteralPath $localCargo) -and (Test-Path -LiteralPath $localRustup) -and (Test-Path -LiteralPath $localMingw)) {
    $env:CARGO_HOME = Join-Path $localTools 'cargo'
    $env:RUSTUP_HOME = $localRustup
    $env:PATH = "$(Split-Path -Parent $localCargo);$localMingw;$previousPath"
}
$env:LMU_BACKEND_URL = $BackendUrl.TrimEnd('/')
$env:LMU_API_URL = $LmuUrl.TrimEnd('/')
$env:LMU_RECORDER_NAME = $RecorderName
Push-Location $project
try {
    if ($Toolchain) { & cargo "+$Toolchain" build --release --locked }
    else { & cargo build --release --locked }
    if ($LASTEXITCODE -ne 0) { throw 'Recorder build failed.' }
    $targetRoot = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $project 'target' }
    if (-not [IO.Path]::IsPathRooted($targetRoot)) { $targetRoot = Join-Path $project $targetRoot }
    $binary = [IO.Path]::GetFullPath((Join-Path $targetRoot 'release\lmu-times-recorder.exe'))
    if (-not (Test-Path -LiteralPath $binary)) { throw "Built executable not found: $binary" }
    New-Item -ItemType Directory -Path (Split-Path -Parent $output) -Force | Out-Null
    Copy-Item -LiteralPath $binary -Destination $output -Force
    Write-Host "Built $output"
} finally {
    Pop-Location
    $env:LMU_BACKEND_URL = $previousBackendUrl
    $env:LMU_API_URL = $previousLmuUrl
    $env:LMU_RECORDER_NAME = $previousRecorderName
    $env:CARGO_HOME = $previousCargoHome
    $env:RUSTUP_HOME = $previousRustupHome
    $env:PATH = $previousPath
}
