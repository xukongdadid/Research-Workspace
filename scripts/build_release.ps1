[CmdletBinding()]
param(
    [string]$FlutterSdk = $env:FLUTTER_ROOT,
    [string]$PythonExe,
    [string]$VCRedist,
    [ValidatePattern('^[A-Za-z0-9._-]+$')]
    [string]$BundleName = 'opentest-V0.1-windows-x64',
    [switch]$SkipBuild
)
$ErrorActionPreference = 'Stop'
$releaseRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $PythonExe) { $PythonExe = Join-Path $releaseRoot '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) { throw 'PythonExe must point to the build environment python.exe.' }
if (-not $VCRedist) {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (-not (Test-Path -LiteralPath $vswhere)) { throw 'Specify -VCRedist pointing to Microsoft.VC143.CRT (x64).' }
    $installation = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    $VCRedist = Get-ChildItem -LiteralPath (Join-Path $installation 'VC\Redist\MSVC') -Directory |
        Where-Object { $_.Name -match '^\d+\.\d+\.\d+$' } |
        Sort-Object { [version]$_.Name } -Descending |
        ForEach-Object { Join-Path $_.FullName 'x64\Microsoft.VC143.CRT' } |
        Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}
if (-not $VCRedist -or -not (Test-Path -LiteralPath (Join-Path $VCRedist 'msvcp140.dll'))) { throw 'Valid x64 VC runtime directory required.' }
$bundle = Join-Path (Join-Path $releaseRoot 'dist') $BundleName
if (Test-Path -LiteralPath $bundle) { throw "Output already exists; preserve or relocate it first: $bundle" }
Push-Location -LiteralPath $releaseRoot
try {
    if (-not $SkipBuild) {
        & $PythonExe -m PyInstaller packaging/backend.spec --distpath build/backend-release --workpath build/backend-work-release --noconfirm
        if ($LASTEXITCODE -ne 0) { throw 'Backend build failed.' }
        & ./flutter_ui/build_windows.ps1 -Mode release -FlutterSdk $FlutterSdk
    }
    $frontend = Join-Path $releaseRoot 'flutter_ui\build\windows\x64\runner\Release'
    $backend = Join-Path $releaseRoot 'build\backend-release\DWSBackend'
    foreach ($exe in @((Join-Path $frontend 'DWS.exe'), (Join-Path $backend 'DWSBackend.exe'))) {
        if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw "Missing executable: $exe" }
    }
    New-Item -ItemType Directory -Path $bundle -Force | Out-Null
    # The root manifest can be left by Flutter tests and contains local paths.
    # The runtime manifest is installed under data/flutter_assets.
    Get-ChildItem -LiteralPath $frontend | Where-Object Name -ne 'native_assets.json' |
        ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $bundle -Recurse }
    Copy-Item -LiteralPath $backend -Destination (Join-Path $bundle 'backend') -Recurse
    Get-ChildItem -LiteralPath $VCRedist -Filter '*.dll' | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $bundle }
    Copy-Item -LiteralPath README.md,LICENSE,VERSION,THIRD_PARTY_NOTICES.md,RELEASE_NOTES.md -Destination $bundle
    New-Item -ItemType Directory -Path (Join-Path $bundle 'docs') -Force | Out-Null
    Copy-Item -LiteralPath docs/non_ai_upgrade.md -Destination (Join-Path $bundle 'docs')
    Copy-Item -LiteralPath (Join-Path $releaseRoot 'packaging\licenses') -Destination (Join-Path $bundle 'licenses') -Recurse
    $zip = "$bundle.zip"
    if (Test-Path -LiteralPath $zip) { throw "Archive already exists: $zip" }
    Compress-Archive -LiteralPath $bundle -DestinationPath $zip -CompressionLevel Optimal
    Get-FileHash -LiteralPath $zip -Algorithm SHA256
} finally { Pop-Location }
