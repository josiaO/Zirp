<#
.SYNOPSIS
    Locks an Android payment kiosk to the Zirp Kiosk app ("device owner"), step by step.
    Start it with Zirp-KioskLock.cmd or Start menu -> Zirp -> Lock a payment kiosk.
.DESCRIPTION
    Once per kiosk, with a USB cable. It checks first and changes nothing until you say yes.
    It needs Google's "SDK Platform-Tools" (adb), which Zirp may not ship: it shows where to get them.
    To copy it to a laptop, take Zirp-KioskLock.ps1 and Zirp-KioskLock.cmd together.
#>
param(
    [string]$Adb = "",
    [string]$Kiosk = "",        # address for a board that is reached over the network, e.g. 192.0.2.60:5555
    [switch]$Yes,               # no questions (for tests and technicians)
    [switch]$KeepDebugging      # leave USB debugging on, for work at the bench
)
$ErrorActionPreference = "Stop"
$App = "com.zirp.kiosk"
$Owner = "$App/.system.KioskAdminReceiver"
$ToolsPage = "https://developer.android.com/tools/releases/platform-tools"

function Stop-Here([string]$Why, [string]$Do) {
    Write-Host ""
    Write-Host $Why -ForegroundColor Yellow
    if ($Do) { Write-Host $Do }
    Write-Host "Nothing was changed on the kiosk."
    throw "stopped"
}

function Ask([string]$Question) {
    if ($Yes) { return $true }
    return (Read-Host "$Question (y/n)") -match '^\s*y'
}

function Find-Adb {
    $places = @($Adb, (Join-Path $PSScriptRoot "platform-tools\adb.exe"),
        "$env:ANDROID_HOME\platform-tools\adb.exe", "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe",
        "$env:USERPROFILE\Downloads\platform-tools\adb.exe", "$env:USERPROFILE\Downloads\platform-tools-latest-windows\platform-tools\adb.exe")
    foreach ($p in $places) { if ($p -and (Test-Path $p -PathType Leaf)) { return (Resolve-Path $p).Path } }
    $known = Get-Command adb.exe -ErrorAction SilentlyContinue
    if ($known) { return $known.Source }
    if ($Yes) { return "" }
    Write-Host "This needs Google's free 'SDK Platform-Tools' for Windows, once on this computer:"
    Write-Host "  1. Download them from $ToolsPage"
    Write-Host "  2. Right-click the downloaded file, choose 'Extract All'."
    if (Ask "Open that page now?") { Start-Process $ToolsPage }
    Read-Host "Press Enter when the file is extracted, then choose the 'platform-tools' folder" | Out-Null
    Add-Type -AssemblyName System.Windows.Forms
    $pick = New-Object System.Windows.Forms.FolderBrowserDialog
    $pick.Description = "Choose the platform-tools folder (it has adb.exe in it)"
    if ($pick.ShowDialog() -ne "OK") { return "" }
    foreach ($p in @("adb.exe", "platform-tools\adb.exe")) {
        $found = Join-Path $pick.SelectedPath $p
        if (Test-Path $found) { return $found }
    }
    return ""
}

function Invoke-Adb([string[]]$Arguments) {
    # adb writes notes to stderr; Windows PowerShell 5.1 would turn those into errors.
    $ErrorActionPreference = "Continue"
    $output = & $script:AdbPath @Arguments 2>&1 | ForEach-Object { "$_" }
    return (@($output) -join "`n")
}
function Invoke-Kiosk([string[]]$Arguments) { return Invoke-Adb (@("-s", $script:Serial) + $Arguments) }

function Get-Kiosks {
    $rows = @((Invoke-Adb @("devices", "-l")) -split "`n" | Where-Object { $_ -match '^(\S+)\s+(device|unauthorized|offline)\b' })
    return @($rows | ForEach-Object {
        [void]($_ -match '^(\S+)\s+(\S+)(?:.*\bmodel:(\S+))?')
        [pscustomobject]@{ Serial = $Matches[1]; State = $Matches[2]; Model = $Matches[3] }
    })
}

function Test-Locked { return (Invoke-Kiosk @("shell", "dumpsys", "activity", "activities")) -match 'mLockTaskModeState=LOCKED' }

