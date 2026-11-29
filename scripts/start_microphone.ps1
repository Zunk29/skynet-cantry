$ErrorActionPreference = 'Stop'
$projectDirectory = Split-Path $PSScriptRoot -Parent
$pythonPath = Join-Path $projectDirectory '.venv-audio\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw 'Install the native audio environment first: docs/audio.md'
}

$existing = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -eq 'python.exe' -and $_.CommandLine -like '*-m skynet_audio.bridge*'
}
if (-not $existing) {
    New-Item -ItemType Directory -Force -Path (Join-Path $projectDirectory '.local') | Out-Null
    Start-Process -FilePath $pythonPath -ArgumentList '-m', 'skynet_audio.bridge' -WorkingDirectory $projectDirectory -WindowStyle Hidden -RedirectStandardOutput (Join-Path $projectDirectory '.local\microphone.log') -RedirectStandardError (Join-Path $projectDirectory '.local\microphone-error.log')
}
Write-Output 'Microphone controller is running. Capture starts only from the Signal shift button.'
