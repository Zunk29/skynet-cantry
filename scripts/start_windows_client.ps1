param(
    [uri]$ServerUrl = 'http://127.0.0.1:8787',
    [switch]$Capture
)

$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)

if (-not $ServerUrl.IsAbsoluteUri -or $ServerUrl.Scheme -notin @('http', 'https') -or
    $ServerUrl.UserInfo -or ($ServerUrl.Scheme -eq 'http' -and -not $ServerUrl.IsLoopback)) {
    throw 'Use HTTPS or an HTTP loopback address through an SSH tunnel.'
}

if ($Capture) {
    $pythonPath = Join-Path $PWD.Path '.venv-audio\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $pythonPath)) {
        throw 'Install the native audio environment first: docs/audio.md'
    }
}

Start-Process $ServerUrl.AbsoluteUri
if ($Capture) {
    & $pythonPath -m skynet_audio.cli listen --capture-only
    exit $LASTEXITCODE
}
