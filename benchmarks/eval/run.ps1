# The whole evaluation on this PC, in one command:
#
#   powershell -ExecutionPolicy Bypass -File benchmarks\eval\run.ps1
#
# It finds the installed Glidepath (or a build in this checkout), every AI you
# can already use (keys saved in the app or in the environment, a signed-in
# Codex app, Ollama), says what a run may cost, and asks before it starts.
# Results go to a new folder; nothing is uploaded.
#
#   -Quick            half of the tasks
#   -Model a:b,c:d    only these models
#   -Unseen           also the 14 tasks no fix was ever made with (unseen.py)
#   -Planner steps    how the model is asked: auto, lines, step or steps
#   -Stronger a:b     a model that takes over when the first gets nowhere
#   -Voice            also the microphone and speaker checks (voice.py)
#   -Mic              also read a few phrases aloud yourself
#   -ListOnly         only say what was found
#   -Install          no key and no model yet: let Ollama fetch a small free one
param(
    [switch]$Quick,
    [string[]]$Model = @(),
    [switch]$Unseen,
    [ValidateSet('auto', 'lines', 'step', 'steps')][string]$Planner = 'auto',
    [string]$Stronger = '',
    [switch]$Voice,
    [switch]$Mic,
    [switch]$ListOnly,
    [switch]$Install,
    [string]$Seed = (Get-Date -Format 'yyyyMMdd'),
    [string]$Out = (Join-Path ([Environment]::GetFolderPath('MyDocuments')) ('Glidepath-eval-' + (Get-Date -Format 'yyyy-MM-dd-HHmm')))
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$free = 'gemma4:e2b-it-qat'

function Find-First([string[]]$paths) { $paths | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1 }

$installed = Join-Path $env:ProgramFiles 'Glidepath'
$exe = Find-First @((Join-Path $root 'clients\target\release\desktop.exe'), (Join-Path $installed 'bin\desktop.exe'))
if (-not $exe) { throw 'Glidepath is not installed. Install the MSI first, then run this again.' }

# The evaluation has its own Python packages, so the installed app stays as it is.
$venv = Join-Path $env:LOCALAPPDATA 'Glidepath\eval-python'
$python = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    $base = $null
    foreach ($v in '3.13', '3.12') {
        if ((Get-Command py.exe -ErrorAction SilentlyContinue) -and (& { $ErrorActionPreference = 'Continue'; py.exe "-$v" -c 'print(1)' 2>$null })) { $base = $v; break }
    }
    if (-not $base) { throw 'Python 3.12 or 3.13 is needed once: winget install Python.Python.3.13   Then run this again.' }
    Write-Host 'Setting up the evaluation (once, about a minute)...'
    & py.exe "-$base" -m venv $venv
    if ($LASTEXITCODE) { throw 'Could not make a Python environment.' }
}
& $python -m pip install --quiet --disable-pip-version-check -e $(if ($Voice -or $Mic) { "$root[dev,local-stt]" } else { "$root[dev]" })
if ($LASTEXITCODE) { throw 'Could not install the Python packages.' }

$ollama = Get-Command ollama.exe -ErrorAction SilentlyContinue
if ($Install) {
    if (-not $ollama) { throw 'Install Ollama first: winget install Ollama.Ollama   Then run this again with -Install.' }
    & $ollama.Source pull $free
    if ($LASTEXITCODE) { throw "Ollama could not fetch $free." }
}

$run = @((Join-Path $PSScriptRoot 'run.py'), '--host', $exe, '--out', $Out, '--seed', $Seed)
foreach ($m in ($Model -split ',')) { if ($m) { $run += @('--model', $m) } }  # -File hands a list over as one string
if ($Quick) { $run += '--quick' }
if ($Unseen) { $run += @('--tasks', 'all') }
$run += @('--planner', $Planner)
if ($Stronger) { $run += @('--stronger', $Stronger) }
$commit = & { $ErrorActionPreference = 'Continue'; git.exe -C $root rev-parse --short=12 HEAD 2>$null }
if ($commit) { $run += @('--commit', $commit) }

Write-Host ''
& $python @run --list
if ($LASTEXITCODE -or $ListOnly) { exit $LASTEXITCODE }

Write-Host @"

Before it starts:
 - It moves the mouse, types, and opens and closes Notepad, Edge and File Explorer
   windows here, for some minutes a model. Leave the PC alone meanwhile.
   Esc twice stops the task that is running; Ctrl+C here stops everything.
 - Pictures of this screen go to the AI companies listed above. Close private windows.
 - It says yes to Glidepath's questions only while one of its own test windows is in front.
 - Notepad must be closed.
"@
if ((Read-Host 'Start? Type yes') -ne 'yes') { Write-Host 'Nothing was run.'; exit 0 }

$ended = 0
& $python @run --yes
if ($LASTEXITCODE) { $ended = $LASTEXITCODE }
$voiceScript = Join-Path $PSScriptRoot 'voice.py'
if (($Voice -or $Mic) -and (Test-Path -LiteralPath $voiceScript)) {
    & $python -m glidepath speech-model install whisper:small
    if ($LASTEXITCODE) { throw 'Could not fetch the speech model.' }
    $talks = [ordered]@{}
    if ($Voice) { $talks['voice'] = @('--loop') }
    if ($Mic) { $talks['voice-you'] = @('--mic') }
    if ($env:OPENAI_API_KEY) { $talks['voice-openai'] = @('--realtime', 'openai-realtime') }
    if ($env:GEMINI_API_KEY) { $talks['voice-gemini'] = @('--realtime', 'gemini-live') }
    foreach ($name in $talks.Keys) {
        $how = $talks[$name]
        & $python $voiceScript --yes --host $exe --out (Join-Path $Out "$name.json") @how
        if ($LASTEXITCODE) { $ended = $LASTEXITCODE }
    }
}
Write-Host "`nResults: $Out\report.md"
exit $ended
