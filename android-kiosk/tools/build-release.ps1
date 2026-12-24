<# Builds the kiosk app a site gets: tested, signed with the release key and
   checked again after the build.

     powershell -ExecutionPolicy Bypass -File tools\build-release.ps1

   Needs JAVA_HOME (JDK 17), local.properties (Android SDK) and the key from
   tools\make-release-key.ps1. Asks for the key's password, or takes it from
   ZIRP_KIOSK_KEY_PASSWORD.
   Output, in android-kiosk\release: Zirp-Kiosk-<version>.apk and its .sha256. #>
param([switch]$Offline)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "release-key.ps1")
$project = Split-Path $PSScriptRoot -Parent
if (-not (Test-Path (Join-Path $project "keystore.properties"))) {
    throw "No release key yet. Create it once with tools\make-release-key.ps1."
}
$sdkLine = Get-Content (Join-Path $project "local.properties") -ErrorAction SilentlyContinue | Where-Object { $_ -match '^\s*sdk\.dir\s*=' } | Select-Object -First 1
$sdk = if ($sdkLine) { ($sdkLine -replace '^\s*sdk\.dir\s*=\s*', '') -replace '\\(.)', '$1' } else { $env:ANDROID_HOME }
if (-not $sdk -or -not (Test-Path $sdk)) { throw "The Android SDK was not found: write sdk.dir=C:/path/to/sdk into local.properties." }
$tools = Get-ChildItem (Join-Path $sdk "build-tools") -Directory | Sort-Object { [version]($_.Name -replace '[^0-9.].*$', '') } -Descending | Select-Object -First 1
if (-not $tools) { throw "The Android SDK has no build-tools." }

$given = [bool]$env:ZIRP_KIOSK_KEY_PASSWORD
Push-Location $project
try {
    if (-not $given) { $env:ZIRP_KIOSK_KEY_PASSWORD = Read-KeyPassword "Password of the release key" }
    $arguments = @("--no-daemon", "test", ":app:assembleRelease")
    if ($Offline) { $arguments += "--offline" }
    # Gradle's notes on stderr are not errors; its exit code is.
    $ErrorActionPreference = "Continue"
    & (Join-Path $project "gradlew.bat") @arguments
    $code = $LASTEXITCODE
    $ErrorActionPreference = "Stop"
    if ($code -ne 0) { throw "The build or its tests failed (see above). Nothing was released." }
} finally {
    Pop-Location
    if (-not $given) { Remove-Item Env:\ZIRP_KIOSK_KEY_PASSWORD -ErrorAction SilentlyContinue }
}

$built = Join-Path $project "app\build\outputs\apk\release\app-release.apk"
$facts = Get-ApkFacts $built $tools.FullName
Assert-ReleaseApk $facts
$out = Join-Path $project "release"
New-Item -ItemType Directory -Force $out | Out-Null
$name = "Zirp-Kiosk-$($facts.VersionName).apk"
Copy-Item $built (Join-Path $out $name) -Force
$hash = (Get-FileHash (Join-Path $out $name) -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText((Join-Path $out "$name.sha256"), "$hash  $name`n")
Write-Host ""
Write-Host "Ready: $(Join-Path $out $name)"
Write-Host "  version $($facts.VersionName) (code $($facts.VersionCode)), SHA-256 $hash"
Write-Host "  signed by $($facts.Subject), key fingerprint $($facts.Fingerprint)"
Write-Host "The fingerprint must be the same for every release; a kiosk refuses an update signed by another key."
