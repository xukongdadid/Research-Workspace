[CmdletBinding()]
param([string]$IsccPath)
$ErrorActionPreference = 'Stop'
$repositoryRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if (-not $IsccPath) {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 7\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 7\ISCC.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 7\ISCC.exe')
    )
    $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($command) { $candidates = @($command.Source) + $candidates }
    $IsccPath = $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf -ErrorAction SilentlyContinue } | Select-Object -First 1
}
if (-not $IsccPath -or -not (Test-Path -LiteralPath $IsccPath -PathType Leaf)) {
    throw 'Install Inno Setup 7 first, or supply -IsccPath with the absolute path to ISCC.exe. Official download: https://jrsoftware.org/isdl.php'
}
$payload = Join-Path $repositoryRoot 'dist\opentest-V0.1-windows-x64'
foreach ($required in @('DWS.exe','backend\DWSBackend.exe','data\flutter_assets\NOTICES.Z','VERSION','LICENSE')) {
    if (-not (Test-Path -LiteralPath (Join-Path $payload $required) -PathType Leaf)) { throw "Incomplete payload: $required" }
}
$unexpected = Get-ChildItem -LiteralPath $payload -Recurse -File -Force | Where-Object {
    $_.Name -match '\.(db|sqlite)(-|$)|\.dpapi$|^profile-manifest\.json$|^\.env$|\.log$'
}
if ($unexpected) { throw 'Payload contains local state or secrets. Refusing to build installer.' }
$output = Join-Path $repositoryRoot 'dist\opentest-V0.1-Windows-x64-Setup.exe'
if (Test-Path -LiteralPath $output) { throw 'Installer already exists; preserve it before rebuilding.' }
& $IsccPath (Join-Path $repositoryRoot 'packaging\windows_installer.iss')
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $output)) { throw 'Installer compilation failed.' }
Get-FileHash -LiteralPath $output -Algorithm SHA256
