<#
.SYNOPSIS
  Makes PostgreSQL listen on every interface and restarts it and the Zirp Site Service.

.DESCRIPTION
  PostgreSQL binds each address in listen_addresses once, at start. A static LAN
  address that is not up yet at that moment (Windows needs a few seconds after
  the network link comes up) is skipped for good: PostgreSQL keeps running on
  127.0.0.1 only, and every client that connects to the LAN address times out.

  listen_addresses = '*' binds all interfaces at once, so start-up order no
  longer matters. Who may log in is still decided by pg_hba.conf and the
  Windows firewall, which this script does not change.

  Run in an elevated PowerShell:
    powershell -ExecutionPolicy Bypass -File scripts\Repair-PostgresListen.ps1
#>
param(
    [string]$DataDir = "",
    [string]$PostgresService = "",
    [string]$SiteService = "SmartParkSiteService"
)
$ErrorActionPreference = "Stop"

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { throw "Run this from an elevated PowerShell (Run as administrator)." }

if (-not $PostgresService) {
    $PostgresService = (Get-Service "postgresql*" | Sort-Object Name -Descending | Select-Object -First 1).Name
    if (-not $PostgresService) { throw "No PostgreSQL Windows service found; pass -PostgresService." }
}
if (-not $DataDir) {
    $path = (Get-CimInstance Win32_Service -Filter "Name='$PostgresService'").PathName
    if ($path -match '-D\s+"([^"]+)"') { $DataDir = $Matches[1] }
    else { throw "Could not read the data directory from the service command line; pass -DataDir." }
}
$conf = Join-Path $DataDir "postgresql.conf"
if (-not (Test-Path $conf)) { throw "$conf not found." }

$text = Get-Content $conf -Raw
$current = [regex]::Match($text, "(?m)^\s*listen_addresses\s*=\s*'([^']*)'").Groups[1].Value
Write-Host "PostgreSQL service : $PostgresService"
Write-Host "listen_addresses   : '$current'"

if ($current -ne "*") {
    $backup = "$conf.bak-" + (Get-Date -Format "yyyyMMdd-HHmmss")
    Copy-Item $conf $backup
    if ($text -match "(?m)^\s*listen_addresses\s*=") {
        $text = [regex]::Replace($text, "(?m)^\s*listen_addresses\s*=.*$",
            "listen_addresses = '*'`t`t# all interfaces: a late LAN address must not be skipped (was '$current')")
    } else {
        $text = $text.TrimEnd() + "`r`nlisten_addresses = '*'`r`n"
    }
    [IO.File]::WriteAllText($conf, $text, (New-Object Text.UTF8Encoding $false))
    Write-Host "Set listen_addresses = '*' (backup: $backup)"
} else {
    Write-Host "listen_addresses is already '*'."
}

Write-Host "Restarting $PostgresService ..."
Restart-Service $PostgresService -Force
Start-Sleep -Seconds 3
Get-NetTCPConnection -State Listen -LocalPort 5432 -ErrorAction SilentlyContinue |
    Select-Object LocalAddress, LocalPort | Format-Table -AutoSize

if (Get-Service $SiteService -ErrorAction SilentlyContinue) {
    Write-Host "Restarting $SiteService ..."
    Restart-Service $SiteService -Force
    $deadline = (Get-Date).AddSeconds(120)
    do {
        Start-Sleep -Seconds 3
        $up = Get-NetTCPConnection -State Listen -LocalPort 8760 -ErrorAction SilentlyContinue
    } until ($up -or (Get-Date) -gt $deadline)
    if ($up) { Write-Host "Site Service is listening on 8760." }
    else { Write-Warning "Site Service is not listening yet; see C:\ProgramData\SmartParkEdge\logs\site-service.log" }
}
