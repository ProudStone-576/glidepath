param([Parameter(Mandatory)][string]$Runtime)
$ErrorActionPreference = 'Stop'
$framework = "$env:windir\Microsoft.NET\Framework64\v4.0.30319"
$compiler = Join-Path $framework 'csc.exe'
$speech = Get-ChildItem "$env:windir\Microsoft.NET\assembly\GAC_MSIL\System.Speech" -Recurse -Filter System.Speech.dll |
    Select-Object -First 1
$target = (Resolve-Path -LiteralPath $Runtime).Path
if (!(Test-Path "$target\bin\desktop.exe")) { throw 'Build the desktop runtime first.' }
Push-Location $PSScriptRoot
try {
    $common = '/nologo','/target:exe','/platform:x64','/optimize+','/warnaserror','/r:System.Windows.Forms.dll,System.Drawing.dll'
    & $compiler @common "/out:$target\GlidepathButton.exe" ButtonWindow.cs
    if ($LASTEXITCODE) { throw 'Test button compilation failed' }
    & $compiler @common "/out:$target\MicrophoneTest.exe" /r:System.Web.Extensions.dll "/r:$($speech.FullName)" "/r:$framework\WPF\WindowsBase.dll" HardwareTest.cs Session.cs Brain.cs Voice.cs LocalVoice.cs
    if ($LASTEXITCODE) { throw 'Hardware test compilation failed' }
} finally { Pop-Location }
