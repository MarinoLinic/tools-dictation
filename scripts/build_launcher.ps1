$ErrorActionPreference = 'Stop'
$dictationRoot = Split-Path -Parent $PSScriptRoot
$dictationCompiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$dictationIcon = Join-Path $dictationRoot 'assets\dictation.ico'
$dictationExecutable = Join-Path $dictationRoot 'Dictation.exe'
if (!(Test-Path -LiteralPath $dictationIcon)) { throw 'Generate the Dictation icon before building the launcher.' }
if (!(Test-Path -LiteralPath $dictationCompiler)) { throw 'The Windows .NET Framework compiler is unavailable.' }
& $dictationCompiler /nologo /target:winexe /optimize+ "/out:$dictationExecutable" "/win32icon:$dictationIcon" /reference:System.Windows.Forms.dll (Join-Path $PSScriptRoot 'Dictation.cs')
if ($LASTEXITCODE) { throw 'Could not build Dictation.exe.' }
Write-Host "Launcher: $dictationExecutable"
