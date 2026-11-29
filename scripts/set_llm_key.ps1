$ErrorActionPreference = 'Stop'

$projectRoot = Split-Path -Parent $PSScriptRoot
$envPath = Join-Path $projectRoot '.env'
$templatePath = Join-Path $projectRoot '.env.example'
$content = if (Test-Path -LiteralPath $envPath) {
    [System.IO.File]::ReadAllText($envPath)
} else {
    [System.IO.File]::ReadAllText($templatePath)
}

$secureKey = Read-Host 'Enter LLM_API_KEY (hidden input)' -AsSecureString
$pointer = [IntPtr]::Zero
$temporaryPath = Join-Path $projectRoot ('.env.' + [Guid]::NewGuid().ToString('N') + '.tmp')
try {
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
    $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    if ($key -cnotmatch '\A[!-~]+\z') {
        throw 'The key must be nonempty ASCII without spaces or line breaks.'
    }
    $escaped = $key.Replace('\', '\\').Replace('"', '\"')
    $assignment = 'LLM_API_KEY="' + $escaped + '"'
    $pattern = [regex]'(?m)^[\t ]*(?:export[\t ]+)?LLM_API_KEY[\t ]*=[^\r\n]*'
    if ($pattern.IsMatch($content)) {
        $content = $pattern.Replace($content, [System.Text.RegularExpressions.MatchEvaluator]{ param($match) $assignment })
    } else {
        $content = $content.TrimEnd("`r", "`n") + "`n" + $assignment + "`n"
    }
    [System.IO.File]::WriteAllText($temporaryPath, $content, [System.Text.UTF8Encoding]::new($false))
    if (Test-Path -LiteralPath $envPath) {
        [System.IO.File]::Replace($temporaryPath, $envPath, [NullString]::Value)
    } else {
        [System.IO.File]::Move($temporaryPath, $envPath)
    }
    Write-Host 'Saved LLM_API_KEY in the project .env. URL and model were preserved.'
    if (Test-Path Env:LLM_API_KEY) {
        Write-Warning 'An LLM_API_KEY environment variable overrides .env. Restart from a terminal without that override.'
    }
} finally {
    if ($pointer -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    }
    $key = $null
    $escaped = $null
    $assignment = $null
    $content = $null
    $secureKey.Dispose()
    if (Test-Path -LiteralPath $temporaryPath) {
        [System.IO.File]::Delete($temporaryPath)
    }
}
