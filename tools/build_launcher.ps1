# Build GamePulse.exe launcher with the built-in .NET Framework C# compiler (no extra downloads).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) {
    $csc = Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe"
}
if (-not (Test-Path $csc)) { throw "csc.exe not found (.NET Framework 4.x required)" }
$out = Join-Path $root "GamePulse.exe"
$icon = Join-Path $root "assets\gamepulse.ico"
$src = Join-Path $PSScriptRoot "launcher\GamePulseLauncher.cs"
& $csc /nologo /target:winexe /optimize+ "/out:$out" "/win32icon:$icon" $src
if ($LASTEXITCODE -ne 0) { throw "csc failed with code $LASTEXITCODE" }
Write-Output ("Built " + $out + " (" + (Get-Item $out).Length + " bytes)")
