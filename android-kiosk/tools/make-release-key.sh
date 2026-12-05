#!/bin/sh
# Ubuntu twin of make-release-key.ps1: one release key, forever; back it up offline.
#   sh tools/make-release-key.sh ~/keys/zirp-kiosk.jks
set -eu
store="$1"; alias="${2:-zirp-kiosk}"
[ -e "$store" ] && { echo "$store exists; refusing to overwrite a signing key" >&2; exit 1; }
printf 'Choose a keystore password (12+ characters): '; stty -echo; read -r pw; stty echo; echo
[ "${#pw}" -ge 12 ] || { echo "password too short" >&2; exit 1; }
keytool -genkeypair -v -keystore "$store" -alias "$alias" -keyalg RSA -keysize 3072 -validity 10000 \
  -storepass "$pw" -keypass "$pw" -dname "CN=Zirp Kiosk, O=Zirp"
cat > "$(dirname "$0")/../keystore.properties" <<PROPS
storeFile=$store
storePassword=$pw
keyAlias=$alias
keyPassword=$pw
PROPS
echo "Wrote keystore.properties (git-ignored). Back up $store and the password offline."
