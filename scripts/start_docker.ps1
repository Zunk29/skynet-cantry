param([switch]$AppOnly, [switch]$Nvidia, [switch]$NoMicrophone)

$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    $installations = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\resources\bin'),
        'C:\Program Files\Docker\Docker\resources\bin'
    )
    foreach ($directory in $installations) {
        if (Test-Path -LiteralPath (Join-Path $directory 'docker.exe')) {
            $env:PATH = "$directory;$env:PATH"
            break
        }
    }
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Install Docker Desktop with the WSL 2 backend first.'
}
$osType = docker info --format '{{.OSType}}'
if ($LASTEXITCODE -ne 0) {
    throw 'Docker Engine is not ready. Start Docker Desktop and enable WSL 2.'
}
if ($osType.Trim() -ne 'linux') {
    throw 'Switch Docker Desktop to Linux containers (WSL 2 backend).'
}
if (-not (Test-Path -LiteralPath .env)) {
    Copy-Item -LiteralPath .env.example -Destination .env
}
if (-not (Test-Path -LiteralPath .docker.env)) {
    $bytes = New-Object byte[] 32
    $generator = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $generator.GetBytes($bytes)
    } finally {
        $generator.Dispose()
    }
    $password = -join ($bytes | ForEach-Object { $_.ToString('x2') })
    [IO.File]::WriteAllText((Join-Path (Get-Location) '.docker.env'), "POSTGRES_PASSWORD=$password`n", [Text.UTF8Encoding]::new($false))
}
New-Item -ItemType Directory -Force -Path .local | Out-Null
if (-not (Select-String -LiteralPath .env -Pattern '^SIGNAL_ADMIN_PASSWORD=.+' -Quiet)) {
    $secretBytes = New-Object byte[] 24
    $secretGenerator = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $secretGenerator.GetBytes($secretBytes)
    } finally {
        $secretGenerator.Dispose()
    }
    $newSecret = -join ($secretBytes | ForEach-Object { $_.ToString('x2') })
    [IO.File]::AppendAllText((Join-Path (Get-Location) '.env'), "`nSIGNAL_ADMIN_PASSWORD=$newSecret`n", [Text.UTF8Encoding]::new($false))
}
$composeArgs = @('--env-file', '.docker.env')
if ($Nvidia -and -not $AppOnly) {
    $composeArgs += @('-f', 'compose.yaml', '-f', 'compose.nvidia.yaml')
}
docker compose @composeArgs config --quiet
if ($LASTEXITCODE -ne 0) {
    throw 'Invalid Compose configuration.'
}
$services = if ($AppOnly) {
    @('db', 'db-init', 'viewer', 'api')
} else {
    @('db', 'db-init', 'viewer', 'api', 'stt', 'worker')
}
$startMicrophone = -not ($AppOnly -or $NoMicrophone)
$previousMicrophoneControl = $env:SIGNAL_MICROPHONE_CONTROL
try {
    $env:SIGNAL_MICROPHONE_CONTROL = if ($startMicrophone) { '1' } else { '0' }
    docker compose @composeArgs up --build --detach @services
    if ($LASTEXITCODE -ne 0) {
        throw 'Deployment failed. Read docker compose logs.'
    }
} finally {
    $env:SIGNAL_MICROPHONE_CONTROL = $previousMicrophoneControl
}
docker compose @composeArgs ps
if ($startMicrophone) {
    & (Join-Path $PSScriptRoot 'start_microphone.ps1')
}
