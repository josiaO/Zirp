#requires -Version 5.1
<#
.SYNOPSIS
    Zirp release control: activate a version, roll back, manage services, back up.

.DESCRIPTION
    Installed per machine at  C:\Program Files\Zirp\bin\zirpctl.ps1  by Zirp-Setup.exe.

    Layout
        C:\Program Files\Zirp\versions\<version>\   one complete, read-only release
        C:\Program Files\Zirp\current               junction -> the active version
        C:\Program Files\Zirp\bin\                  this tool and the desktop launcher
        C:\ProgramData\SmartParkEdge\               all site data (never touched by upgrades)
            config\zirp.env  config\portal.env     settings
            backups\pre-upgrade\                    database dump taken before every upgrade
            logs\install\                           a log of every zirpctl run

    Services point at ...\current, so switching versions is: stop, switch the
    junction, start, check health. A failed health check switches back.

    Commands
        zirpctl status
        zirpctl activate -Version 1.4.0 [-Role COMBINED|SERVER|EDGE|OPERATOR|KIOSK] [-KioskUser NAME] [-HvxHost service|task]
        zirpctl rollback [-To 1.3.2] [-RestoreDatabase] [-Force]
        zirpctl services start|stop|restart|install|remove
        zirpctl backup [-Label manual] [-Daily]   (-Daily: the nightly copy, backups\daily, last 7 kept)
        zirpctl reset-admin          (Site Server: new password for the admin account, shown on screen only)
        zirpctl reset-second-factor -User NAME   (Site Server: turn two-step sign-in off for someone who lost the phone)
        zirpctl postgres-setup       (Site Server: set up, repair or update the PostgreSQL that comes with Zirp)
        zirpctl postgres-lan         (Site Server: let Edge Nodes reach PostgreSQL on the site LAN)
        zirpctl kiosk-network [list|add|remove|apply] [10.20.30.0/24] [-TlsPort 8761]
                                     (Site Server: which other private networks payment kiosks may come from)
        zirpctl service-accounts [status|restricted|standard]
                                     (restricted: services without administrator rights; only administrators
                                      and "Zirp technicians" start and stop them)
        zirpctl lane-login list|add|remove [-Node NAME]      (Site Server: a database login for each lane PC)
        zirpctl lane-login use|keep|undo [-User LOGIN]       (lane PC: use it instead of the site's login)
        zirpctl report               (deployment report: logs\install\deployment-report-latest.md)
        zirpctl uninstall            (services, tasks, firewall rules, junction; no data. The site database's files stay)
        zirpctl purge-data -Force    (deletes C:\ProgramData\SmartParkEdge)
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)][string]$Command = "status",
    [Parameter(Position = 1)][string]$Action = "",
    [Parameter(Position = 2)][string]$Network = "",
    # kiosk-network: the site's secure kiosk port, 0 = off. Remembered until it is given again.
    [int]$TlsPort = -1,
    [string]$Version = "",
    [string]$To = "",
    [ValidateSet("", "COMBINED", "SERVER", "EDGE", "OPERATOR", "KIOSK")][string]$Role = "",
    [string]$KioskUser = "",
    [string]$User = "",
    [string]$Node = "",
    # Plain words, not a [switch]: "powershell -File" passes "$true" as text,
    # which a switch cannot bind (the installer calls us that way).
    [ValidateSet("", "service", "task")][string]$HvxHost = "",
    [switch]$RestoreDatabase,
    # services stop -Hold: keep every Zirp service from starting again (installer file copy).
    [switch]$Hold,
    [switch]$Force,
    # backup -Daily: the nightly copy (backups\daily, last week kept), not a pre-upgrade one.
    [switch]$Daily,
    [string]$Label = "manual",
    [string]$Root = "",
    [int]$HealthTimeoutSeconds = 180
)

$ErrorActionPreference = "Stop"
if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
$Root = (Resolve-Path $Root).Path
$Versions = Join-Path $Root "versions"
$Current = Join-Path $Root "current"
$PgRoot = Join-Path $Root "postgresql"      # the PostgreSQL that comes with Zirp, one folder per version
$DataDir = Join-Path $env:ProgramData "SmartParkEdge"
$ConfigDir = Join-Path $DataDir "config"
$BackupDir = Join-Path $DataDir "backups\pre-upgrade"
$InstallLogDir = Join-Path $DataDir "logs\install"
$ServiceLogDir = Join-Path $DataDir "logs\services"
$RegKey = "HKLM:\SOFTWARE\Zirp"

$SiteService = "SmartParkSiteService"
$MediaService = "SmartParkMediaService"
$WorkerService = "SmartParkRecognitionWorker"
$HvxService = "SmartParkHvxHost"
$PortalService = "SmartParkPortal"
$CacheService = "SmartParkCache"
# Stopped in this order; the shared cache goes last because the others use it.
$AllServices = @($PortalService, $WorkerService, $MediaService, $HvxService, $SiteService, $CacheService)
# Local Redis for short-lived lane state shared by the Zirp services. Loopback
# only, nothing written to disk (PostgreSQL holds every record). A port away
# from 6379 so it never clashes with another Redis on the PC.
$CachePort = 6391
$HvxTask = "SmartPark HVX Host"
$KioskTask = "Zirp Kiosk"
$LegacyTasks = @("SmartPark Site Service", "SmartPark Recognition Worker", "SmartPark HVX Host", "SmartPark Media Service")

New-Item -ItemType Directory -Force -Path $InstallLogDir | Out-Null
$RunLog = Join-Path $InstallLogDir ("zirpctl-{0}-{1}.log" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $Command)
Start-Transcript -Path $RunLog -Force | Out-Null

function Assert-Admin {
    $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Run zirpctl from an elevated (Administrator) PowerShell."
    }
}

# ------------------------------------------------------------------ state

$StateFile = Join-Path $DataDir "install\state.json"
# Present only while an activation runs. Left behind = it was interrupted
# (power cut, killed installer); the next activate and the report say so.
$ActivationMarker = Join-Path $DataDir "install\activation-in-progress.json"
$Warnings = New-Object System.Collections.Generic.List[string]

function Write-TextFile([string]$Path, [string]$Text) {
    # UTF-8 without BOM: read by the installer and by people.
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Path) | Out-Null
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding $false))
}

function Get-State {
    # The installer writes HKLM\SOFTWARE\Zirp; zirpctl also keeps state.json
    # (authoritative when both exist, and readable without registry rights).
    $s = @{ CurrentVersion = ""; PreviousVersion = ""; Role = ""; KioskUser = ""; HvxAsService = "0"; LastBackup = ""; ServiceAccounts = "" }
    if (Test-Path $RegKey) {
        $k = Get-ItemProperty $RegKey -ErrorAction SilentlyContinue
        foreach ($name in @($s.Keys)) { if ($k -and $null -ne $k.$name -and "$($k.$name)" -ne "") { $s[$name] = [string]$k.$name } }
    }
    if (Test-Path $StateFile) {
        try {
            $j = Get-Content $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json
            foreach ($name in @($s.Keys)) { if ($null -ne $j.$name -and "$($j.$name)" -ne "") { $s[$name] = [string]$j.$name } }
        } catch { Write-Warning "Ignoring unreadable $StateFile" }
    }
    return $s
}

function Set-State([hashtable]$Values) {
    $s = Get-State
    foreach ($name in $Values.Keys) { $s[$name] = [string]$Values[$name] }
    $s["InstallDir"] = $Root
    Write-TextFile $StateFile ($s | ConvertTo-Json)
    try {
        if (-not (Test-Path $RegKey)) { New-Item -Path $RegKey -Force -ErrorAction Stop | Out-Null }
        foreach ($name in $s.Keys) { Set-ItemProperty -Path $RegKey -Name $name -Value ([string]$s[$name]) -ErrorAction Stop }
    } catch {
        Write-Warning "Could not update HKLM\SOFTWARE\Zirp ($($_.Exception.Message)); state is kept in $StateFile."
    }
}

function Add-History([string]$Event, [hashtable]$Data) {
    $line = @{ utc = (Get-Date).ToUniversalTime().ToString("o"); event = $Event } + $Data
    Add-Content -Path (Join-Path $InstallLogDir "history.jsonl") -Value ($line | ConvertTo-Json -Compress) -Encoding UTF8
}

function Get-InstalledVersions {
    if (-not (Test-Path $Versions)) { return @() }
    return @(Get-ChildItem $Versions -Directory | Where-Object { Test-Path (Join-Path $_.FullName "VERSION") } |
        Sort-Object { try { [version]($_.Name -replace '[^0-9.].*$', '') } catch { [version]"0.0" } } | ForEach-Object { $_.Name })
}

function Get-ActiveVersion {
    if (-not (Test-Path $Current)) { return "" }
    $item = Get-Item $Current -Force
    if ($item.LinkType -eq "Junction" -and $item.Target) { return Split-Path -Leaf ([string]@($item.Target)[0]) }
    return ""
}

function Set-ActiveVersion([string]$Ver) {
    $target = Join-Path $Versions $Ver
    if (-not (Test-Path (Join-Path $target "VERSION"))) { throw "Version $Ver is not installed ($target)." }
    if (Test-Path $Current) {
        $item = Get-Item $Current -Force
        if ($item.LinkType -ne "Junction") { throw "$Current exists and is not a junction; refusing to replace it." }
        # rmdir on a junction removes the link only, never the target's files.
        & cmd.exe /c rmdir "`"$Current`"" | Out-Null
    }
    & cmd.exe /c mklink /J "`"$Current`"" "`"$target`"" | Out-Null
    if ((Get-ActiveVersion) -ne $Ver) { throw "Could not point $Current at $target." }
    Write-Host "Active version: $Ver"
}

function Get-RoleInfo([string]$R) {
    switch ($R) {
        "COMBINED" { return @{ Deployment = "SITE_SERVER"; Station = ""; Services = $true; Cameras = $true } }
        "SERVER"   { return @{ Deployment = "SITE_SERVER"; Station = ""; Services = $true; Cameras = $false } }
        "EDGE"     { return @{ Deployment = "EDGE_NODE"; Station = ""; Services = $true; Cameras = $true } }
        "OPERATOR" { return @{ Deployment = "OPERATOR_CLIENT"; Station = ""; Services = $false; Cameras = $false } }
        "KIOSK"    { return @{ Deployment = "OPERATOR_CLIENT"; Station = "KIOSK"; Services = $false; Cameras = $false } }
        default    { throw "Unknown role '$R'." }
    }
}

function Get-ApiPort {
    $path = Join-Path $DataDir "deployment.json"
    if (Test-Path $path) {
        try { $d = Get-Content $path -Raw -Encoding UTF8 | ConvertFrom-Json; if ($d.server_bind_port) { return [int]$d.server_bind_port } } catch {}
    }
    return 8760
}

# ------------------------------------------------------------------ prerequisites and legacy

function Test-VcX64Installed([string]$Installer) {
    $k = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\X64" -ErrorAction SilentlyContinue
    if (-not $k -or $k.Installed -ne 1) { return $false }
    try {
        $have = [version]("{0}.{1}.{2}" -f $k.Major, $k.Minor, $k.Bld)
        $fv = (Get-Item $Installer).VersionInfo.FileVersion -replace '[^0-9.].*$', ''
        $want = [version](($fv.Split(".") | Select-Object -First 3) -join ".")
        return $have -ge $want
    } catch { return $true }
}

function Test-Vc2005X86Installed {
    return [bool](Get-ChildItem (Join-Path $env:windir "WinSxS") -Directory -Filter "x86_microsoft.vc80.crt_1fc8b3b9a1e18e3b_*" -ErrorAction SilentlyContinue | Select-Object -First 1)
}

function Invoke-RuntimeProbe([string]$Exe, [string[]]$Arguments) {
    <# Run a bundled interpreter with only Windows' own folders on PATH, so a
       runtime DLL left by some other program cannot make the check pass.
       Returns "" when it worked, otherwise what failed. #>
    if (-not (Test-Path $Exe)) { return "" }
    $oldPath = $env:PATH; $oldPythonPath = $env:PYTHONPATH
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $env:PATH = "$env:windir\system32;$env:windir"
        $env:PYTHONPATH = ""
        $out = & $Exe @Arguments 2>&1
        $code = $LASTEXITCODE
    } catch {
        $out = $_.Exception.Message; $code = 1
    } finally {
        $env:PATH = $oldPath; $env:PYTHONPATH = $oldPythonPath
        $ErrorActionPreference = $previousPreference
    }
    if ($code -eq 0) { return "" }
    $text = (($out | ForEach-Object { "$_" }) -join " ").Trim()
    if (-not $text) { $text = "exit $code" }
    return $text.Substring(0, [Math]::Min(400, $text.Length))
}

