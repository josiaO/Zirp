#!/bin/sh
# Ubuntu twin of make-release-key.ps1: one release key, forever; back it up offline.
#   sh tools/make-release-key.sh ~/keys/zirp-kiosk.jks
# The password is never on a command line and never written to a file.
set -eu
store="$1"; alias="${2:-zirp-kiosk}"
props="$(dirname "$0")/../keystore.properties"
[ -e "$store" ] && { echo "$store exists; refusing to overwrite a signing key" >&2; exit 1; }
[ -e "$props" ] && { echo "$props already names a signing key; only one key may ever sign the kiosk app" >&2; exit 1; }
printf 'Choose a password for the key (12+ characters): '; stty -echo; IFS= read -r pw; stty echo; echo
[ "${#pw}" -ge 12 ] || { echo "password too short" >&2; exit 1; }
ZIRP_KIOSK_KEY_PASSWORD="$pw" keytool -genkeypair -keystore "$store" -storetype PKCS12 -alias "$alias" -keyalg RSA \
  -keysize 3072 -validity 10000 -storepass:env ZIRP_KIOSK_KEY_PASSWORD -dname "CN=Zirp Kiosk, O=Zirp"
printf 'storeFile=%s\nkeyAlias=%s\n' "$(cd "$(dirname "$store")" && pwd)/$(basename "$store")" "$alias" > "$props"
echo "Wrote $props (git-ignored, no password in it). Back up $store and its password offline."
echo "Release build: ZIRP_KIOSK_KEY_PASSWORD in the environment, then ./gradlew test :app:assembleRelease"
