<#
.SYNOPSIS
  Build Glidepath for Windows from this checkout: the clients, the private
  Python planner, Glidepath.exe, its self-tests, and the MSI.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File build.ps1
  powershell -ExecutionPolicy Bypass -File build.ps1 -HostPython "py -3.13" -SkipSelfTest
#>
param(
  # A full Python 3.13 that runs pip (the planner is installed with it).
  [string] $HostPython = "",
  [string] $Version = "",
  [switch] $SkipSelfTest
)
$ErrorActionPreference = "Stop"

if (-not $HostPython) {
  $HostPython = "python"
  if (Get-Command py -ErrorAction SilentlyContinue) {
    $Found = (& py -3.13 -c "import sys; print(sys.executable)" 2>$null)
    if ($LASTEXITCODE -eq 0 -and $Found) { $HostPython = $Found.Trim() }
  }
}
if (-not $Version) {
  $Line = Select-String -LiteralPath (Join-Path $PSScriptRoot "pyproject.toml") -Pattern '^version = "(\d+\.\d+\.\d+)"' | Select-Object -First 1
  if (-not $Line) { throw "no version in pyproject.toml" }
  $Version = $Line.Matches[0].Groups[1].Value
}

$BuildArgs = @{ HostPython = $HostPython; Version = $Version }
if ($SkipSelfTest) { $BuildArgs.SkipSelfTest = $true }
& (Join-Path $PSScriptRoot "clients\windows\packaging\build-msi.ps1") @BuildArgs