function Test-VcX64Works([string]$VersionDir) {
    # Plate recognition (onnxruntime) loads msvcp140.dll from Windows; PySide6
    # carries its own copy, so the desktop opening proves nothing.
    $py = Join-Path $VersionDir "python64\python.exe"
    if (-not (Test-Path (Join-Path $VersionDir "python64\Lib\site-packages\onnxruntime"))) {
        return Invoke-RuntimeProbe $py @("-c", "import ctypes; ctypes.WinDLL('msvcp140.dll')")
    }
    return Invoke-RuntimeProbe $py @("-c", "import onnxruntime")
}

function Test-CameraSdkLoads([string]$VersionDir) {
    # Loads the vendor DLLs in the 32-bit host interpreter: needs VC++ 2005 x86.
    $py32 = Join-Path $VersionDir "python32\python.exe"
    $probe = Join-Path $VersionDir "tools\hvx_sdk_host\check_runtime.py"
    $vendor = Join-Path $VersionDir "vendor"
    if (-not (Test-Path $py32) -or -not (Test-Path $probe) -or -not (Test-Path (Join-Path $vendor "NetSDK.dll"))) { return "" }
    return Invoke-RuntimeProbe $py32 @($probe, "--vendor-dir", $vendor)
}

function Install-VcX64([string]$Installer) {
    Write-Host "Installing the Microsoft VC++ x64 runtime..."
    $p = Start-Process -FilePath $Installer -ArgumentList "/install", "/quiet", "/norestart" -Wait -PassThru
    Add-History "prerequisite" @{ name = "vc_redist.x64"; exit = $p.ExitCode }
    if ($p.ExitCode -notin @(0, 1638, 3010)) { throw "The Microsoft VC++ x64 runtime could not be installed (exit $($p.ExitCode)). Install vc_redist.x64.exe from Microsoft and run setup again." }
    if ($p.ExitCode -eq 3010) { $Warnings.Add("Windows asks for a restart to finish the VC++ runtime update. Restart this PC when convenient.") }
}

