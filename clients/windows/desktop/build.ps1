# Compiles Glidepath.exe into a runtime folder that already holds bin\ and brain\
# (build-msi.ps1 passes its stage folder).
param([string]$Runtime = "$PSScriptRoot\..\packaging\out\stage")
$ErrorActionPreference = 'Stop'
$framework = "$env:windir\Microsoft.NET\Framework64\v4.0.30319"
$speech = Get-ChildItem "$env:windir\Microsoft.NET\assembly\GAC_MSIL\System.Speech" -Recurse -Filter System.Speech.dll | Select-Object -First 1
if (!(Test-Path "$Runtime\bin\glidepath-windows.exe")) { throw "No runtime at $Runtime. Run build.ps1 at the repository root first." }
Push-Location $PSScriptRoot
try {
    & "$framework\csc.exe" /nologo /target:winexe /platform:x64 /optimize+ /warnaserror "/out:$Runtime\Glidepath.exe" /win32icon:glidepath.ico /resource:Panel.xaml "/lib:$framework\WPF" /r:WindowsBase.dll,PresentationCore.dll,PresentationFramework.dll,System.Xaml.dll,System.Windows.Forms.dll,System.Drawing.dll,System.Web.Extensions.dll,System.Security.dll "/r:$($speech.FullName)" AppLaunch.cs LocalVoice.cs LocalModel.cs Brain.cs Session.cs Settings.cs Look.cs Drawings.cs DesktopLive.cs Teach.cs Theme.cs MicState.cs Desktop.cs DesktopTests.cs LookTest.cs DrawingTest.cs TeachTest.cs DesktopRun.cs DesktopMicrophone.cs Companion.cs Voice.cs SpeechInput.cs VoiceTest.cs Receipt.cs
    if ($LASTEXITCODE) { throw 'Desktop compilation failed' }
} finally { Pop-Location }
