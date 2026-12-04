$ErrorActionPreference = 'Stop'
$dictationRoot = Split-Path -Parent $PSScriptRoot
$dictationDesktop = [Environment]::GetFolderPath('Desktop')
$dictationShortcuts = Join-Path $dictationDesktop 'SHORTCUTS'
$dictationPrograms = [Environment]::GetFolderPath('Programs')
New-Item -ItemType Directory -Force -Path $dictationShortcuts, $dictationPrograms | Out-Null
$dictationShell = New-Object -ComObject WScript.Shell
$dictationLauncher = Join-Path $dictationRoot 'Dictation.exe'
$dictationIcon = Join-Path $dictationRoot 'assets\dictation.ico'
$dictationLinks = @(
    (Join-Path $dictationDesktop 'Dictation.lnk'),
    (Join-Path $dictationShortcuts 'Dictation.lnk'),
    (Join-Path $dictationPrograms 'Dictation.lnk')
)
$dictationPin = Join-Path $env:APPDATA 'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar\Dictation.lnk'
if (Test-Path -LiteralPath $dictationPin -PathType Leaf) {
    $existingPin = $dictationShell.CreateShortcut($dictationPin)
    if ($existingPin.TargetPath -eq $dictationLauncher -and !$existingPin.Arguments) {
        $dictationLinks += $dictationPin
    }
}
foreach ($dictationShortcut in $dictationLinks) {
    if (Test-Path -LiteralPath $dictationShortcut) {
        $dictationBackups = Join-Path $env:LOCALAPPDATA 'Marino\Dictation\shortcut-backups'
        New-Item -ItemType Directory -Path $dictationBackups -Force | Out-Null
        Copy-Item -LiteralPath $dictationShortcut -Destination (Join-Path $dictationBackups ('Dictation-' + [guid]::NewGuid().ToString('N') + '.lnk'))
    }
    $dictationLink = $dictationShell.CreateShortcut($dictationShortcut)
    $dictationLink.TargetPath = $dictationLauncher
    $dictationLink.Arguments = ''
    $dictationLink.WorkingDirectory = $dictationRoot
    $dictationLink.IconLocation = $dictationIcon + ',0'
    $dictationLink.Description = 'Dictation'
    $dictationLink.Save()
}
& (Join-Path $dictationRoot '.venv\Scripts\python.exe') (Join-Path $dictationRoot 'dictation\shell.py') @dictationLinks
if ($LASTEXITCODE) { throw 'Could not set shortcut taskbar identities.' }
Write-Host 'Desktop and Start menu shortcuts are ready. Right-click Dictation on the taskbar and choose Pin to taskbar.'