function Install-Vc2005X86([string]$Installer) {
    Write-Host "Installing the Microsoft VC++ 2005 x86 runtime (camera SDK)..."
    # The package is an IExpress cabinet whose own command is "msiexec /i
    # vcredist.msi" without a quiet flag, so its switches cannot make it
    # silent. Extract the MSI and run it quietly, with a log.
    $tmp = Join-Path $env:TEMP ("zirp-vc2005-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null
    try {
        $x = Start-Process -FilePath $Installer -ArgumentList "/C", "/T:$tmp", "/Q" -Wait -PassThru
        $msi = Join-Path $tmp "vcredist.msi"
        if ($x.ExitCode -ne 0 -or -not (Test-Path $msi)) {
            Add-History "prerequisite" @{ name = "vc_redist.x86 (2005)"; exit = $x.ExitCode; step = "extract" }
            return $(if ($x.ExitCode) { $x.ExitCode } else { 2 })
        }
        $log = Join-Path $InstallLogDir "vc2005-x86-msi.log"
        $p = Start-Process -FilePath "msiexec.exe" -ArgumentList "/i", "`"$msi`"", "/qn", "/norestart", "/l*v", "`"$log`"" -Wait -PassThru
        Add-History "prerequisite" @{ name = "vc_redist.x86 (2005)"; exit = $p.ExitCode; log = $log }
        return $p.ExitCode
    } finally {
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Install-Prerequisites([string]$VersionDir, [string]$R) {
    <# Installs the Microsoft runtimes, then proves each one by loading the
       code that needs it. A registry entry or an installer exit code alone is
       not taken as proof: a runtime that is "installed" but does not load is
       installed again, and still failing is reported. #>
    $info = Get-RoleInfo $R
    if (-not $info.Services) {
        Write-Host "Role $R runs no local services: no runtimes needed beyond those bundled with Zirp."
        return
    }
    $vc64 = Join-Path $VersionDir "vendor\vc_redist.x64.exe"
    if (Test-Path $vc64) {
        $installed = $false
        if (Test-VcX64Installed $vc64) { Write-Host "VC++ x64 runtime: registered as installed" }
        else { Install-VcX64 $vc64; $installed = $true }
        $why = Test-VcX64Works $VersionDir
        if ($why -and -not $installed) {
            Write-Warning "VC++ x64 runtime is registered but does not load ($why). Installing it again."
            Install-VcX64 $vc64
            $why = Test-VcX64Works $VersionDir
        }
        if ($why) {
            throw "The Microsoft VC++ x64 runtime does not work on this PC, so plate recognition cannot start: $why. Install vc_redist.x64.exe from Microsoft, restart Windows if asked, and run setup again."
        }
        Write-Host "VC++ x64 runtime: verified (plate recognition libraries load)."
    }
    $vc86 = Join-Path $VersionDir "vendor\vc_redist.x86.exe"
    if ($info.Cameras -and (Test-Path $vc86)) {
        # Visual C++ 2005 x86, required by the camera vendor's 32-bit SDK.
        $installed = $false
        if (Test-Vc2005X86Installed) { Write-Host "VC++ 2005 x86 runtime: registered as installed" }
        else {
            $code = Install-Vc2005X86 $vc86; $installed = $true
            if ($code -notin @(0, 1638, 3010)) { Write-Warning "The VC++ 2005 x86 runtime installer returned code $code." }
        }
        $why = Test-CameraSdkLoads $VersionDir
        if ($why -and -not $installed) {
            Write-Warning "Camera SDK does not load ($why). Installing the VC++ 2005 x86 runtime again."
            [void](Install-Vc2005X86 $vc86)
            $why = Test-CameraSdkLoads $VersionDir
        }
        if ($why) {
            $Warnings.Add("The camera vendor SDK does not load on this PC, so cameras that use it will not connect: $why. Install the Microsoft Visual C++ 2005 SP1 x86 redistributable and run setup again (other IP cameras are not affected).")
        } else {
            Write-Host "VC++ 2005 x86 runtime: verified (camera SDK DLLs load)."
        }
    }
}

function Move-LegacyRegistrations {
    <# Older USB kits installed into a user's profile and registered the same
       service names from there. Remove those registrations (files are left in
       place) and carry the old settings file over to ProgramData once. #>
    foreach ($svc in $AllServices + @("SmartParkMockPayments")) {
        $row = Get-CimInstance Win32_Service -Filter "Name='$svc'" -ErrorAction SilentlyContinue
        if (-not $row) { continue }
        $exe = ([string]$row.PathName).Trim().Trim('"')
        if ($exe -like "$Root\*") { continue }
        if ($svc -eq "SmartParkSiteService" -and $exe -match '\\vendor\\nssm\\nssm\.exe$') {
            $oldRoot = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $exe))
            $oldEnv = Join-Path $oldRoot ".env"
            $newEnv = Join-Path $ConfigDir "zirp.env"
            if ((Test-Path $oldEnv) -and -not (Test-Path $newEnv)) {
                New-Item -ItemType Directory -Force -Path $ConfigDir | Out-Null
                Copy-Item $oldEnv $newEnv
                Write-Host "Settings carried over from $oldEnv to $newEnv"
            }
            $oldPortalEnv = Join-Path $oldRoot "portal\.env.local"
            if ((Test-Path $oldPortalEnv) -and -not (Test-Path (Join-Path $ConfigDir "portal.env"))) {
                Copy-Item $oldPortalEnv (Join-Path $ConfigDir "portal.env")
            }
            Add-History "legacy-install-detached" @{ path = $oldRoot }
            Write-Host "Old per-user install found at $oldRoot. Its services are removed; its files are kept (delete them when the new install is confirmed)."
        }
        Write-Host "Removing legacy service registration $svc ($exe)"
        & sc.exe stop $svc 2>$null | Out-Null
        Start-Sleep -Milliseconds 500
        & sc.exe delete $svc 2>$null | Out-Null
    }
    foreach ($task in $LegacyTasks) {
        $t = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
        if ($t -and -not (($t.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments) $($_.WorkingDirectory)" }) -join " ").Contains($Root)) {
            Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
            Write-Host "Removed legacy scheduled task '$task'"
        }
    }
}

# ------------------------------------------------------------------ services

function Invoke-Nssm {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Arguments)
    $nssm = Join-Path $Current "vendor\nssm\nssm.exe"
    # nssm writes its errors to stderr; with ErrorActionPreference Stop,
    # PowerShell 5.1 turned that into a bare "Error creating service!" with no
    # service name. Capture the text and report it with the command.
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { $out = (& $nssm @Arguments 2>&1 | ForEach-Object { "$_" }) -join " "; $code = $LASTEXITCODE }
    finally { $ErrorActionPreference = $previousPreference }
    if ($code -ne 0) {
        $text = ($out -replace '\s+', ' ').Trim()
        throw "nssm $($Arguments[0]) $($Arguments[1]) failed (exit $code): $text"
    }
}

function Get-ZirpServiceState([string]$Name) {
    # sc.exe rather than Get-Service: no service handle stays open in this
    # PowerShell process, and an open handle is what keeps a deleted service
    # "marked for deletion".
    $out = (& sc.exe queryex $Name 2>$null) -join "`n"
    if ($LASTEXITCODE -eq 1060 -or $out -notmatch 'STATE') { return @{ Exists = $false; State = ""; ProcessId = 0 } }
    $state = if ($out -match 'STATE\s*:\s*\d+\s+(\w+)') { $Matches[1] } else { "UNKNOWN" }
    $procId = if ($out -match 'PID\s*:\s*(\d+)') { [int]$Matches[1] } else { 0 }
    return @{ Exists = $true; State = $state; ProcessId = $procId }
}

function Stop-ZirpProcessTree([int]$ProcessId) {
    if ($ProcessId -le 0) { return }
    & taskkill.exe /PID $ProcessId /T /F 2>$null | Out-Null
}

$ServiceStopSeconds = 45   # nssm alone may take 25 s (Ctrl+C 15 s, window 5 s, threads 5 s)
$script:ForcedStops = @()

function Stop-ZirpService([string]$Name) {
    # One service, waited for. Callers stop dependents first: Windows refuses
    # to stop a service while a service that depends on it is running, which
    # is how the Site Service used to ignore an upgrade's stop and get killed.
    $s = Get-ZirpServiceState $Name
    if (-not $s.Exists -or $s.State -eq "STOPPED") { return }
    & sc.exe stop $Name 2>$null | Out-Null
    $deadline = (Get-Date).AddSeconds($ServiceStopSeconds)
    while ((Get-Date) -lt $deadline) {
        $s = Get-ZirpServiceState $Name
        if (-not $s.Exists -or $s.State -eq "STOPPED") { return }
        Start-Sleep -Milliseconds 500
    }
    # Still running: force it. Disable it first, or Windows counts the kill as
    # a crash and starts it again 5 s later (sc failure restart/5000) while
    # files are being switched - a half-old, half-new Site Service.
    Write-Warning "$Name did not stop within $ServiceStopSeconds s; stopping it by force."
    & sc.exe config $Name start= disabled 2>$null | Out-Null
    $script:ForcedStops += $Name
    Stop-ZirpProcessTree $s.ProcessId
    for ($i = 0; $i -lt 30; $i++) {
        $s = Get-ZirpServiceState $Name
        if (-not $s.Exists -or $s.State -eq "STOPPED") { return }
        Start-Sleep -Milliseconds 500
    }
    Write-Warning "$Name could not be stopped (state $($s.State), process $($s.ProcessId)). If setup fails, restart the PC and run Zirp Setup again (Repair)."
}

function Remove-ZirpService([string]$Name) {
    if (-not (Get-ZirpServiceState $Name).Exists) { return }
    Stop-ZirpService $Name
    & sc.exe delete $Name 2>$null | Out-Null
    # Deletion completes only when no program holds the service open
    # (Services, Task Manager, Event Viewer, a monitoring tool). Creating it
    # again before that fails with nssm's "Error creating service!".
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {
        if (-not (Get-ZirpServiceState $Name).Exists) { return }
        Start-Sleep -Milliseconds 500
    }
    throw ("Windows has not finished removing the service $Name (it is marked for deletion because a program " +
           "still has it open). Close the Services, Task Manager and Event Viewer windows, then run Zirp Setup " +
           "again (Repair). If it still fails, restart the PC first.")
}

function Register-ZirpService {
    param([string]$Name, [string]$DisplayName, [string]$Exe, [string[]]$Arguments, [string]$WorkDir,
          [string[]]$DependsOn = @(), [string[]]$Environment = @())
    Remove-ZirpService $Name
    Invoke-Nssm install $Name $Exe @Arguments
    Invoke-Nssm set $Name DisplayName $DisplayName
    Invoke-Nssm set $Name Description "Zirp parking runtime. Restarts automatically. Logs: $ServiceLogDir"
    Invoke-Nssm set $Name AppDirectory $WorkDir
    Invoke-Nssm set $Name ObjectName LocalSystem
    Invoke-Nssm set $Name Start SERVICE_AUTO_START
    Invoke-Nssm set $Name AppExit Default Restart
    Invoke-Nssm set $Name AppRestartDelay 2000
    Invoke-Nssm set $Name AppThrottle 15000
    Invoke-Nssm set $Name AppStopMethodConsole 15000
    Invoke-Nssm set $Name AppStopMethodWindow 5000
    Invoke-Nssm set $Name AppStopMethodThreads 5000
    $log = Join-Path $ServiceLogDir "$Name.log"
    Invoke-Nssm set $Name AppStdout $log
    Invoke-Nssm set $Name AppStderr $log
    Invoke-Nssm set $Name AppStdoutCreationDisposition 4
    Invoke-Nssm set $Name AppStderrCreationDisposition 4
    Invoke-Nssm set $Name AppRotateFiles 1
    # Rotate while running too: services run for months between restarts,
    # and with rotation at start-up only, one log grew until the disk filled.
    Invoke-Nssm set $Name AppRotateOnline 1
    Invoke-Nssm set $Name AppRotateBytes 10485760
    if ($Environment.Count) { Invoke-Nssm set $Name AppEnvironmentExtra @Environment }
    if ($DependsOn.Count) { Invoke-Nssm set $Name DependOnService @DependsOn }
    & sc.exe failure $Name reset= 86400 actions= restart/5000/restart/15000/restart/60000 | Out-Null
    & sc.exe failureflag $Name 1 | Out-Null
    Set-ServiceIdentity $Name
}

function Get-PythonEnvironment([string]$NodeRole, [bool]$WithCache = $true) {
    $vars = @(
        "SMARTPARK_DEPLOYMENT_PROFILE=PRODUCTION",
        "SMARTPARK_NODE_ROLE=$NodeRole",
        "SMARTPARK_HOME=$Current",
        "SMARTPARK_LOG_DIR=$DataDir\logs",
        "PYTHONPATH=$Current",
        "PYTHONUNBUFFERED=1",
        "SMARTPARK_HVX_VENDOR_DIR=$Current\vendor"
    )
    $mediamtx = Join-Path $Current "vendor\mediamtx\mediamtx.exe"
    if (Test-Path $mediamtx) { $vars += "SMARTPARK_MEDIAMTX_BIN=$mediamtx" }
    # Only where the cache service is registered (roles with cameras); elsewhere
    # every process would keep trying a Redis that does not exist.
    if ($WithCache -and (Test-Path (Get-RedisExe))) { $vars += "SMARTPARK_REDIS_URL=redis://127.0.0.1:$CachePort/0" }
    return $vars
}

function Get-RedisExe { return (Join-Path $Current "vendor\redis\redis-server.exe") }

function Register-CacheService {
    # Returns $true when the shared cache service was registered.
    $exe = Get-RedisExe
    if (-not (Test-Path $exe)) {
        Write-Host "No bundled Redis in this release; Zirp keeps lane state in memory."
        return $false
    }
    $conf = Join-Path $ConfigDir "redis.conf"
    $lines = @(
        "# Written by zirpctl on every install: Zirp's shared lane cache.",
        "bind 127.0.0.1",
        "protected-mode yes",
        "port $CachePort",
        'save ""',
        "appendonly no",
        "maxmemory 64mb",
        "maxmemory-policy allkeys-lru",
        "databases 4",
        "loglevel notice"
    )
    Set-Content -Path $conf -Value $lines -Encoding ascii
    Register-ZirpService -Name $CacheService -DisplayName "Zirp Shared Cache (Redis)" -Exe $exe `
        -Arguments @($conf) -WorkDir (Split-Path $exe)
    return $true
}

function Get-PortalEnvironment([int]$ApiPort) {
    $vars = @("NODE_ENV=production", "NEXT_TELEMETRY_DISABLED=1", "PORT=3000", "HOSTNAME=0.0.0.0",
             "ZIRP_API_URL=http://127.0.0.1:$ApiPort")
    $file = Join-Path $ConfigDir "portal.env"
    if (Test-Path $file) {
        foreach ($line in Get-Content $file -Encoding UTF8) {
            $t = $line.Trim()
            if (-not $t -or $t.StartsWith("#") -or -not $t.Contains("=")) { continue }
            $key = $t.Split("=", 2)[0].Trim()
            $vars = @($vars | Where-Object { -not $_.StartsWith("$key=") }) + $t
        }
    }
    return $vars
}

function Register-HvxLogonTask {
    $py32 = Join-Path $Current "python32\python.exe"
    $work = Join-Path $Current "tools\hvx_sdk_host"
    $taskAction = New-ScheduledTaskAction -Execute $py32 -Argument "hvx_host.py" -WorkingDirectory $work
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 `
        -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    $principal = New-ScheduledTaskPrincipal -GroupId "S-1-5-32-545" -RunLevel Limited
    Register-ScheduledTask -TaskName $HvxTask -Action $taskAction -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
}

function Register-FirewallRules([bool]$Cameras, [bool]$Portal = $true) {
    $rules = @(@{ Name = "Zirp Site API"; Protocol = "TCP"; Port = (Get-ApiPort) })
    # Only a Site Server runs the portal; an open port with nothing behind it
    # on an Edge Node is noise for whoever checks the firewall.
    if ($Portal) { $rules += @{ Name = "Zirp Portal"; Protocol = "TCP"; Port = 3000 } }
    else { Remove-NetFirewallRule -DisplayName "Zirp Portal" -ErrorAction SilentlyContinue }
    if ($Cameras -and (Test-Path (Join-Path $Current "vendor\mediamtx\mediamtx.exe"))) {
        $rules += @(@{ Name = "Zirp MediaMTX WebRTC"; Protocol = "TCP"; Port = 8889 },
                    @{ Name = "Zirp MediaMTX ICE"; Protocol = "UDP"; Port = 8189 },
                    @{ Name = "Zirp MediaMTX ICE TCP"; Protocol = "TCP"; Port = 8189 })
    }
    foreach ($rule in $rules) {
        Remove-NetFirewallRule -DisplayName $rule.Name -ErrorAction SilentlyContinue
        New-NetFirewallRule -DisplayName $rule.Name -Group "Zirp" -Direction Inbound -Action Allow -Protocol $rule.Protocol `
            -LocalPort $rule.Port -Profile Any -RemoteAddress LocalSubnet | Out-Null
    }
    if ($Portal) { Update-KioskTlsPort; Register-KioskNetworkRule } else { Remove-NetFirewallRule -DisplayName $KioskRule -ErrorAction SilentlyContinue }
}

# ------------------------------------------------------------------ payment kiosks on another network

$KioskNetworksFile = Join-Path $DataDir "install\kiosk-networks.json"
$KioskRule = "Zirp payment kiosks"

function ConvertTo-KioskNetwork([string]$Text) {
    <# "10.20.30.0/24", or one kiosk's address (then its /24), as a clean private network.
       Never the internet and never a huge range: whoever is let in reaches the sign-in page. #>
    $m = [regex]::Match($Text.Trim(), '^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?:/(\d{1,2}))?$')
    if (-not $m.Success) { throw "'$Text' is not a network. Write it like 10.20.30.0/24, or give one kiosk's address." }
    $bytes = @(1..4 | ForEach-Object { [int]$m.Groups[$_].Value })
    $bits = if ($m.Groups[5].Success) { [int]$m.Groups[5].Value } else { 24 }
    if (($bytes | Where-Object { $_ -gt 255 }) -or $bits -gt 32) { throw "'$Text' is not a network. Write it like 10.20.30.0/24." }
    if ($bits -lt 16) { throw "'$Text' is too large. Allow only the kiosks' own network, for example 10.20.30.0/24." }
    $private = $bytes[0] -eq 10 -or ($bytes[0] -eq 172 -and $bytes[1] -ge 16 -and $bytes[1] -le 31) -or ($bytes[0] -eq 192 -and $bytes[1] -eq 168)
    if (-not $private) { throw "'$Text' is not a private network. Kiosks must be on the site's own network, never on the internet." }
    $value = ([long]$bytes[0] -shl 24) + ([long]$bytes[1] -shl 16) + ([long]$bytes[2] -shl 8) + $bytes[3]
    $value = $value - ($value % ([long]1 -shl (32 - $bits)))
    return "{0}.{1}.{2}.{3}/{4}" -f (($value -shr 24) -band 255), (($value -shr 16) -band 255), (($value -shr 8) -band 255), ($value -band 255), $bits
}

function Get-KioskNetworks {
    $saved = @{ Networks = @(); TlsPort = 0 }
    if (Test-Path $KioskNetworksFile) {
        try {
            $json = Get-Content $KioskNetworksFile -Raw -Encoding UTF8 | ConvertFrom-Json
            # Checked again: only what this tool would accept gets a rule.
            $saved.Networks = @($json.networks | Where-Object { $_ } | ForEach-Object { ConvertTo-KioskNetwork $_ })
            $saved.TlsPort = [int]$json.tls_port
        } catch { Write-Warning "Ignoring $KioskNetworksFile`: $($_.Exception.Message)" }
    }
    return $saved
}

function Update-KioskTlsPort {
    <# The secure kiosk port as the settings have it. Asking also creates the site's kiosk certificate,
       before Protect-SiteSecrets closes its folder. A release without it (rollback) changes nothing. #>
    try {
        $answer = Invoke-ReleaseTool $Current @("kiosk-tls")
        if ($answer.Code -ne 0) { throw $answer.Output }
        $port = [int](($answer.Output -split "`r?`n" | Select-Object -Last 1) | ConvertFrom-Json).port
        $saved = Get-KioskNetworks
        Write-TextFile $KioskNetworksFile (@{ networks = @($saved.Networks); tls_port = $port } | ConvertTo-Json)
    } catch { $Warnings.Add("The secure kiosk port was not checked: $($_.Exception.Message)") }
}

function Register-KioskNetworkRule {
    <# One rule for kiosks. With the secure port on, only that port is opened: it serves nothing
       but kiosks. The plain port, with the staff screens behind it, stays closed to other networks. #>
    $saved = Get-KioskNetworks
    Remove-NetFirewallRule -DisplayName $KioskRule -ErrorAction SilentlyContinue
    $from = @($saved.Networks)
    if ($saved.TlsPort -gt 0) { $port = $saved.TlsPort; $from = @("LocalSubnet") + $from }
    else { $port = Get-ApiPort }     # the site's own network already has it ("Zirp Site API")
    if (-not $from.Count) { return }
    New-NetFirewallRule -DisplayName $KioskRule -Group "Zirp" -Direction Inbound -Action Allow -Protocol TCP `
        -LocalPort $port -Profile Any -RemoteAddress $from | Out-Null
    Write-Host "Windows Firewall: TCP $port open to payment kiosks on $($from -join ', ')."
}

function Invoke-KioskNetwork {
    $saved = Get-KioskNetworks
    $what = $Action.ToLowerInvariant()
    if ($what -in @("", "list")) {
        if (-not $saved.Networks.Count) { Write-Host "Kiosks may connect from this computer's own network only." }
        else { Write-Host "Kiosks may also connect from: $($saved.Networks -join ', ')" }
        return
    }
    if ($what -notin @("add", "remove", "apply")) { throw "kiosk-network list | add <network> | remove <network> | apply" }
    Assert-Admin
    $state = Get-State
    if (-not $state.Role -or (Get-RoleInfo $state.Role).Deployment -ne "SITE_SERVER") { throw "Run this on the Site Server: kiosks connect to it." }
    if ($what -ne "apply") {
        $wanted = ConvertTo-KioskNetwork $Network
        $saved.Networks = @($saved.Networks | Where-Object { $_ -ne $wanted })
        if ($what -eq "add") { $saved.Networks += $wanted }
    }
    if ($TlsPort -gt 65535) { throw "-TlsPort must be a port number, or 0." }
    if ($TlsPort -ge 0) { $saved.TlsPort = $TlsPort }
    Write-TextFile $KioskNetworksFile (@{ networks = @($saved.Networks); tls_port = $saved.TlsPort } | ConvertTo-Json)
    Register-KioskNetworkRule
    Add-History "kiosk-network" @{ action = $what; networks = ($saved.Networks -join " "); tls_port = $saved.TlsPort }
}

# ------------------------------------------------------------------ the site database that comes with Zirp

$PgStateFile = Join-Path $DataDir "install\postgres.json"

function Get-SitePostgres {
    # Zirp's own server when it set one up, else the newest PostgreSQL on this PC.
    if (Test-Path $PgStateFile) {
        try {
            $own = Get-Content $PgStateFile -Raw -Encoding UTF8 | ConvertFrom-Json
            $svc = Get-Service -Name ([string]$own.service) -ErrorAction SilentlyContinue
            if ($svc) { return $svc }
        } catch { Write-Warning "Ignoring unreadable $PgStateFile" }
    }
    return Get-Service "postgresql*" -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
}

function Get-BundledPostgres {
    # The newest complete copy the installer left (the .complete file is copied last).
    if (-not (Test-Path $PgRoot)) { return $null }
    return Get-ChildItem $PgRoot -Directory | Where-Object { Test-Path (Join-Path $_.FullName ".complete") } |
        Sort-Object { try { [version]$_.Name } catch { [version]"0.0" } } -Descending | Select-Object -First 1
}

function Invoke-PostgresBundle([string]$VersionDir, [string[]]$Arguments) {
    $py = Join-Path $VersionDir "python64\python.exe"
    $old = @{ SMARTPARK_HOME = $env:SMARTPARK_HOME; PYTHONPATH = $env:PYTHONPATH; Pref = $ErrorActionPreference }
    $env:SMARTPARK_HOME = $VersionDir; $env:PYTHONPATH = $VersionDir; $ErrorActionPreference = "Continue"
    Push-Location $VersionDir
    try { $out = & $py -m app.postgres_bundle @Arguments 2>&1; $code = $LASTEXITCODE }
    finally {
        Pop-Location
        $env:SMARTPARK_HOME = $old.SMARTPARK_HOME; $env:PYTHONPATH = $old.PYTHONPATH; $ErrorActionPreference = $old.Pref
    }
    return @{ Code = $code; Output = ($out | Out-String).Trim() }
}

function Install-BundledPostgres([string]$VersionDir, [string]$R, [switch]$Asked) {
    <# A new Site Server gets its own PostgreSQL without a question. A PC that
       already has a site database, or any other PostgreSQL, keeps what it has. #>
    if ((Get-RoleInfo $R).Deployment -ne "SITE_SERVER") { return }
    $bundle = Get-BundledPostgres
    if (-not $bundle) {
        if ($Asked) { throw "This installation has no PostgreSQL of its own. Run the Zirp installer again (Repair)." }
        return
    }
    if (-not (Test-Path $PgStateFile) -and -not $Asked) {
        if (Test-Path (Join-Path $DataDir "deployment.json")) { return }
        $other = Get-Service "postgresql*" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($other) { Write-Host "PostgreSQL is already on this PC ($($other.Name)); Zirp's own is not set up."; return }
    }
    Protect-SiteSecrets $R   # before the database password is written there
    $res = Invoke-PostgresBundle $VersionDir @("install", "--bin", (Join-Path $bundle.FullName "bin"))
    Write-Host $res.Output
    if ($res.Code -ne 0) {
        if ($Asked) { throw $res.Output }
        $Warnings.Add("The site database was not set up. $($res.Output)")
        return
    }
    Add-History "postgres-setup" @{ version = $bundle.Name }
    foreach ($dir in Get-ChildItem $PgRoot -Directory) {
        if ($dir.Name -ne $bundle.Name) { Remove-Item -LiteralPath $dir.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    }
}

function Remove-BundledPostgres {
    # The service only. The data folder stays, and the next installation uses it again.
    if (-not (Test-Path $PgStateFile) -or -not (Test-Path (Join-Path $Current "python64\python.exe"))) { return }
    $res = Invoke-PostgresBundle $Current @("remove")
    Write-Host $res.Output
    if ($res.Code -ne 0) { throw $res.Output }
}

function Install-RoleServices([string]$R, [bool]$HvxSvc) {
    $info = Get-RoleInfo $R
    foreach ($name in $AllServices) { Remove-ZirpService $name }
    Unregister-ScheduledTask -TaskName $HvxTask -Confirm:$false -ErrorAction SilentlyContinue
    if (-not $info.Services) {
        Write-Host "Role $R runs no background services on this PC."
        return
    }
    New-Item -ItemType Directory -Force -Path $ServiceLogDir | Out-Null
    & icacls.exe (Join-Path $DataDir "logs") /grant "*S-1-5-32-545:(OI)(CI)M" /T /C /Q | Out-Null
    $py64 = Join-Path $Current "python64\python.exe"
    # Roles with cameras run the Site Service and the Recognition Worker side
    # by side; the cache lets them count the same car. Not a dependency: if
    # it's stopped, Zirp falls back to memory.
    $withCache = $false
    if ($info.Cameras) { $withCache = [bool](Register-CacheService) }
    $nodeRole = "SERVER"   # the persisted deployment role decides; CLIENT here would disable local runtime
    $pyEnv = Get-PythonEnvironment $nodeRole $withCache
    $siteDepends = @()
    $pg = Get-SitePostgres
    if ($pg) { $siteDepends += $pg.Name; Write-Host "Site Service will start after $($pg.Name)." }
    Register-ZirpService -Name $SiteService -DisplayName "Zirp Site Service" -Exe $py64 -Arguments @("-m", "app.site_service") `
        -WorkDir $Current -DependsOn $siteDepends -Environment $pyEnv
    if ($info.Cameras) {
        $workerDepends = @($SiteService)
        if (Test-Path (Join-Path $Current "vendor\mediamtx\mediamtx.exe")) {
            Register-ZirpService -Name $MediaService -DisplayName "Zirp Media Service (MediaMTX)" -Exe $py64 `
                -Arguments @("-m", "app.media_service") -WorkDir $Current -DependsOn @($SiteService) -Environment $pyEnv
            $workerDepends = @($MediaService)
        }
        Register-ZirpService -Name $WorkerService -DisplayName "Zirp Recognition Worker" -Exe $py64 `
            -Arguments @("-m", "app.recognition_worker") -WorkDir $Current -DependsOn $workerDepends -Environment $pyEnv
        if (Test-Path (Join-Path $Current "python32\python.exe")) {
            if ($HvxSvc) {
                Register-ZirpService -Name $HvxService -DisplayName "Zirp Camera SDK Host (32-bit)" `
                    -Exe (Join-Path $Current "python32\python.exe") -Arguments @("hvx_host.py") `
                    -WorkDir (Join-Path $Current "tools\hvx_sdk_host") -Environment $pyEnv
            } else {
                Register-HvxLogonTask
                Write-Host "Camera SDK host runs at user sign-in (scheduled task '$HvxTask')."
            }
        }
    }
    $node = Join-Path $Current "vendor\node\node.exe"
    $server = Join-Path $Current "portal\server.js"
    if ($info.Deployment -eq "SITE_SERVER" -and (Test-Path $node) -and (Test-Path $server)) {
        Register-ZirpService -Name $PortalService -DisplayName "Zirp Portal (pay page + back office)" -Exe $node `
            -Arguments @("server.js") -WorkDir (Join-Path $Current "portal") -DependsOn @($SiteService) `
            -Environment (Get-PortalEnvironment (Get-ApiPort))
    }
    Register-FirewallRules $info.Cameras ($info.Deployment -eq "SITE_SERVER")
    if ($info.Deployment -eq "SITE_SERVER") { Register-BackupTask } else { Remove-BackupTask }
}

# ------------------------------------------------------------------ who the services run as

$TechnicianGroup = "Zirp technicians"

function Test-RestrictedServices {
    # "standard" (LocalSystem; every signed-in user may start and stop Zirp) unless
    # a person chose "zirpctl service-accounts restricted" on this computer.
    return ((Get-State).ServiceAccounts -eq "restricted")
}

function Get-ServiceSid([string]$Name) {
    # Windows derives a service's own SID from its name, so it is known before the service exists.
    $sha = [Security.Cryptography.SHA1]::Create()
    try { $hash = $sha.ComputeHash([Text.Encoding]::Unicode.GetBytes($Name.ToUpperInvariant())) } finally { $sha.Dispose() }
    return "S-1-5-80-" + ((0..4 | ForEach-Object { [BitConverter]::ToUInt32($hash, $_ * 4) }) -join "-")
}

function Get-TechnicianSid {
    $group = Get-LocalGroup -Name $TechnicianGroup -ErrorAction SilentlyContinue
    if ($group) { return $group.SID.Value }
    return ""
}

function Get-ServiceSddl([string]$Name, [bool]$Restricted, [string]$TechnicianSid = "") {
    $own = "(A;;CCLCSWRPWPDTLOCRRC;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)"
    if (-not $Restricted) {
        # Interactive users (the desktop's repair button) may query/start/stop.
        return "D:$own(A;;CCLCSWRPWPLOCRRC;;;IU)(A;;CCLCSWLOCRRC;;;SU)"
    }
    # Everybody signed in may look; technicians (and administrators) may start and stop.
    $dacl = "D:$own(A;;CCLCSWLOCRRC;;;IU)(A;;CCLCSWLOCRRC;;;SU)"
    if ($TechnicianSid) { $dacl += "(A;;CCLCSWRPWPLOCRRC;;;$TechnicianSid)" }
    # The Site Service's watchdog restarts a camera SDK host that stopped answering.
    if ($Name -eq $HvxService) { $dacl += "(A;;CCLCSWRPWPLOCRRC;;;$(Get-ServiceSid $SiteService))" }
    return $dacl
}

function Set-ServiceIdentity([string]$Name) {
    <# standard: LocalSystem, as always. restricted: the service's own virtual
       account (NT SERVICE\<name>), which has no password, cannot sign in and
       has no rights beyond a normal user and what Grant-ServiceFolders gives. #>
    $restricted = Test-RestrictedServices
    if ($restricted) {
        & sc.exe config $Name obj= "NT SERVICE\$Name" | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Windows did not accept the account NT SERVICE\$Name for the service (sc exit $LASTEXITCODE)." }
        & sc.exe sidtype $Name unrestricted | Out-Null
    }
    & sc.exe sdset $Name (Get-ServiceSddl $Name $restricted (Get-TechnicianSid)) | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not set who may start and stop $Name (sc exit $LASTEXITCODE)." }
}

function Get-ServiceFolders {
    <# What each service account needs besides reading the program files. Folders
       that take their permissions from SmartParkEdge follow its line. #>
    $secrets = Join-Path $DataDir "secrets"
    $logs = Join-Path $DataDir "logs"
    return @(
        @{ Path = $DataDir;                         Service = $SiteService;   Rights = "(OI)(CI)M" },
        @{ Path = $secrets;                         Service = $SiteService;   Rights = "(OI)(CI)M" },
        @{ Path = $ConfigDir;                       Service = $SiteService;   Rights = "(OI)(CI)M" },
        @{ Path = (Join-Path $DataDir "kiosk-tls"); Service = $SiteService;   Rights = "(OI)(CI)M" },
        @{ Path = $DailyBackupDir;                  Service = $SiteService;   Rights = "(OI)(CI)RX" },
        @{ Path = $DataDir;                         Service = $MediaService;  Rights = "(OI)(CI)M" },
        @{ Path = $secrets;                         Service = $MediaService;  Rights = "(OI)(CI)RX" },
        @{ Path = $ConfigDir;                       Service = $MediaService;  Rights = "(OI)(CI)RX" },
        @{ Path = $DataDir;                         Service = $WorkerService; Rights = "(OI)(CI)M" },
        @{ Path = $secrets;                         Service = $WorkerService; Rights = "(OI)(CI)RX" },
        @{ Path = $ConfigDir;                       Service = $WorkerService; Rights = "(OI)(CI)RX" },
        @{ Path = $logs;                            Service = $HvxService;    Rights = "(OI)(CI)M" },
        @{ Path = $logs;                            Service = $PortalService; Rights = "(OI)(CI)M" },
        @{ Path = $logs;                            Service = $CacheService;  Rights = "(OI)(CI)M" },
        @{ Path = (Join-Path $ConfigDir "redis.conf"); Service = $CacheService; Rights = "R" },
        @{ Path = (Join-Path $DataDir "bootstrap_password.txt");       Service = $SiteService; Rights = "M" },
        @{ Path = (Join-Path $DataDir "bootstrap_password.disclosed"); Service = $SiteService; Rights = "M" }
    )
}

function Grant-ServiceFolders {
    foreach ($entry in Get-ServiceFolders) {
        if (-not (Test-Path $entry.Path)) { continue }
        & icacls.exe $entry.Path /grant:r "*$(Get-ServiceSid $entry.Service):$($entry.Rights)" /Q | Out-Null
        if ($LASTEXITCODE -ne 0) { $Warnings.Add("Could not let $($entry.Service) use $($entry.Path) (icacls exit $LASTEXITCODE).") }
    }
}

function Revoke-ServiceFolders {
    foreach ($entry in Get-ServiceFolders) {
        if (Test-Path $entry.Path) { & icacls.exe $entry.Path /remove:g "*$(Get-ServiceSid $entry.Service)" /Q | Out-Null }
    }
}

function Test-ServicesRunning([int]$Seconds = 60) {
    # A service whose account lacks a right stops again at once and ends up Paused.
    $deadline = (Get-Date).AddSeconds($Seconds)
    do {
        $down = @($AllServices | Where-Object { $s = Get-ZirpServiceState $_; $s.Exists -and $s.State -ne "RUNNING" })
        if (-not $down.Count) { return "" }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    return ($down -join ", ")
}

function Switch-ServiceAccounts([string]$Mode, [string]$R, [bool]$Hvx) {
    Stop-ZirpServices -Hold
    if ($Mode -ne "restricted") { Revoke-ServiceFolders }
    Set-State @{ ServiceAccounts = $Mode }
    if ($Mode -eq "restricted" -and -not (Get-TechnicianSid)) {
        New-LocalGroup -Name $TechnicianGroup -Description "May start and stop the Zirp parking services." | Out-Null
    }
    Install-RoleServices $R $Hvx
    Protect-SiteSecrets $R
    if (-not (Test-Path (Join-Path $DataDir "deployment.json"))) { return "" }     # they start after the setup wizard
    Start-ZirpServices
    if (-not (Test-Health $R)) { return "The Site Service did not answer. $(Get-SiteServiceError)" }
    $down = Test-ServicesRunning
    if ($down) { return "Not running: $down (see $ServiceLogDir)." }
    return ""
}

function Invoke-ServiceAccounts {
    <# restricted: each service under its own account without administrator
       rights, and only administrators and "Zirp technicians" may start and
       stop them. standard: as installed. Goes back by itself when a service
       does not run under the new accounts. #>
    $mode = $Action.ToLowerInvariant()
    $now = if (Test-RestrictedServices) { "restricted" } else { "standard" }
    if ($mode -in @("", "status")) {
        Write-Host "Service accounts: $now"
        foreach ($s in Get-CimInstance Win32_Service | Where-Object { $_.Name -in $AllServices }) { Write-Host ("  {0,-28} {1}" -f $s.Name, $s.StartName) }
        return
    }
    if ($mode -notin @("restricted", "standard")) { throw "service-accounts status|restricted|standard" }
    Assert-Admin
    $state = Get-State
    $R = if ($state.Role) { $state.Role } else { "COMBINED" }
    if (-not (Get-RoleInfo $R).Services) { throw "This computer runs no Zirp services (role $R)." }
    $hvx = $state.HvxAsService -eq "1"
    Write-Host "Zirp stops for a moment and starts again..."
    $problem = try { Switch-ServiceAccounts $mode $R $hvx | Select-Object -Last 1 } catch { $_.Exception.Message }
    if ($problem) {
        Add-History "service-accounts-failed" @{ mode = $mode; error = $problem }
        if ($mode -eq $now) { throw $problem }
        Write-Warning "$problem Going back to $now."
        $again = try { Switch-ServiceAccounts $now $R $hvx | Select-Object -Last 1 } catch { $_.Exception.Message }
        throw "Service accounts are $now, as before: $problem$(if ($again) { " After going back: $again" })"
    }
    Add-History "service-accounts" @{ mode = $mode }
    Write-Host "Service accounts: $mode." -ForegroundColor Green
    if ($mode -eq "restricted") {
        Write-Host "Who may start and stop Zirp: administrators and members of '$TechnicianGroup'. To add someone:"
        Write-Host "  Add-LocalGroupMember -Group '$TechnicianGroup' -Member NAME     (they sign out and in again)"
        Write-Host "Now test on this computer: a car in and out, the barriers, photos, printing, live video and a backup copy."
        Write-Host "If something does not work: zirpctl service-accounts standard"
    }
}

function Invoke-LaneLoginTool([string]$Py, [string]$What) {
    $old = @{ SMARTPARK_HOME = $env:SMARTPARK_HOME; PYTHONPATH = $env:PYTHONPATH }
    $env:SMARTPARK_HOME = $Current; $env:PYTHONPATH = $Current
    $arguments = @("-m", "app.lane_login", $What)
    if ($Node) { $arguments += @("--node", $Node) }
    if ($User) { $arguments += @("--user", $User) }
    Push-Location $Current
    # Out-Host: what it prints is for the person, not part of this function's answer.
    try { & $Py @arguments | Out-Host; return $LASTEXITCODE }
    finally { Pop-Location; $env:SMARTPARK_HOME = $old.SMARTPARK_HOME; $env:PYTHONPATH = $old.PYTHONPATH }
}

function Invoke-LaneLogin {
    <# A database login of its own for a lane PC, instead of the site's.
       Site Server: list | add -Node NAME | remove -Node NAME.
       Lane PC: use -User LOGIN, then keep (forgets the site's password) or undo. #>
    Assert-Admin
    $what = $Action.ToLowerInvariant()
    if ($what -notin @("list", "add", "remove", "use", "undo", "keep")) { throw "lane-login list|add|remove (Site Server) or use|undo|keep (lane computer)" }
    $py = Join-Path $Current "python64\python.exe"
    if (-not (Test-Path $py)) { throw "No active Zirp version on this computer." }
    # A password is typed or shown: not into the zirpctl log.
    Stop-Transcript | Out-Null
    $code = Invoke-LaneLoginTool $py $what
    Protect-SiteSecrets
    if ($code -eq 0 -and $what -in @("use", "undo")) {
        $R = (Get-State).Role
        Stop-ZirpServices; Start-ZirpServices
        $bad = if (Test-Health $R) { Test-ServicesRunning } else { "the Site Service" }
        if ($what -eq "use" -and $bad) {
            Write-Warning "Not running with the new login: $bad. Going back to the site login."
            [void](Invoke-LaneLoginTool $py "undo")
            Stop-ZirpServices; Start-ZirpServices
            [void](Test-Health $R)
            $code = 1
        } elseif ($what -eq "use") {
            Write-Host "Take a car in and out of this lane now. If all is well: zirpctl lane-login keep. If not: zirpctl lane-login undo." -ForegroundColor Green
        }
    }
    Add-History "lane-login" @{ action = $what; exit = $code }
    exit $code
}

# ------------------------------------------------------------------ nightly backup and protected files

$BackupTask = "Zirp Nightly Backup"
$DailyBackupDir = Join-Path $DataDir "backups\daily"
$DailyBackupsKept = 7

function Register-BackupTask {
    <# A copy of the site database every night, kept for a week, so a damaged
       database or a mistaken delete costs at most one day. Runs as SYSTEM,
       also when nobody is signed in; a missed night runs at the next start. #>
    $script = Join-Path $Root "bin\zirpctl.ps1"
    $taskAction = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`" backup -Label nightly -Daily" `
        -WorkingDirectory (Join-Path $Root "bin")
    $trigger = New-ScheduledTaskTrigger -Daily -At "02:30"
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Hours 6) -MultipleInstances IgnoreNew
    $principal = New-ScheduledTaskPrincipal -UserId "S-1-5-18" -LogonType ServiceAccount -RunLevel Highest
    Register-ScheduledTask -TaskName $BackupTask -Action $taskAction -Trigger $trigger -Settings $settings `
        -Principal $principal -Force | Out-Null
    Write-Host "Nightly database backup at 02:30 to $DailyBackupDir (last $DailyBackupsKept kept)."
}

function Remove-BackupTask {
    Unregister-ScheduledTask -TaskName $BackupTask -Confirm:$false -ErrorAction SilentlyContinue
}

function Protect-SiteSecrets([string]$R = "") {
    <# Who may read the site's secrets on this PC.

       Site Server / Edge Node: secrets\ (database password, payment keys,
       camera passwords; DPAPI machine scope, so whoever can read a file can
       decrypt it) and config\ (zirp.env, portal.env) are for SYSTEM (the
       services) and Administrators only, owned by Administrators so no former
       owner can grant itself access again. Inherited from ProgramData they
       were readable by every Windows user, a cashier signed in included. The
       desktop does not need them; the setup wizard runs elevated.

       Operator Workstation / kiosk: no site secrets here, only the kiosk's own
       device credential, which the kiosk's standard account must read: the
       folders go back to the permissions inherited from SmartParkEdge.

       The first-run administrator password file is protected on every role. #>
    if (-not $R) { $R = (Get-State).Role }
    $lock = $R -and (Get-RoleInfo $R).Services
    $dirs = @((Join-Path $DataDir "secrets"), $ConfigDir)
    # The kiosk certificate's private key: whoever has it can pose as this Site Server to every kiosk.
    if ($lock -or (Test-Path (Join-Path $DataDir "kiosk-tls"))) { $dirs += Join-Path $DataDir "kiosk-tls" }
    foreach ($dir in $dirs) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        if ($lock) {
            & icacls.exe $dir /setowner "*S-1-5-32-544" /T /C /Q | Out-Null
            & icacls.exe $dir /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" /Q | Out-Null
            # Files inside drop their own entries and take only the folder's.
            if (Get-ChildItem $dir -Force -ErrorAction SilentlyContinue) {
                & icacls.exe (Join-Path $dir "*") /reset /T /C /Q | Out-Null
            }
            if ($LASTEXITCODE -ne 0) { $Warnings.Add("Could not fully protect $dir (icacls exit $LASTEXITCODE). Check its permissions.") }
        } else {
            & icacls.exe $dir /reset /T /C /Q | Out-Null
        }
    }
    if ($lock) { Write-Host "Site secrets and settings: SYSTEM and Administrators only." }
    foreach ($name in @("bootstrap_password.txt", "bootstrap_password.disclosed")) {
        $path = Join-Path $DataDir $name
        if (Test-Path $path) {
            & icacls.exe $path /inheritance:r /grant:r "*S-1-5-18:F" "*S-1-5-32-544:F" /Q | Out-Null
        }
    }
    if ($lock -and (Test-RestrictedServices)) { Grant-ServiceFolders }
}

function Start-ZirpServices {
    # Undo a held stop (installer cancelled, or "services stop -Hold").
    Enable-ZirpServices
    # sc.exe returns at once; Start-Service waited for every service in turn.
    foreach ($name in @($CacheService, $SiteService, $MediaService, $WorkerService, $HvxService, $PortalService)) {
        if (Get-Service -Name $name -ErrorAction SilentlyContinue) {
            & sc.exe start $name | Out-Null
            Write-Host "Starting $name"
        }
    }
    if (Get-ScheduledTask -TaskName $HvxTask -ErrorAction SilentlyContinue) {
        Start-ScheduledTask -TaskName $HvxTask -ErrorAction SilentlyContinue
    }
}

# Dependents first. The Site Service goes before the camera SDK host because
# its watchdog starts the SDK host again when it sees it stopped.
$StopOrder = @($PortalService, $WorkerService, $MediaService, $SiteService, $HvxService, $CacheService)

function Get-ZirpProcesses {
    # Not the site database ($PgRoot): it has its own service, is needed for the
    # backup taken while Zirp is stopped, and must never be killed.
    @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $p = [string]$_.ExecutablePath; $p -and ($p -like "$Root\*") -and ($p -notlike "$PgRoot\*")
    })
}

function Stop-ZirpServices([switch]$Hold) {
    # -Hold (used by the installer): nothing may start Zirp again until the
    # files are replaced. A reinstall of the same version failed with
    # "DeleteFile failed; code 5" on python32\libcrypto-3.dll because the
    # Site Service watchdog, or an open desktop, restarted the services while
    # the installer was copying. Start-ZirpServices / activate turn them back on.
    if ($Hold) {
        foreach ($name in $AllServices) {
            if (Get-Service -Name $name -ErrorAction SilentlyContinue) {
                & sc.exe config $name start= disabled 2>$null | Out-Null
            }
        }
        Disable-ScheduledTask -TaskName $HvxTask -ErrorAction SilentlyContinue | Out-Null
    }
    # One at a time, dependents first, each waited for (Stop-ZirpService).
    foreach ($name in $StopOrder) { Stop-ZirpService $name }
    Stop-ScheduledTask -TaskName $HvxTask -ErrorAction SilentlyContinue
    # Anything still running from this installation (desktop, the 32-bit SDK
    # host, stray workers), until nothing is left holding a file.
    for ($pass = 0; $pass -lt 10; $pass++) {
        $left = Get-ZirpProcesses
        if (-not $left.Count) { break }
        $left | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Milliseconds 500
    }
    $left = Get-ZirpProcesses
    if ($left.Count) {
        Write-Warning ("Still running from Zirp: " + (($left | ForEach-Object { "$($_.Name) ($($_.ProcessId))" }) -join ", "))
    }
    if ($script:ForcedStops.Count -and -not $Hold) {
        Write-Warning ("Stopped by force and held off: " + ($script:ForcedStops -join ", ") +
                       ". 'zirpctl services start' turns them back on.")
    }
}

function Enable-ZirpServices {
    foreach ($name in $AllServices) {
        if (Get-Service -Name $name -ErrorAction SilentlyContinue) {
            & sc.exe config $name start= auto 2>$null | Out-Null
        }
    }
    Enable-ScheduledTask -TaskName $HvxTask -ErrorAction SilentlyContinue | Out-Null
}

function Get-SiteServiceError {
    # Last lines of the Site Service's own log: the real reason it did not start.
    $log = Join-Path $ServiceLogDir "$SiteService.log"
    if (-not (Test-Path $log)) { return "" }
    $tail = @(Get-Content $log -Tail 200 -ErrorAction SilentlyContinue)
    # Errors only: the camera's "WARNING ... error=..." lines are not why it failed.
    $err = @($tail | Where-Object {
        $_ -match '( ERROR | CRITICAL |Traceback|Error:|Exception|Application startup failed)' -and
        $_ -notmatch '^\s+File ' -and $_ -notmatch ' (WARNING|INFO|DEBUG) '
    } | Select-Object -Last 4)
    return ($err -join " | ")
}

function Invoke-HealthProbe([string]$Url) {
    # The bundled Python (no proxies) decides health; PowerShell's
    # Invoke-WebRequest proved unable to reach a healthy API on site PCs.
    $py = Join-Path $Current "python64\python.exe"
    Push-Location $Current
    try { $out = & $py -m app.release_tool health --url $Url --timeout 4 2>&1; $code = $LASTEXITCODE } finally { Pop-Location }
    return @{ Ok = ($code -eq 0); Detail = ("$out" -replace '\s+', ' ').Trim() }
}

function Test-Health([string]$R) {
    $info = Get-RoleInfo $R
    if (-not $info.Services) { return $true }
    $url = "http://127.0.0.1:$(Get-ApiPort)/health/live"
    $deadline = (Get-Date).AddSeconds($HealthTimeoutSeconds)
    $log = Join-Path $ServiceLogDir "$SiteService.log"
    $since = Get-Date
    $notRunningSince = $null
    $lastNote = Get-Date
    Write-Host "Waiting for the Site Service to answer at $url (first start runs database upgrades)..."
    while ((Get-Date) -lt $deadline) {
        $probe = Invoke-HealthProbe $url
        if ($probe.Ok) { Write-Host ("Health check passed after {0} s: {1}" -f [int]((Get-Date) - $since).TotalSeconds, $url); return $true }
        if (((Get-Date) - $lastNote).TotalSeconds -ge 30) {
            Write-Host ("  still waiting ({0} s): {1}" -f [int]((Get-Date) - $since).TotalSeconds, $probe.Detail)
            $lastNote = Get-Date
        }
        $svc = Get-Service $SiteService -ErrorAction SilentlyContinue
        if (-not $svc) { return $false }
        # Fail fast when the Site Service reports that it cannot start, or NSSM
        # stopped restarting it (Paused/Stopped) for more than 20 s.
        if ((Test-Path $log) -and (Get-Item $log).LastWriteTime -gt $since) {
            $tail = (Get-Content $log -Tail 5 -ErrorAction SilentlyContinue) -join "`n"
            if ($tail -match 'Application startup failed') {
                Write-Warning "The Site Service failed to start: $(Get-SiteServiceError)"
                return $false
            }
        }
        if ($svc.Status -in @("Paused", "Stopped")) {
            if (-not $notRunningSince) { $notRunningSince = Get-Date }
            elseif (((Get-Date) - $notRunningSince).TotalSeconds -gt 20) {
                Write-Warning "The Site Service is $($svc.Status). $(Get-SiteServiceError)"
                return $false
            }
        } else { $notRunningSince = $null }
        Start-Sleep -Seconds 2
    }
    Write-Warning "No healthy answer from $url within $HealthTimeoutSeconds s ($($probe.Detail)). $(Get-SiteServiceError)"
    return $false
}

function Get-PortalProblem([string]$R, [int]$Seconds = 0) {
    <# "" when the portal of the active version answers for its port. An older portal that somebody
       started by hand keeps the port, and drivers go on seeing the old pages after an upgrade. #>
    if ((Get-RoleInfo $R).Deployment -ne "SITE_SERVER") { return "" }
    if (-not (Get-Service $PortalService -ErrorAction SilentlyContinue)) { return "The portal is not installed on this Site Server. Run the installer again." }
    $port = 3000
    foreach ($entry in (Get-PortalEnvironment (Get-ApiPort))) { if ($entry -match '^PORT=(\d+)$') { $port = [int]$Matches[1] } }
    $deadline = (Get-Date).AddSeconds($Seconds)
    do {
        $problem = "The portal does not answer on port $port. See $(Join-Path $ServiceLogDir "$PortalService.log")."
        $line = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($line) {
            $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$($line.OwningProcess)" -ErrorAction SilentlyContinue
            if ($owner -and ([string]$owner.ExecutablePath) -like "$Root\*") { return "" }
            $problem = "Another program has the portal's port ${port}: $($owner.Name) (process $($line.OwningProcess)). Visitors see that program, not this version's portal. " +
                "It is often an older portal started with start-portal.bat. Close it, stop it from starting with Windows, then run: Restart-Service $PortalService"
        }
        if ((Get-Date) -lt $deadline) { Start-Sleep -Seconds 2 }
    } while ((Get-Date) -lt $deadline)
    return $problem
}

# ------------------------------------------------------------------ database backup

function Invoke-ReleaseTool([string]$VersionDir, [string[]]$Arguments) {
    $py = Join-Path $VersionDir "python64\python.exe"
    $old = @{ SMARTPARK_HOME = $env:SMARTPARK_HOME; PYTHONPATH = $env:PYTHONPATH }
    $env:SMARTPARK_HOME = $VersionDir; $env:PYTHONPATH = $VersionDir
    Push-Location $VersionDir
    try {
        $out = & $py -m app.release_tool @Arguments 2>&1
        $code = $LASTEXITCODE
    } finally {
        Pop-Location
        $env:SMARTPARK_HOME = $old.SMARTPARK_HOME; $env:PYTHONPATH = $old.PYTHONPATH
    }
    return @{ Code = $code; Output = ($out | Out-String).Trim() }
}

function Get-ToolAnswer([string]$Output, [string]$Field) {
    # The release tool answers with one line of JSON; warnings may stand around it.
    foreach ($line in ($Output -split "`r?`n")) {
        if (-not $line.StartsWith("{")) { continue }
        try { $answer = $line | ConvertFrom-Json } catch { continue }
        if ($answer.PSObject.Properties[$Field]) { return [string]$answer.$Field }
    }
    return ""
}

function Get-BackupFiles([string]$Dir, [string]$Name = "*") {
    # Newest first. .dump: PostgreSQL; .sql: SQLite, and every backup of an earlier version.
    Get-ChildItem -LiteralPath $Dir -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Extension -in @(".dump", ".sql") -and $_.BaseName -like $Name } |
        Sort-Object LastWriteTime -Descending
}

