# Build bambu-bridge.exe (x64, MSVC, /MD release CRT like OrcaSlicer so std::string / std::function match the
# Bambu plug-in). Output: artifacts\plugin-build\bambu-lan\bridge\bambu-bridge.exe (gitignored, never committed)
# plus cert\. Part of the Bambu LAN plugin (plugins-src\bambu-lan, D-DEV-001 13); build-package.ps1 runs it.
# Usage: powershell -ExecutionPolicy Bypass -File plugins-src\bambu-lan\bridge\build-bambu-bridge.ps1
# Needs Visual Studio 2022 (or Build Tools) MSVC v143 x64. No Visual Studio Installer is used: vcvarsall.bat is
# located from SN_VCVARSALL, VSINSTALLDIR or the usual VS 2022 folders (same rule as the engine's native scripts).
# ASCII only on purpose (Windows PowerShell 5.1 reads BOM-less scripts in the ANSI code page).

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3

$Src = $PSScriptRoot
$Root = (Resolve-Path (Join-Path $Src '..\..\..')).Path
$Out = Join-Path $Root 'artifacts\plugin-build\bambu-lan\bridge'

function Fail([string]$msg, [int]$code = 1) { Write-Host "build-bambu-bridge: $msg" -ForegroundColor Red; exit $code }

function Find-VcVarsAll {
    if ($env:SN_VCVARSALL -and (Test-Path -LiteralPath $env:SN_VCVARSALL)) { return $env:SN_VCVARSALL }
    if ($env:VSINSTALLDIR) {
        $p = Join-Path $env:VSINSTALLDIR 'VC\Auxiliary\Build\vcvarsall.bat'
        if (Test-Path -LiteralPath $p) { return $p }
    }
    foreach ($base in @($env:ProgramFiles, ${env:ProgramFiles(x86)})) {
        if (-not $base) { continue }
        foreach ($ed in @('Enterprise', 'Professional', 'Community', 'BuildTools')) {
            $p = Join-Path $base "Microsoft Visual Studio\2022\$ed\VC\Auxiliary\Build\vcvarsall.bat"
            if (Test-Path -LiteralPath $p) { return $p }
        }
    }
    return $null
}

$env:VSLANG = '1033'
if (-not (Get-Command cl.exe -ErrorAction SilentlyContinue)) {
    $vcvars = Find-VcVarsAll
    if (-not $vcvars) { Fail 'cl.exe not on PATH and vcvarsall.bat not found; set SN_VCVARSALL' 4 }
    $ErrorActionPreference = 'Continue'
    $lines = & cmd.exe /d /c "`"$vcvars`" amd64 >nul 2>nul && set" 2>$null
    $ErrorActionPreference = 'Stop'
    foreach ($line in $lines) {
        $i = "$line".IndexOf('=')
        if ($i -gt 0) { [Environment]::SetEnvironmentVariable("$line".Substring(0, $i), "$line".Substring($i + 1), 'Process') }
    }
    if (-not (Get-Command cl.exe -ErrorAction SilentlyContinue)) { Fail "$vcvars amd64 did not put cl.exe on PATH" 4 }
}

New-Item -ItemType Directory -Force -Path (Join-Path $Out 'obj') | Out-Null
$clArgs = @('/nologo', '/std:c++17', '/EHsc', '/O2', '/MD', '/DNDEBUG', '/utf-8', '/W4', '/permissive-',
    "/Fo$(Join-Path $Out 'obj\')", "/Fe$(Join-Path $Out 'bambu-bridge.exe')",
    (Join-Path $Src 'bambu_bridge.cpp'), '/link', 'shell32.lib')
& cl.exe @clArgs | Out-Host
if ($LASTEXITCODE -ne 0) { Fail "cl failed ($LASTEXITCODE)" 5 }

# Public CA certificates the plug-in reads for TLS (printer.cer for the LAN MQTT connection). Copied from OrcaSlicer
# v2.5.0 resources/cert (AGPL source tree) - see cert\SOURCE.md.
$CertOut = Join-Path $Out 'cert'
New-Item -ItemType Directory -Force -Path $CertOut | Out-Null
Copy-Item -Force (Join-Path $Src 'cert\printer.cer') $CertOut
Copy-Item -Force (Join-Path $Src 'cert\slicer_base64.cer') $CertOut

$ErrorActionPreference = 'Continue'
$clVer = (& cmd.exe /d /c 'cl.exe 2>&1' | Select-Object -First 1)
$ErrorActionPreference = 'Stop'
$sha = [Security.Cryptography.SHA256]::Create()
$hash = (($sha.ComputeHash([IO.File]::ReadAllBytes((Join-Path $Out 'bambu-bridge.exe'))) | ForEach-Object { $_.ToString('x2') }) -join '')
@("cl: $clVer", "bambu-bridge.exe sha256: $hash") | Set-Content -Encoding ASCII (Join-Path $Out 'build-bambu-bridge.txt')
Write-Host "built $(Join-Path $Out 'bambu-bridge.exe')"
