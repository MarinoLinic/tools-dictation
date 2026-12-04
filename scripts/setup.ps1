param([switch]$NoShortcut, [switch]$NoStartup)
$ErrorActionPreference = 'Stop'
$dictationRoot = Split-Path -Parent $PSScriptRoot
$dictationPython = Join-Path $dictationRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $dictationPython)) {
    & py -3.12 -m venv (Join-Path $dictationRoot '.venv')
    if ($LASTEXITCODE) { throw 'Could not create the project runtime.' }
}
& $dictationPython -m pip install --cache-dir (Join-Path $env:LOCALAPPDATA 'Marino\Dictation\pip-cache') -r (Join-Path $dictationRoot 'requirements.txt')
if ($LASTEXITCODE) { throw 'Could not install Dictation dependencies.' }
& $dictationPython -X utf8 (Join-Path $dictationRoot 'dictate.py') --check
if ($LASTEXITCODE) { throw 'Dictation runtime check failed.' }
& $dictationPython (Join-Path $dictationRoot 'scripts\make_icon.py')
if ($LASTEXITCODE) { throw 'Could not create the shortcut icon.' }
& (Join-Path $PSScriptRoot 'build_launcher.ps1')
if (!$NoShortcut) {
    & (Join-Path $PSScriptRoot 'install_shortcuts.ps1')
}
if (!$NoStartup) {
    & (Join-Path $PSScriptRoot 'install_startup.ps1')
}
Write-Host 'Ready. Open Dictation from Desktop or Start, or run Dictation.exe in the project folder. T3 Code and Codex can stay open.'