function Remove-OldBackups([string]$Dir, [int]$Keep) {
    Get-BackupFiles $Dir | Select-Object -Skip $Keep |
        ForEach-Object { Remove-Item -LiteralPath $_.FullName, "$($_.FullName).json" -Force -ErrorAction SilentlyContinue }
    # What a backup that was cut off (power, a full disk) left behind.
    Get-ChildItem -LiteralPath $Dir -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Extension -in @(".partial", ".copy", ".restoring") -and $_.LastWriteTime -lt (Get-Date).AddDays(-1) } |
        ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue }
}

function Backup-Database([string]$VersionDir, [string]$Name, [string]$Dir = $BackupDir) {
    New-Item -ItemType Directory -Force -Path $Dir | Out-Null
    & icacls.exe $Dir /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" /Q | Out-Null
    # The Site Service copies the nightly ones to another place.
    if ($Dir -eq $DailyBackupDir -and (Test-RestrictedServices)) { Grant-ServiceFolders }
    $file = Join-Path $Dir "$Name.sql"
    $res = Invoke-ReleaseTool $VersionDir @("backup", "--out", $file)
    if ($res.Code -ne 0) { throw "Database backup failed; nothing was changed.`n$($res.Output)" }
    # A version from before the streamed backups writes the .sql file as asked;
    # later ones give a PostgreSQL backup its own extension and say which.
    $wrote = Get-ToolAnswer $res.Output "path"
    if ($wrote) { $file = $wrote }
    if (-not (Test-Path -LiteralPath $file)) { throw "Database backup failed: $file was not written." }
    Write-Host "Database backup: $file"
    return $file
}

