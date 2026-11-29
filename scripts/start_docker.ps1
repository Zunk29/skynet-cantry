param([switch]$AppOnly)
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
if ($LASTEXITCODE -ne 0) { throw 'Docker Engine is not ready. Start Docker Desktop and enable WSL 2.' }
if ($osType.Trim() -ne 'linux') { throw 'Switch Docker Desktop to Linux containers (WSL 2 backend).' }
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
if (-not (Test-Path -LiteralPath .docker.env)) {
    $bytes = New-Object byte[] 32
    $generator = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $generator.GetBytes($bytes) } finally { $generator.Dispose() }
    $password = -join ($bytes | ForEach-Object { $_.ToString('x2') })
    [IO.File]::WriteAllText((Join-Path (Get-Location) '.docker.env'), "POSTGRES_PASSWORD=$password`n", [Text.UTF8Encoding]::new($false))
}
New-Item -ItemType Directory -Force -Path .local | Out-Null
foreach ($setting in @('SIGNAL_ADMIN_PASSWORD', 'SIGNAL_MANAGER_PASSWORD')) {
    if (-not (Select-String -LiteralPath .env -Pattern "^$setting=.+" -Quiet)) {
        $secretBytes = New-Object byte[] 24
        $secretGenerator = [Security.Cryptography.RandomNumberGenerator]::Create()
        try { $secretGenerator.GetBytes($secretBytes) } finally { $secretGenerator.Dispose() }
        $newSecret = -join ($secretBytes | ForEach-Object { $_.ToString('x2') })
        [IO.File]::AppendAllText((Join-Path (Get-Location) '.env'), "`n$setting=$newSecret`n", [Text.UTF8Encoding]::new($false))
    }
}
docker compose --env-file .docker.env config --quiet
if ($LASTEXITCODE -ne 0) { throw 'Invalid Compose configuration.' }
$services = if ($AppOnly) { @('db', 'db-init', 'viewer', 'api') } else { @('db', 'db-init', 'viewer', 'api', 'stt', 'worker') }
docker compose --env-file .docker.env up --build --detach @services
if ($LASTEXITCODE -ne 0) { throw 'Deployment failed. Read docker compose logs.' }
docker compose --env-file .docker.env ps
if (-not $AppOnly) { & (Join-Path $PSScriptRoot 'start_microphone.ps1') }
