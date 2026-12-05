# Creates the one release signing key for the Zirp kiosk app and a matching
# keystore.properties. Run once, on the build PC, then back the key up offline:
# an APK signed with a different key cannot update an installed kiosk.
#   powershell -File tools\make-release-key.ps1 -KeyStore C:\keys\zirp-kiosk.jks
param(
    [Parameter(Mandatory = $true)][string]$KeyStore,
    [string]$Alias = "zirp-kiosk"
)
$ErrorActionPreference = "Stop"
if (Test-Path $KeyStore) { throw "$KeyStore already exists; refusing to overwrite a signing key." }
$keytool = if ($env:JAVA_HOME) { Join-Path $env:JAVA_HOME "bin\keytool.exe" } else { "keytool" }
$secure = Read-Host "Choose a keystore password (12+ characters)" -AsSecureString
$password = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
if ($password.Length -lt 12) { throw "Password too short." }
& $keytool -genkeypair -v -keystore $KeyStore -alias $Alias -keyalg RSA -keysize 3072 -validity 10000 `
    -storepass $password -keypass $password -dname "CN=Zirp Kiosk, O=Zirp"
if ($LASTEXITCODE -ne 0) { throw "keytool failed" }
$props = Join-Path (Split-Path $PSScriptRoot -Parent) "keystore.properties"
@"
storeFile=$($KeyStore -replace '\','/')
storePassword=$password
keyAlias=$Alias
keyPassword=$password
"@ | Set-Content -Encoding ascii $props
Write-Host "Wrote $props (git-ignored). Back up $KeyStore and the password somewhere safe and offline."
