[CmdletBinding()]
param(
    [ValidateSet('debug', 'release')]
    [string]$Mode = 'debug',

    [switch]$Clean,
    [string]$FlutterSdk = $env:FLUTTER_ROOT
)

$ErrorActionPreference = 'Stop'

$projectPath = (Resolve-Path -LiteralPath $PSScriptRoot).Path.TrimEnd('\')
$repositoryPath = (Resolve-Path -LiteralPath (Join-Path $projectPath '..')).Path
$flutterPath = if ($FlutterSdk) { Join-Path $FlutterSdk 'bin\flutter.bat' } else { (Get-Command flutter.bat -ErrorAction Stop).Source }
$hasher = [Security.Cryptography.SHA256]::Create()
try { $pathHash = [BitConverter]::ToString($hasher.ComputeHash([Text.Encoding]::UTF8.GetBytes($projectPath))).Replace('-', '').Substring(0,8) } finally { $hasher.Dispose() }
$shortProjectPath = Join-Path $env:USERPROFILE "dws_$pathHash"

if (-not (Test-Path -LiteralPath $flutterPath -PathType Leaf)) {
    throw "Flutter SDK was not found at: $flutterPath"
}

function Get-NormalizedPath {
    param([Parameter(Mandatory = $true)][string]$Path)

    return [System.IO.Path]::GetFullPath($Path).TrimEnd('\')
}

function Ensure-ProjectJunction {
    $existing = Get-Item -LiteralPath $shortProjectPath -Force -ErrorAction SilentlyContinue
    if ($null -eq $existing) {
        New-Item -ItemType Junction -Path $shortProjectPath -Target $projectPath | Out-Null
        return
    }

    $existingTarget = if ($existing.Target) {
        Get-NormalizedPath -Path ([string]$existing.Target)
    } else {
        ''
    }

    if ($existing.LinkType -ne 'Junction' -or $existingTarget -ne $projectPath) {
        throw "The short build path already exists but does not point to this project: $shortProjectPath"
    }
}

function Invoke-Flutter {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Arguments)

    & $flutterPath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Flutter command failed: flutter $($Arguments -join ' ')"
    }
}

function Invoke-FlutterPubGet {
    $previousErrorActionPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $flutterPath pub get 2>&1
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    $outputLines = $output | ForEach-Object { [string]$_ }
    $outputText = $outputLines -join "`n"

    if ($exitCode -eq 0) {
        $outputLines | ForEach-Object { Write-Host $_ }
        return
    }

    $dependencyFile = Join-Path $projectPath '.flutter-plugins-dependencies'
    $packageConfigFile = Join-Path $projectPath '.dart_tool\package_config.json'
    $isOnlySymlinkPermissionFailure =
        $outputText.Contains('Building with plugins requires symlink support') -and
        (Test-Path -LiteralPath $dependencyFile -PathType Leaf) -and
        (Test-Path -LiteralPath $packageConfigFile -PathType Leaf)

    if ($isOnlySymlinkPermissionFailure) {
        $outputLines |
            Where-Object {
                $_ -notmatch 'Building with plugins requires symlink support' -and
                $_ -notmatch 'Please enable Developer Mode' -and
                $_ -notmatch 'start ms-settings:developers' -and
                $_ -notmatch 'to open settings' -and
                $_ -notmatch 'System.Management.Automation.RemoteException'
            } |
            ForEach-Object { Write-Host $_ }
        Write-Host 'Flutter resolved dependencies; replacing unavailable symlinks with directory junctions.'
        return
    }

    $outputLines | ForEach-Object { Write-Host $_ }
    throw 'Flutter command failed: flutter pub get'
}

function Ensure-PluginJunctions {
    $dependencyFile = Join-Path $projectPath '.flutter-plugins-dependencies'
    if (-not (Test-Path -LiteralPath $dependencyFile -PathType Leaf)) {
        return
    }

    $dependencies = Get-Content -LiteralPath $dependencyFile -Raw | ConvertFrom-Json
    $windowsPlugins = $dependencies.plugins.windows
    if ($null -eq $windowsPlugins) {
        return
    }

    $pluginLinkDirectory = Join-Path $projectPath 'windows\flutter\ephemeral\.plugin_symlinks'
    New-Item -ItemType Directory -Path $pluginLinkDirectory -Force | Out-Null

    foreach ($plugin in $windowsPlugins) {
        $sourcePath = Get-NormalizedPath -Path ([string]$plugin.path)
        $destinationPath = Join-Path $pluginLinkDirectory ([string]$plugin.name)

        if (-not (Test-Path -LiteralPath $sourcePath -PathType Container)) {
            throw "Plugin source directory was not found: $sourcePath"
        }

        $existing = Get-Item -LiteralPath $destinationPath -Force -ErrorAction SilentlyContinue
        if ($null -ne $existing) {
            $existingTarget = if ($existing.Target) {
                Get-NormalizedPath -Path ([string]$existing.Target)
            } else {
                ''
            }

            if (($existing.LinkType -eq 'Junction' -or $existing.LinkType -eq 'SymbolicLink') -and
                $existingTarget -eq $sourcePath) {
                continue
            }

            if ($existing.LinkType -ne 'Junction' -and $existing.LinkType -ne 'SymbolicLink') {
                throw "Refusing to replace a non-link plugin directory: $destinationPath"
            }

            Remove-Item -LiteralPath $destinationPath -Force
        }

        # Directory junctions do not require Developer Mode or an elevated shell.
        New-Item -ItemType Junction -Path $destinationPath -Target $sourcePath | Out-Null
    }
}

Ensure-ProjectJunction

Push-Location -LiteralPath $shortProjectPath
try {
    if ($Clean) {
        Invoke-Flutter clean
    }

    Invoke-FlutterPubGet
    Ensure-PluginJunctions
    Invoke-Flutter build windows "--$Mode"
} finally {
    Pop-Location
}

$executablePath = Join-Path $projectPath "build\windows\x64\runner\$($Mode.Substring(0, 1).ToUpper() + $Mode.Substring(1))\DWS.exe"
if (Test-Path -LiteralPath $executablePath -PathType Leaf) {
    Write-Host "Build completed: $executablePath"
}