function Lock-Kiosk {
    $script:AdbPath = Find-Adb
    if (-not $script:AdbPath) { Stop-Here "Platform-Tools (adb.exe) were not found." "Get them from $ToolsPage and start this again." }

    Write-Host ""
    Write-Host "On the kiosk:"
    Write-Host "  1. Android Settings -> About: tap 'Build number' seven times. This shows 'Developer options'."
    Write-Host "  2. Settings -> Developer options: switch on 'USB debugging'."
    Write-Host "  3. Connect the kiosk to this computer with a USB cable, and press OK when the kiosk asks to allow it."
    if (-not $Yes) { Read-Host "Press Enter when that is done" | Out-Null }
    if ($Kiosk) { Invoke-Adb @("connect", $Kiosk) | Out-Null }

    $all = Get-Kiosks
    $ready = @($all | Where-Object { $_.State -eq "device" })
    if (-not $ready.Count) {
        if ($all | Where-Object { $_.State -eq "unauthorized" }) { Stop-Here "The kiosk has not allowed this computer yet." "Press OK on the kiosk's question 'Allow USB debugging?', then start this again." }
        Stop-Here "No kiosk found." "Check the cable (some only charge), the port on the kiosk, and that USB debugging is on. Some boards need their maker's USB driver."
    }
    if ($Kiosk) { $ready = @($ready | Where-Object { $_.Serial -eq $Kiosk }) }
    if ($ready.Count -ne 1) { Stop-Here "$($ready.Count) Android devices match." "Leave only the kiosk connected and start this again." }
    $script:Serial = $ready[0].Serial
    Write-Host "Found: $($ready[0].Model) ($($ready[0].Serial))"

    if ((Invoke-Kiosk @("shell", "pm", "path", $App)) -notmatch 'package:') {
        Stop-Here "The Zirp Kiosk app is not on this device." "Install it first (see the kiosk guide)."
    }
    $policy = Invoke-Kiosk @("shell", "dumpsys", "device_policy")
    $holder = [regex]::Match($policy, '(?s)Device Owner:.*?ComponentInfo\{([^/}]+)/').Groups[1].Value
    if ($holder -and $holder -ne $App) { Stop-Here "This device is already managed by another app ($holder)." "Only a factory reset of the kiosk frees it." }
    if (-not $holder) {
        # Settled now, not after a refusal: once locked, a test build can never become the real app.
        if ((Invoke-Kiosk @("shell", "dumpsys", "package", $App)) -match 'flags=\[[^\]]*\bDEBUGGABLE\b') {
            Stop-Here "This kiosk has a test build of the app (app-debug.apk)." ("Android would never let it update to the real app. Uninstall it, install the released " +
                "Zirp-Kiosk file, connect it to Zirp again, then start this again.")
        }
        $accounts = [regex]::Match((Invoke-Kiosk @("shell", "dumpsys", "account")), 'Accounts:\s*(\d+)').Groups[1].Value
        if ($accounts -and [int]$accounts -gt 0) {
            Stop-Here "The kiosk has $accounts account(s) on it, and Android allows the lock only without any." `
                "Remove them in Android Settings -> Accounts (for example the Google account), then start this again."
        }
        Write-Host ""
        Write-Host "This locks the device to Zirp Kiosk: no Home button, no other apps, and the kiosk starts by itself after a power cut."
        Write-Host "To undo it later: kiosk setup (needs the setup PIN) -> Remove the kiosk lock for good."
        if (-not (Ask "No driver is paying now, and this is the kiosk to lock?")) { Stop-Here "Stopped." "" }
        $answer = Invoke-Kiosk @("shell", "dpm", "set-device-owner", $Owner)
        if ($answer -notmatch 'Success') {
            if ($answer -match 'account') { Stop-Here "Android still finds an account on the kiosk." "Remove every account in Android Settings -> Accounts. If there is none, reset the kiosk to factory settings and install the app before anything else." }
            if ($answer -match 'users? on the device|several users') { Stop-Here "The kiosk has more than one user or a guest." "Remove the other users in Android Settings -> Users, then start this again." }
            Stop-Here "Android refused: $(($answer -split "`n" | Where-Object { $_.Trim() } | Select-Object -First 1))" "A factory reset of the kiosk, with the app installed before anything else, usually helps."
        }
        Write-Host "The app now manages this kiosk." -ForegroundColor Green
    } else { Write-Host "The app already manages this kiosk." }

    # Out of the app and in again: it starts the lock when it comes to the front.
    Invoke-Kiosk @("shell", "input", "keyevent", "KEYCODE_HOME") | Out-Null
    Invoke-Kiosk @("shell", "am", "start", "-n", "$App/.ui.MainActivity") | Out-Null
    $locked = $false
    for ($i = 0; $i -lt 10 -and -not $locked; $i++) { Start-Sleep -Seconds 1; $locked = Test-Locked }
    if ($locked) { Write-Host "The kiosk is locked." -ForegroundColor Green }
    else { Write-Host "The kiosk screen is not locked yet: open Zirp Kiosk on it. The yellow line at the bottom must go away." -ForegroundColor Yellow }

    if (-not $KeepDebugging -and (Ask "Switch USB debugging off again? Recommended: with it on, anyone with a cable can control the kiosk.")) {
        Invoke-Kiosk @("shell", "settings", "put", "global", "adb_enabled", "0") | Out-Null
        Write-Host "USB debugging is off."
    } else { Write-Host "USB debugging is still on. Switch it off before the kiosk goes to its place." -ForegroundColor Yellow }
}

$ours = -not (Get-Process adb -ErrorAction SilentlyContinue)
$code = 0
try { Lock-Kiosk }
catch { $code = 1; if ("$_" -ne "stopped") { Write-Host "Something went wrong: $_" -ForegroundColor Red } }
finally {
    # adb leaves a background program behind; only stop it when it was not already running.
    if ($ours -and $script:AdbPath) { Invoke-Adb @("kill-server") | Out-Null }
}
if (-not $Yes) { Read-Host "Press Enter to close" | Out-Null }
exit $code
