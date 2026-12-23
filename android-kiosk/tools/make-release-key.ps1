<# Creates the one release signing key for the Zirp kiosk app, and a
   keystore.properties that says where it is. Run once, on the build PC, then
   back up the key file and its password offline, in two places: an APK signed
   with a different key cannot update an installed kiosk.

     powershell -ExecutionPolicy Bypass -File tools\make-release-key.ps1 -KeyStore C:\keys\zirp-kiosk.jks

   The password is asked for (or taken from ZIRP_KIOSK_KEY_PASSWORD). It is
   never put on a command line and never written to a file: keep it in your
   password manager. tools\build-release.ps1 asks for it again. #>
param(
    [Parameter(Mandatory = $true)][string]$KeyStore,
    [string]$Alias = "zirp-kiosk"
)
$ErrorActionPreference = "Stop"
$Properties = Join-Path (Split-Path $PSScriptRoot -Parent) "keystore.properties"
. (Join-Path $PSScriptRoot "release-key.ps1")

$KeyStore = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($KeyStore)
if (Test-Path $KeyStore) { throw "$KeyStore already exists; refusing to overwrite a signing key." }
if (Test-Path $Properties) { throw "$Properties already names a signing key. Only one key may ever sign the kiosk app." }
$folder = Split-Path $KeyStore -Parent
if (-not (Test-Path $folder)) { throw "The folder $folder does not exist." }

$given = [bool]$env:ZIRP_KIOSK_KEY_PASSWORD
try {
    if (-not $given) { $env:ZIRP_KIOSK_KEY_PASSWORD = Read-KeyPassword "Choose a password for the key (12+ characters)" -Twice }
    if ($env:ZIRP_KIOSK_KEY_PASSWORD.Length -lt 12) { throw "The password is too short: use 12 characters or more." }
    Invoke-Keytool @("-genkeypair", "-keystore", $KeyStore, "-storetype", "PKCS12", "-alias", $Alias, "-keyalg", "RSA",
        "-keysize", "3072", "-validity", "10000", "-storepass:env", "ZIRP_KIOSK_KEY_PASSWORD", "-dname", "CN=Zirp Kiosk, O=Zirp") | Out-Null
} finally { if (-not $given) { Remove-Item Env:\ZIRP_KIOSK_KEY_PASSWORD -ErrorAction SilentlyContinue } }

# Forward slashes: a backslash is an escape in a .properties file. No BOM: Java would read it as part of the first name.
$lines = "storeFile=$($KeyStore.Replace('\', '/'))`r`nkeyAlias=$Alias`r`n"
[IO.File]::WriteAllText($Properties, $lines, (New-Object Text.UTF8Encoding $false))
Write-Host "Created $KeyStore, and $Properties (git-ignored, no password in it)."
Write-Host "Now back up the key file and its password offline. Without them no installed kiosk can ever be updated."
