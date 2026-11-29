# Run once from an elevated PowerShell; restart Windows yourself afterwards.
$ErrorActionPreference = 'Stop'
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Open PowerShell as administrator and run this script again. WSL setup requires elevation.'
}
Enable-WindowsOptionalFeature -Online -FeatureName VirtualMachinePlatform -All -NoRestart | Out-Null
Enable-WindowsOptionalFeature -Online -FeatureName Microsoft-Windows-Subsystem-Linux -All -NoRestart | Out-Null
Write-Host 'Windows features enabled. Restart Windows, install Microsoft.WSL and Docker Desktop (WSL 2), then run scripts/start_docker.ps1.'
