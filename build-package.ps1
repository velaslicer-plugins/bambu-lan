# Build the installable "Bambu LAN connection" plugin package (D-DEV-001 13, engine repo Book/20-设计).
#
#   powershell -ExecutionPolicy Bypass -File plugins-src\bambu-lan\build-package.ps1 [-SkipBridge]
#
# 1. builds bridge\bambu-bridge.exe with MSVC (bridge\build-bambu-bridge.ps1; -SkipBridge reuses the last build),
# 2. stages plugin.json, main.py, bambu_core.py, i18n\, bridge\bambu-bridge.exe, bridge\cert\*.cer and the bridge's
#    licence notes into artifacts\plugin-build\bambu-lan\package\,
# 3. zips it (plugin.json at the root) to artifacts\plugins\bambu-lan-<version>.zip and writes its SHA-256 beside it.
#
# Nothing of Bambu Lab is in the package: the network plug-in is found on the user's computer (OrcaSlicer's or Bambu
# Studio's install) or downloaded by the plugin into its own data folder after the user agrees. The app does not ship this
# package and does not preinstall it: the user installs the zip in Plugins (gear menu -> install from file). artifacts\ is
# gitignored; never commit the zip or the exe.
# ASCII only on purpose (Windows PowerShell 5.1 reads BOM-less scripts in the ANSI code page).

param([switch]$SkipBridge)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3

$Src = $PSScriptRoot
$Root = (Resolve-Path (Join-Path $Src '..\..')).Path
$Build = Join-Path $Root 'artifacts\plugin-build\bambu-lan'
$Bridge = Join-Path $Build 'bridge'
$Stage = Join-Path $Build 'package'
$OutDir = Join-Path $Root 'artifacts\plugins'

function Fail([string]$msg, [int]$code = 1) { Write-Host "build-package: $msg" -ForegroundColor Red; exit $code }

$manifest = Get-Content -Raw -Encoding UTF8 (Join-Path $Src 'plugin.json') | ConvertFrom-Json
$version = $manifest.version
if (-not $version) { Fail 'plugin.json has no version' }

if (-not $SkipBridge -or -not (Test-Path -LiteralPath (Join-Path $Bridge 'bambu-bridge.exe'))) {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Src 'bridge\build-bambu-bridge.ps1')
    if ($LASTEXITCODE -ne 0) { Fail "bridge build failed ($LASTEXITCODE)" $LASTEXITCODE }
}
if (-not (Test-Path -LiteralPath (Join-Path $Bridge 'bambu-bridge.exe'))) { Fail 'bambu-bridge.exe was not built' 3 }

if (Test-Path -LiteralPath $Stage) { Remove-Item -Recurse -Force -LiteralPath $Stage }
New-Item -ItemType Directory -Force -Path (Join-Path $Stage 'i18n'), (Join-Path $Stage 'bridge\cert') | Out-Null
foreach ($f in @('plugin.json', 'main.py', 'bambu_core.py')) { Copy-Item -LiteralPath (Join-Path $Src $f) -Destination $Stage }
Copy-Item -Path (Join-Path $Src 'i18n\*.json') -Destination (Join-Path $Stage 'i18n')
Copy-Item -LiteralPath (Join-Path $Bridge 'bambu-bridge.exe') -Destination (Join-Path $Stage 'bridge')
Copy-Item -Path (Join-Path $Bridge 'cert\*.cer') -Destination (Join-Path $Stage 'bridge\cert')
Copy-Item -LiteralPath (Join-Path $Src 'bridge\cert\SOURCE.md') -Destination (Join-Path $Stage 'bridge\cert')
Copy-Item -LiteralPath (Join-Path $Root 'LICENSE.txt') -Destination (Join-Path $Stage 'LICENSE.txt')

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$zip = Join-Path $OutDir ("bambu-lan-" + $version + ".zip")
if (Test-Path -LiteralPath $zip) { Remove-Item -Force -LiteralPath $zip }
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
# Entries with '/' (ZipFile.CreateFromDirectory of Windows PowerShell 5.1 writes '\').
$archive = [System.IO.Compression.ZipFile]::Open($zip, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    $base = (Resolve-Path $Stage).Path.TrimEnd('\') + '\'
    foreach ($file in Get-ChildItem -LiteralPath $Stage -Recurse -File) {
        $name = $file.FullName.Substring($base.Length).Replace('\', '/')
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $file.FullName, $name, [System.IO.Compression.CompressionLevel]::Optimal) | Out-Null
    }
} finally { $archive.Dispose() }

$sha = [Security.Cryptography.SHA256]::Create()
$hash = (($sha.ComputeHash([IO.File]::ReadAllBytes($zip)) | ForEach-Object { $_.ToString('x2') }) -join '')
"$hash  bambu-lan-$version.zip" | Set-Content -Encoding ASCII ($zip + '.sha256')
Write-Host "built $zip"
Write-Host "sha256 $hash"
