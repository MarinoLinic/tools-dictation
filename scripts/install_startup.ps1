param([string]$StartupDirectory = [Environment]::GetFolderPath('Startup'))
$ErrorActionPreference = 'Stop'
$dictationRoot = Split-Path -Parent $PSScriptRoot
$dictationLauncher = Join-Path $dictationRoot 'Dictation.exe'
$dictationIconLocation = (Join-Path $dictationRoot 'assets\dictation.ico') + ',0'
$dictationPython = Join-Path $dictationRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $dictationLauncher) -or !(Test-Path -LiteralPath $dictationPython)) {
    throw 'Run Setup.cmd before installing Dictation startup.'
}
if ([string]::IsNullOrWhiteSpace($StartupDirectory)) { throw 'The Windows Startup folder is unavailable.' }
New-Item -ItemType Directory -Force -Path $StartupDirectory | Out-Null
$dictationShortcut = Join-Path $StartupDirectory 'Dictation.lnk'
$dictationShell = New-Object -ComObject WScript.Shell
$dictationLink = $dictationShell.CreateShortcut($dictationShortcut)
$dictationMatches = (Test-Path -LiteralPath $dictationShortcut) -and
    $dictationLink.TargetPath -eq $dictationLauncher -and
    $dictationLink.Arguments -eq '--background' -and
    $dictationLink.WorkingDirectory -eq $dictationRoot -and
    $dictationLink.IconLocation -eq $dictationIconLocation
if (!$dictationMatches) {
    if (Test-Path -LiteralPath $dictationShortcut) {
        $dictationBackups = Join-Path $env:LOCALAPPDATA 'Marino\Dictation\shortcut-backups'
        New-Item -ItemType Directory -Path $dictationBackups -Force | Out-Null
        Copy-Item -LiteralPath $dictationShortcut -Destination (Join-Path $dictationBackups ('Dictation-startup-' + [guid]::NewGuid().ToString('N') + '.lnk'))
    }
    $dictationLink.TargetPath = $dictationLauncher
    $dictationLink.Arguments = '--background'
    $dictationLink.WorkingDirectory = $dictationRoot
    $dictationLink.IconLocation = $dictationIconLocation
    $dictationLink.Description = 'Start Dictation in the tray at sign-in'
    $dictationLink.Save()
    & $dictationPython (Join-Path $dictationRoot 'dictation\shell.py') $dictationShortcut
    if ($LASTEXITCODE) { throw 'Could not set the startup shortcut identity.' }
}
Write-Host "Dictation starts in the tray at Windows sign-in: $dictationShortcut"
