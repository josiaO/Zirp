<# Code signing for build.ps1 (dot-sourced).

   Every way of signing ends as one certificate in the Windows certificate
   store, used by its thumbprint. So no password is ever on a command line,
   where any program on the build PC could read it:

     * a certificate on a USB token or in the CA's cloud: the CA's own software
       puts it in the store, and asks for the PIN itself;
     * a .pfx file: imported for this build only and removed afterwards. #>

function Open-SigningCertificate([string]$Thumbprint, [string]$PfxPath, [string]$PfxPassword) {
    <# @{ Certificate; Imported } or $null when no signing was asked for. #>
    $imported = $false
    if ($Thumbprint) {
        # Copied from the certificate window it has spaces and an invisible first character.
        $Thumbprint = ($Thumbprint -replace '[^0-9A-Fa-f]', '').ToUpperInvariant()
        $cert = Get-ChildItem Cert:\CurrentUser\My, Cert:\LocalMachine\My -ErrorAction SilentlyContinue |
            Where-Object { $_.Thumbprint -eq $Thumbprint } | Select-Object -First 1
        if (-not $cert) { throw "Code-signing certificate $Thumbprint is not in the certificate store. Is the token plugged in?" }
    } elseif ($PfxPath) {
        if (-not (Test-Path $PfxPath)) { throw "The certificate file in ZIRP_SIGN_PFX was not found." }
        $flags = [Security.Cryptography.X509Certificates.X509KeyStorageFlags]"UserKeySet, PersistKeySet"
        try { $cert = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList (Resolve-Path $PfxPath).Path, $PfxPassword, $flags }
        catch { throw "The certificate file could not be opened: wrong ZIRP_SIGN_PFX_PASSWORD, or a damaged file." }
        if (-not (Test-Path "Cert:\CurrentUser\My\$($cert.Thumbprint)")) {
            $store = New-Object Security.Cryptography.X509Certificates.X509Store -ArgumentList "My", "CurrentUser"
            $store.Open("ReadWrite")
            try { $store.Add($cert) } finally { $store.Close() }
            $imported = $true
        }
    } else { return $null }
    $signing = @{ Certificate = $cert; Imported = $imported }
    $problem = ""
    if (-not $cert.HasPrivateKey) { $problem = "has no private key here" }
    elseif ($cert.NotAfter -lt (Get-Date)) { $problem = "expired on $($cert.NotAfter.ToString('yyyy-MM-dd'))" }
    elseif (-not ($cert.EnhancedKeyUsageList | Where-Object { $_.ObjectId -eq "1.3.6.1.5.5.7.3.3" })) { $problem = "is not made for code signing" }
    if ($problem) { Close-SigningCertificate $signing; throw "The certificate '$($cert.Subject)' $problem." }
    return $signing
}

function Close-SigningCertificate($Signing) {
    # Only what this build put there: the certificate and its key.
    if ($Signing -and $Signing.Imported) {
        Remove-Item "Cert:\CurrentUser\My\$($Signing.Certificate.Thumbprint)" -DeleteKey -ErrorAction SilentlyContinue
        $Signing.Imported = $false
    }
}

function Get-InnoSignArgument([string]$SignTool, [string]$Thumbprint, [string]$TimestampUrl) {
    # $q is Inno Setup's own word for a quote. Real quotes inside an argument
    # do not survive Windows PowerShell 5.1.
    return "/Szirpsign=`$q$SignTool`$q sign /fd sha256 /tr $TimestampUrl /td sha256 /sha1 $Thumbprint `$f"
}

function Assert-Signed([string]$Path) {
    $sig = Get-AuthenticodeSignature $Path
    $name = Split-Path -Leaf $Path
    if ($sig.Status -ne "Valid") { throw "$name is not validly signed: $($sig.StatusMessage)" }
    # Without a timestamp the signature dies with the certificate.
    if (-not $sig.TimeStamperCertificate) { throw "$name has no timestamp. Check the internet connection and -TimestampUrl." }
}