function Invoke-Preflight([string]$VersionDir, [string]$R) {
    <# Checks before anything is stopped or changed. A problem stops setup with
       a plain explanation; the running version stays as it is. #>
    $problems = New-Object System.Collections.Generic.List[string]
    $info = Get-RoleInfo $R
    $drive = Get-PSDrive -Name ($DataDir.Substring(0, 1)) -ErrorAction SilentlyContinue
    if ($drive -and $drive.Free -lt 2GB) {
        $problems.Add(("Only {0:N1} GB is free on drive {1}: (photos, database backups). Free at least 2 GB and run setup again." -f ($drive.Free / 1GB), $drive.Name))
    }
    $report = $null
    if ($info.Services) {
        $res = Invoke-ReleaseTool $VersionDir @("check")
        $json = ($res.Output -split "`r?`n" | Where-Object { $_.Trim().StartsWith("{") } | Select-Object -Last 1)
        if ($json) { try { $report = $json | ConvertFrom-Json } catch {} }
        if ($report) {
            foreach ($p in @($report.problems)) { if ($p) { $problems.Add([string]$p) } }
            foreach ($w in @($report.warnings)) { if ($w) { $Warnings.Add([string]$w) } }
        } elseif ($res.Code -ne 0) {
            $problems.Add("The new version could not check this PC's setup: $($res.Output)")
        }
        foreach ($port in @((Get-ApiPort), 3000)) {
            foreach ($l in @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)) {
                $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($l.OwningProcess)" -ErrorAction SilentlyContinue
                $path = [string]$proc.ExecutablePath
                $ours = (-not $path) -or ($path -like "$Root\*") -or ($proc.Name -in @("python.exe", "node.exe", "nssm.exe"))
                if (-not $ours) { $problems.Add("Port $port is already used by $($proc.Name) (process $($l.OwningProcess), $path). Zirp needs it: stop or reconfigure that program and run setup again.") }
            }
        }
    }
    if ($problems.Count) {
        throw ("Setup stopped before changing anything:`n - " + ($problems -join "`n - "))
    }
    Write-Host "Pre-checks passed."
    return $report
}

