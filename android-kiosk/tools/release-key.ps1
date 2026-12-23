# Shared by make-release-key.ps1 and build-release.ps1 (dot-sourced).

function Read-KeyPassword([string]$Prompt, [switch]$Twice) {
    function ConvertTo-Plain([Security.SecureString]$Secure) {
        $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
        try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
    }
    $first = ConvertTo-Plain (Read-Host $Prompt -AsSecureString)
    if ($Twice -and $first -cne (ConvertTo-Plain (Read-Host "The same password again" -AsSecureString))) { throw "The two passwords differ." }
    return $first
}

function Invoke-Native([string]$Exe, [string[]]$Arguments) {
    # Java tools write notes to stderr; Windows PowerShell 5.1 would turn those into errors.
    $ErrorActionPreference = "Continue"
    $output = & $Exe @Arguments 2>&1 | ForEach-Object { "$_" }
    return @{ Code = $LASTEXITCODE; Output = @($output) }
}

function Invoke-Keytool([string[]]$Arguments) {
    $keytool = if ($env:JAVA_HOME) { Join-Path $env:JAVA_HOME "bin\keytool.exe" } else { "keytool.exe" }
    if (-not (Get-Command $keytool -ErrorAction SilentlyContinue)) { throw "keytool was not found. Set JAVA_HOME to the JDK 17 folder." }
    $done = Invoke-Native $keytool $Arguments
    if ($done.Code -ne 0) { throw "keytool failed: $($done.Output -join ' ')" }
    return $done.Output
}

function Get-ApkFacts([string]$Apk, [string]$BuildTools) {
    <# What is really inside a built APK: who signed it, its version, and whether it is a debug build. #>
    $signer = Invoke-Native (Join-Path $BuildTools "apksigner.bat") @("verify", "--print-certs", $Apk)
    $badging = Invoke-Native (Join-Path $BuildTools "aapt.exe") @("dump", "badging", $Apk)
    if ($badging.Code -ne 0) { throw "$Apk is not a readable APK." }
    $text = $badging.Output -join "`n"
    $certs = $signer.Output -join "`n"
    return @{
        Signed = ($signer.Code -eq 0)
        Subject = [regex]::Match($certs, "certificate DN: (.+)").Groups[1].Value.Trim()
        Fingerprint = [regex]::Match($certs, "certificate SHA-256 digest: ([0-9a-f]{64})").Groups[1].Value
        Package = [regex]::Match($text, "package: name='([^']+)'").Groups[1].Value
        VersionCode = [regex]::Match($text, "versionCode='([^']+)'").Groups[1].Value
        VersionName = [regex]::Match($text, "versionName='([^']+)'").Groups[1].Value
        Debuggable = ($text -match "(?m)^application-debuggable")
    }
}

function Assert-ReleaseApk($Facts) {
    if ($Facts.Package -ne "com.zirp.kiosk") { throw "This is not the kiosk app (package '$($Facts.Package)')." }
    if (-not $Facts.Signed) { throw "The APK is not signed. Android refuses to install it." }
    if ($Facts.Debuggable -or $Facts.Subject -match "CN=Android Debug") {
        throw "The APK is a debug build, or signed with a debug key. Never hand that to a site."
    }
}