function Clear-OldVersions([string]$Keep1, [string]$Keep2) {
    foreach ($v in Get-InstalledVersions) {
        if ($v -eq $Keep1 -or $v -eq $Keep2) { continue }
        Write-Host "Removing old version $v"
        Remove-Item -LiteralPath (Join-Path $Versions $v) -Recurse -Force -ErrorAction SilentlyContinue
    }
    Remove-OldBackups $BackupDir 5
}

function Write-LauncherConfig([string]$R) {
    # Read by app/desktop/launch.py at start-up (shortcuts run pythonw directly).
    $info = Get-RoleInfo $R
    $dir = Join-Path $DataDir "install"
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $body = [ordered]@{ installer_role = $R; deployment_role = $info.Deployment; station = $info.Station
                        deployment_profile = "PRODUCTION" }
    # No byte-order mark: Set-Content -Encoding UTF8 adds one in Windows PowerShell 5.1.
    Write-TextFile (Join-Path $dir "role.json") ($body | ConvertTo-Json)
}

function Register-KioskTask([string]$User) {
    if (-not $User) { throw "A kiosk needs the Windows account that runs it (-KioskUser)." }
    $script = Join-Path $Root "bin\Zirp-Kiosk.ps1"
    $taskAction = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`"" -WorkingDirectory (Join-Path $Root "bin")
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    $principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $KioskTask -Action $taskAction -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
    Write-Host "Kiosk starts full screen when '$User' signs in. Set that account to sign in automatically (see the kiosk guide)."
}

# ------------------------------------------------------------------ commands

function Get-InterruptedActivation {
    if (-not (Test-Path $ActivationMarker)) { return $null }
    try { return (Get-Content $ActivationMarker -Raw -Encoding UTF8 | ConvertFrom-Json) }
    catch { return [pscustomobject]@{ version = "?"; started = "?" } }
}

function Invoke-DeploymentReport {
    # Never fatal: the report describes the installation, it does not gate it.
    $py = Join-Path $Current "python64\python.exe"
    if (-not (Test-Path $py)) { Write-Warning "No active Zirp version: the deployment report was not written."; return }
    $old = @{ SMARTPARK_HOME = $env:SMARTPARK_HOME; PYTHONPATH = $env:PYTHONPATH }
    $env:SMARTPARK_HOME = $Current; $env:PYTHONPATH = $Current
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    Push-Location $Current
    try {
        $out = & $py -m app.deployment_report 2>&1
        Write-Host (($out | ForEach-Object { "$_" }) -join "`r`n")
    } catch {
        Write-Warning "The deployment report could not be written: $($_.Exception.Message)"
    } finally {
        Pop-Location
        $ErrorActionPreference = $previousPreference
        $env:SMARTPARK_HOME = $old.SMARTPARK_HOME; $env:PYTHONPATH = $old.PYTHONPATH
    }
}

function Invoke-Activate {
    Assert-Admin
    if (-not $Version) { throw "activate needs -Version." }
    $state = Get-State
    $R = if ($Role) { $Role } elseif ($state.Role) { $state.Role } else { "COMBINED" }
    $hvx = if ($HvxHost) { $HvxHost -eq "service" } else { $state.HvxAsService -eq "1" -or [bool](Get-Service $HvxService -ErrorAction SilentlyContinue) }
    $kioskAccount = if ($KioskUser) { $KioskUser } else { $state.KioskUser }
    $info = Get-RoleInfo $R
    $newDir = Join-Path $Versions $Version
    if (-not (Test-Path (Join-Path $newDir "VERSION"))) { throw "Version $Version is not installed in $Versions." }
    $previous = Get-ActiveVersion
    Write-Host "Activating Zirp $Version (role $R; previous: $(if ($previous) { $previous } else { 'none' }))"
    $interrupted = Get-InterruptedActivation
    if ($interrupted) {
        Write-Warning "An earlier activation of $($interrupted.version) (started $($interrupted.started)) did not finish. This run repairs it."
        Add-History "interrupted-activation-detected" @{ version = [string]$interrupted.version; started = [string]$interrupted.started }
    }
    Write-TextFile $ActivationMarker ([ordered]@{ version = $Version; previous = $previous; role = $R
                                                  started = (Get-Date).ToUniversalTime().ToString("o") } | ConvertTo-Json)

    New-Item -ItemType Directory -Force -Path $ConfigDir | Out-Null
    try {
        Move-LegacyRegistrations
        $pre = Invoke-Preflight $newDir $R
        $revisionBefore = if ($pre) { [string]$pre.schema_revision } else { "" }
        Install-Prerequisites $newDir $R
    } catch {
        # Stopped on purpose before the switch: recorded, not "interrupted".
        Add-History "activate-stopped" @{ version = $Version; error = $_.Exception.Message }
        Remove-Item $ActivationMarker -Force -ErrorAction SilentlyContinue
        throw
    }

    $backup = ""
    if ($info.Services -and (Test-Path (Join-Path $DataDir "deployment.json"))) {
        $from = if ($previous -and $previous -ne $Version) { Join-Path $Versions $previous } else { $newDir }
        # Held: neither Windows' restart-after-crash nor the Site Service's
        # watchdog may start a service while 'current' switches versions.
        Stop-ZirpServices -Hold
        $backup = Backup-Database $from ("{0}-before-{1}" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $Version)
    } else {
        Stop-ZirpServices -Hold
    }

    Set-ActiveVersion $Version
    Write-LauncherConfig $R
    try {
        Install-BundledPostgres $newDir $R
        Install-RoleServices $R $hvx
        Protect-SiteSecrets $R
        if ($info.Services -and (Test-Path (Join-Path $DataDir "deployment.json"))) {
            Start-ZirpServices
            if (-not (Test-Health $R)) { throw "Zirp $Version did not become healthy." }
            # Parking runs without it, so this is a warning and no reason to go back.
            $portalProblem = Get-PortalProblem $R 40
            if ($portalProblem) { $Warnings.Add($portalProblem) }
        } elseif ($info.Services) {
            Write-Host "First installation: services are registered and start after the setup wizard (open Zirp)."
        }
    } catch {
        $err = $_.Exception.Message
        Add-History "activate-failed" @{ version = $Version; previous = $previous; error = $err; backup = $backup }
        if ($previous -and $previous -ne $Version) {
            Write-Warning "Activation failed: $err"
            Stop-ZirpServices -Hold
            # The previous version cannot run on a database the new one already
            # upgraded: put back the dump taken moments before the switch.
            $revisionNow = ""
            $rv = Invoke-ReleaseTool $newDir @("revision")
            if ($rv.Code -eq 0) { $revisionNow = ($rv.Output -split "`r?`n" | Select-Object -Last 1).Trim() }
            if ($backup -and $revisionBefore -and $revisionNow -and $revisionNow -ne $revisionBefore) {
                Write-Warning "The database was upgraded ($revisionBefore -> $revisionNow); restoring $backup for $previous."
                $rs = Invoke-ReleaseTool $newDir @("restore", "--in", $backup, "--yes")
                if ($rs.Code -ne 0) { Write-Warning "Database restore failed: $($rs.Output)" }
                else { $err = "$err (the database was restored to its state before the upgrade)" }
            }
            Write-Warning "Switching back to $previous."
            Set-ActiveVersion $previous
            Install-RoleServices $R $hvx
            Start-ZirpServices
            [void](Test-Health $R)
        } else {
            # Nothing to go back to: do not leave services restarting in a loop.
            Stop-ZirpServices
        }
        if ($err -like "*did not become healthy*") {
            $why = Get-SiteServiceError
            if ($why) { $err = "$err Site Service: $why" }
        }
        # The failure and what was done about it are recorded: not "in progress".
        Remove-Item $ActivationMarker -Force -ErrorAction SilentlyContinue
        throw "Activation of $Version failed: $err. Log: $RunLog"
    }

    if ($R -eq "KIOSK") { Register-KioskTask $kioskAccount } else { Unregister-ScheduledTask -TaskName $KioskTask -Confirm:$false -ErrorAction SilentlyContinue }
    $keepPrevious = if ($previous -and $previous -ne $Version) { $previous } else { $state.PreviousVersion }
    Set-State @{ CurrentVersion = $Version; PreviousVersion = $keepPrevious; Role = $R; KioskUser = $kioskAccount
                 HvxAsService = $(if ($hvx) { "1" } else { "0" }); LastBackup = $backup }
    Add-History "activated" @{ version = $Version; previous = $previous; role = $R; backup = $backup }
    if ($Warnings.Count) {
        Write-TextFile (Join-Path $InstallLogDir "last-warnings.txt") ($Warnings -join "`r`n")
        foreach ($w in $Warnings) { Write-Warning $w }
    }
    Clear-OldVersions $Version $keepPrevious
    Remove-Item $ActivationMarker -Force -ErrorAction SilentlyContinue
    Write-Host "Zirp $Version is active."
    Invoke-DeploymentReport
}

function Invoke-Rollback {
    Assert-Admin
    $state = Get-State
    $active = Get-ActiveVersion
    $target = if ($To) { $To } else { $state.PreviousVersion }
    if (-not $target) { throw "No previous version is recorded. Use -To <version> (installed: $((Get-InstalledVersions) -join ', '))." }
    if ($target -eq $active) { throw "$target is already active." }
    $R = if ($state.Role) { $state.Role } else { "COMBINED" }
    $restoreFile = ""
    if ($RestoreDatabase) {
        $candidates = @(Get-BackupFiles $BackupDir "*-before-$active")
        if (-not $candidates) { throw "No pre-upgrade backup for $active was found in $BackupDir." }
        $restoreFile = $candidates[0].FullName
        if (-not $Force) {
            Write-Host "This replaces the current database with $restoreFile."
            Write-Host "Visits and payments recorded since that upgrade will be removed (the current database is kept as another backup)."
            if ((Read-Host "Type RESTORE to continue") -ne "RESTORE") { throw "Rollback cancelled." }
        }
    }
    Write-Host "Rolling back $active -> $target"
    Stop-ZirpServices -Hold
    Set-ActiveVersion $target
    if ($restoreFile) {
        # The newer version's tool: an older one may not know this kind of backup.
        $res = Invoke-ReleaseTool (Join-Path $Versions $active) @("restore", "--in", $restoreFile, "--yes")
        if ($res.Code -ne 0) { throw "Database restore failed: $($res.Output)" }
        Write-Host $res.Output
    }
    Install-RoleServices $R ($state.HvxAsService -eq "1")
    Protect-SiteSecrets $R
    Start-ZirpServices
    $healthy = Test-Health $R
    Set-State @{ CurrentVersion = $target; PreviousVersion = $active }
    Add-History "rolled-back" @{ from = $active; to = $target; database_restored = [bool]$restoreFile; healthy = $healthy }
    if ($healthy) { Remove-Item $ActivationMarker -Force -ErrorAction SilentlyContinue }
    if (-not $healthy) { throw "Rolled back to $target but it is not healthy. Log: $RunLog" }
    Write-Host "Zirp $target is active again. $active is still installed; 'zirpctl rollback -To $active' returns to it."
}

function Show-Status {
    $state = Get-State
    Write-Host "Install root : $Root"
    Write-Host "Active       : $(Get-ActiveVersion)"
    Write-Host "Previous     : $($state.PreviousVersion)"
    Write-Host "Role         : $($state.Role)"
    Write-Host "Installed    : $((Get-InstalledVersions) -join ', ')"
    $interrupted = Get-InterruptedActivation
    if ($interrupted) {
        Write-Warning "Activation of $($interrupted.version) started $($interrupted.started) did not finish. Run the installer again or 'zirpctl rollback'."
    }
    foreach ($name in $AllServices) {
        $s = Get-Service $name -ErrorAction SilentlyContinue
        if ($s) { Write-Host ("  {0,-28} {1}" -f $name, $s.Status) }
    }
    foreach ($task in @($HvxTask, $KioskTask)) {
        $t = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
        if ($t) { Write-Host ("  {0,-28} task ({1})" -f $task, $t.State) }
    }
    if ((Get-State).Role -and (Get-RoleInfo (Get-State).Role).Services) {
        try { $h = Invoke-WebRequest "http://127.0.0.1:$(Get-ApiPort)/health/live" -UseBasicParsing -TimeoutSec 5; Write-Host "Health       : $($h.StatusCode)" }
        catch { Write-Host "Health       : not answering" }
        if ((Get-RoleInfo (Get-State).Role).Deployment -eq "SITE_SERVER") {
            $portalProblem = Get-PortalProblem (Get-State).Role
            Write-Host "Portal       : $(if ($portalProblem) { $portalProblem } else { 'this version' })"
        }
    }
}

function Invoke-ResetAdmin {
    <# A locked-out administrator: reset the "admin" account of this Site
       Server's database and show its new password on screen only. #>
    Assert-Admin
    $state = Get-State
    if ($state.Role -and -not (Get-RoleInfo $state.Role).Services) {
        throw "Administrator accounts live on the Site Server. Run this there."
    }
    $py = Join-Path $Current "python64\python.exe"
    if (-not (Test-Path $py)) { throw "No active Zirp version on this computer." }
    # The new password must not end up in the zirpctl log: stop recording first.
    Stop-Transcript | Out-Null
    $old = @{ SMARTPARK_HOME = $env:SMARTPARK_HOME; PYTHONPATH = $env:PYTHONPATH }
    $env:SMARTPARK_HOME = $Current; $env:PYTHONPATH = $Current
    Push-Location $Current
    try { & $py -m app.cli reset-admin; $code = $LASTEXITCODE }
    finally { Pop-Location; $env:SMARTPARK_HOME = $old.SMARTPARK_HOME; $env:PYTHONPATH = $old.PYTHONPATH }
    Protect-SiteSecrets
    Add-History "admin-reset" @{ exit = $code }
    if ($code -eq 0) { Write-Host "Sign in with this password; Zirp then asks for a new one." -ForegroundColor Green }
    exit $code
}

function Invoke-ResetSecondFactor {
    <# Someone lost the phone and the recovery codes: turn two-step sign-in
       off for that account. The password stays as it is. #>
    Assert-Admin
    if (-not $User) { throw "Give the user name: zirpctl reset-second-factor -User NAME" }
    $state = Get-State
    if ($state.Role -and -not (Get-RoleInfo $state.Role).Services) {
        throw "User accounts live on the Site Server. Run this there."
    }
    $py = Join-Path $Current "python64\python.exe"
    if (-not (Test-Path $py)) { throw "No active Zirp version on this computer." }
    $old = @{ SMARTPARK_HOME = $env:SMARTPARK_HOME; PYTHONPATH = $env:PYTHONPATH }
    $env:SMARTPARK_HOME = $Current; $env:PYTHONPATH = $Current
    Push-Location $Current
    try { & $py -m app.cli reset-second-factor $User; $code = $LASTEXITCODE }
    finally { Pop-Location; $env:SMARTPARK_HOME = $old.SMARTPARK_HOME; $env:PYTHONPATH = $old.PYTHONPATH }
    Add-History "second-factor-reset" @{ user = $User; exit = $code }
    exit $code
}

function Invoke-PostgresLan {
    <# Let Edge Nodes reach this Site Server's PostgreSQL: listen on every
       interface, accept the Zirp login from the site's own subnets only
       ("samenet", scram-sha-256), open the port in Windows Firewall for the
       local subnet, restart PostgreSQL and Zirp. Each file is backed up first. #>
    Assert-Admin
    $state = Get-State
    if ($state.Role -and (Get-RoleInfo $state.Role).Deployment -ne "SITE_SERVER") {
        throw "Run this on the Site Server: it opens the site database to the Edge Nodes."
    }
    $deployment = Join-Path $DataDir "deployment.json"
    if (-not (Test-Path $deployment)) { throw "Finish the setup wizard first (no deployment.json yet)." }
    $db = (Get-Content $deployment -Raw -Encoding UTF8 | ConvertFrom-Json).database
    if (-not $db -or "$($db.engine)".ToUpperInvariant() -ne "POSTGRESQL") { throw "This Site Server does not use PostgreSQL." }
    $dbName = [string]$db.postgres_database; $dbUser = [string]$db.postgres_username
    if ($dbName -notmatch '^[A-Za-z0-9_]+$' -or $dbUser -notmatch '^[A-Za-z0-9_]+$') {
        throw "Unexpected database or login name in deployment.json ('$dbName', '$dbUser'); edit pg_hba.conf by hand."
    }
    $svc = Get-SitePostgres
    if (-not $svc) { throw "No PostgreSQL Windows service on this computer." }
    $path = (Get-CimInstance Win32_Service -Filter "Name='$($svc.Name)'").PathName
    if ($path -notmatch '-D\s+"([^"]+)"') { throw "Could not read the PostgreSQL data folder from service $($svc.Name)." }
    $pgData = $Matches[1]
    $conf = Join-Path $pgData "postgresql.conf"; $hba = Join-Path $pgData "pg_hba.conf"
    foreach ($f in @($conf, $hba)) { if (-not (Test-Path $f)) { throw "$f not found." } }
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $utf8 = New-Object Text.UTF8Encoding $false

    $text = [IO.File]::ReadAllText($conf)
    $listen = [regex]::Match($text, "(?m)^\s*listen_addresses\s*=\s*'([^']*)'").Groups[1].Value
    if ($listen -ne "*") {
        Copy-Item $conf "$conf.bak-$stamp"
        if ($text -match "(?m)^\s*listen_addresses\s*=") {
            $text = [regex]::Replace($text, "(?m)^\s*listen_addresses\s*=[^\r\n]*", "listen_addresses = '*'`t`t# set by zirpctl postgres-lan (was '$listen')")
        } else { $text = $text.TrimEnd() + "`r`nlisten_addresses = '*'`t`t# set by zirpctl postgres-lan`r`n" }
        [IO.File]::WriteAllText($conf, $text, $utf8)
        Write-Host "postgresql.conf: listen_addresses = '*' (was '$listen'; backup $conf.bak-$stamp)"
    } else { Write-Host "postgresql.conf: already listens on every interface." }
    $portMatch = [regex]::Match($text, "(?m)^\s*port\s*=\s*(\d+)")
    $pgPort = if ($portMatch.Success) { [int]$portMatch.Groups[1].Value } else { 5432 }

    $hbaText = [IO.File]::ReadAllText($hba)
    $rule = "host    $dbName    $dbUser    samenet    scram-sha-256"
    if ($hbaText -notmatch ("(?m)^\s*host\s+{0}\s+{1}\s+samenet\s" -f [regex]::Escape($dbName), [regex]::Escape($dbUser))) {
        Copy-Item $hba "$hba.bak-$stamp"
        $hbaText = $hbaText.TrimEnd() + "`r`n# Zirp Edge Nodes on the site LAN (zirpctl postgres-lan, $stamp)`r`n$rule`r`n"
        [IO.File]::WriteAllText($hba, $hbaText, $utf8)
        Write-Host "pg_hba.conf: added '$rule' (backup $hba.bak-$stamp)"
    } else { Write-Host "pg_hba.conf: the Zirp login is already allowed from the site LAN." }

    Remove-NetFirewallRule -DisplayName "Zirp PostgreSQL" -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName "Zirp PostgreSQL" -Group "Zirp" -Direction Inbound -Action Allow -Protocol TCP `
        -LocalPort $pgPort -Profile Any -RemoteAddress LocalSubnet | Out-Null
    Write-Host "Windows Firewall: TCP $pgPort open to the local subnet."

    Write-Host "Restarting $($svc.Name) (parking pauses for a few seconds)..."
    Stop-ZirpServices
    Restart-Service $svc.Name -Force
    Start-ZirpServices
    $ok = Test-Health $(if ($state.Role) { $state.Role } else { "COMBINED" })
    $listening = @(Get-NetTCPConnection -State Listen -LocalPort $pgPort -ErrorAction SilentlyContinue | ForEach-Object { $_.LocalAddress } | Sort-Object -Unique)
    Write-Host ("PostgreSQL listens on: " + ($listening -join ", "))
    Add-History "postgres-lan" @{ service = $svc.Name; port = $pgPort; healthy = $ok }
    if (-not $ok) { throw "PostgreSQL was opened to the LAN, but Zirp did not answer its health check. Log: $RunLog" }
    Write-Host "Edge Nodes can now join this database at this computer's LAN address, port $pgPort." -ForegroundColor Green
}

function Invoke-Uninstall {
    Assert-Admin
    Stop-ZirpServices
    foreach ($name in $AllServices) { Remove-ZirpService $name }
    try { Remove-BundledPostgres } catch { Write-Warning "The database service is still there: $($_.Exception.Message)" }
    foreach ($task in @($HvxTask, $KioskTask, $BackupTask)) { Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue }
    Get-NetFirewallRule -Group "Zirp" -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
    if ((Test-Path $Current) -and (Get-Item $Current -Force).LinkType -eq "Junction") { & cmd.exe /c rmdir "`"$Current`"" | Out-Null }
    Remove-Item $RegKey -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item $StateFile -Force -ErrorAction SilentlyContinue
    Add-History "uninstalled" @{}
    Write-Host "Zirp services removed. Site data is kept in $DataDir."
}

try {
    switch ($Command.ToLowerInvariant()) {
        "status" { Show-Status }
        "activate" { Invoke-Activate }
        "rollback" { Invoke-Rollback }
        "report" { Invoke-DeploymentReport }
        "backup" {
            Assert-Admin
            if (-not (Test-Path (Join-Path $DataDir "deployment.json"))) {
                Write-Host "This computer is not set up yet (no deployment.json): nothing to back up."
            } elseif ($Daily) {
                $made = Backup-Database $Current ("{0}-{1}" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $Label) $DailyBackupDir
                Remove-OldBackups $DailyBackupDir $DailyBackupsKept
                Add-History "backup-daily" @{ label = $Label }
                # Once a month: does it restore? Into a scratch database of its own, never the site's.
                $test = Invoke-ReleaseTool $Current @("restore-test", "--in", $made, "--if-due")
                $said = Get-ToolAnswer $test.Output "message"
                if ($test.Code -ne 0) {
                    Add-History "backup-test-failed" @{ file = $made; error = $said }
                    Write-Warning "The backup $made did not pass its restore test. $said"
                } elseif ($said -and $said -ne "not due") {
                    Add-History "backup-test" @{ file = $made; result = $said }
                    Write-Host $said
                }
            } else {
                Backup-Database $Current ("{0}-{1}" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $Label) | Out-Null
            }
        }
        "reset-admin" { Invoke-ResetAdmin }
        "reset-second-factor" { Invoke-ResetSecondFactor }
        "postgres-lan" { Invoke-PostgresLan }
        "kiosk-network" { Invoke-KioskNetwork }
        "service-accounts" { Invoke-ServiceAccounts }
        "lane-login" { Invoke-LaneLogin }
        "postgres-setup" {
            Assert-Admin
            $state = Get-State
            $R = if ($state.Role) { $state.Role } else { "COMBINED" }
            if ((Get-RoleInfo $R).Deployment -ne "SITE_SERVER") { throw "Run this on the Site Server: the site database lives there." }
            $configured = Test-Path (Join-Path $DataDir "deployment.json")
            Stop-ZirpServices -Hold
            try { Install-BundledPostgres $Current $R -Asked; Protect-SiteSecrets $R }
            finally { if ($configured) { Start-ZirpServices } else { Enable-ZirpServices } }
        }
        "services" {
            Assert-Admin
            $state = Get-State
            switch ($Action.ToLowerInvariant()) {
                "start" { Start-ZirpServices }
                "stop" { Stop-ZirpServices -Hold:$Hold }
                "restart" { Stop-ZirpServices; Start-ZirpServices }
                "install" { Install-RoleServices $(if ($state.Role) { $state.Role } else { "COMBINED" }) ($state.HvxAsService -eq "1") }
                "remove" { Stop-ZirpServices; foreach ($n in $AllServices) { Remove-ZirpService $n } }
                default { throw "services start|stop|restart|install|remove" }
            }
        }
        "uninstall" { Invoke-Uninstall }
        "purge-data" {
            Assert-Admin
            if (-not $Force) { throw "purge-data deletes every Zirp database, setting, photo and log on this PC. Add -Force." }
            # Deleting only the files on a PostgreSQL site leaves visit records
            # that point at missing photos. Ask the app what this PC holds first.
            $facts = $null
            if (Test-Path (Join-Path $Current "python64\python.exe")) {
                $py = Join-Path $Current "python64\python.exe"
                Push-Location $Current
                try { $raw = & $py -m app.cli db status 2>$null; $facts = ($raw | Select-Object -Last 1) | ConvertFrom-Json } catch {} finally { Pop-Location }
            }
            if ($facts -and $facts.may_reset_database) {
                Write-Host "This Site Server's visits are in PostgreSQL database '$($facts.database)' on $($facts.host)."
                Write-Host "A factory reset empties that database too (every visit, payment and vehicle of the site)."
                $typed = Read-Host "Type the database name to reset it and delete all data"
                Stop-ZirpServices   # nothing may hold the tables while they are dropped
                Push-Location $Current
                try { $out = & $py -m app.cli db reset --confirm-name $typed 2>&1; $code = $LASTEXITCODE } finally { Pop-Location }
                if ($code -ne 0) { throw "Database not reset; nothing deleted. $($out | Out-String)" }
                Write-Host "Database '$($facts.database)' emptied."
            } elseif ($facts -and $facts.local_photos_referenced_externally) {
                throw "The site database (on $($facts.host)) still references the photos on this PC. Reset the site from its Site Server, or configure shared media, before deleting this PC's data."
            }
            Stop-ZirpServices
            Remove-BundledPostgres   # its files are in the folder that goes now
            Stop-Transcript | Out-Null
            Remove-Item -LiteralPath $DataDir -Recurse -Force
            Write-Host "Deleted $DataDir"
            exit 0
        }
        default { throw "Unknown command '$Command'. See: Get-Help $PSCommandPath" }
    }
    Stop-Transcript | Out-Null
    exit 0
} catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    # The installer shows this text in its error box.
    try { Write-TextFile (Join-Path $InstallLogDir "last-error.txt") $_.Exception.Message } catch {}
    Write-Host "Log: $RunLog"
    Stop-Transcript | Out-Null
    exit 1
}
