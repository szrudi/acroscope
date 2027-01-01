#!/usr/bin/env bash
# Is this the companion app's release APK, signed with the key it should be signed with?
#
#   check-apk.sh <signed.apk> <the SHA-256 of the certificate it should be signed with>
#
# The release workflow asks it of the APK it signed, with the release key's certificate (public: the README names
# it); a pull request's run asks it with the certificate of the throwaway key it made. It passes when the APK
#   - verifies (apksigner, by the Android versions the app runs on), with one signer,
#   - is signed with the certificate named, which is never the debug key's (../debug.keystore: anyone has that key),
#   - has the release app's id, org.acroscope.companion: not the debug build's, which ends in .debug,
#   - is not debuggable, and has a plain version with no suffix,
#   - is aligned as a phone wants an APK to be.
# It then prints, as a workflow step's outputs: versionName, versionCode, sha256 (the file's) and certificate.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
. "$here/tools.sh"

[ $# -eq 2 ] || { echo "usage: check-apk.sh <signed.apk> <the certificate's SHA-256>" >&2; exit 2; }
apk=$1 want=$(plain "$2")
no() { echo "check-apk: $*" >&2; exit 1; }
[ -f "$apk" ] || no "no APK at $apk"
[[ $want =~ ^[0-9a-f]{64}$ ]] || no "'$2' is no SHA-256 of a certificate: 64 hex digits, with or without colons"
apksigner=$(build_tool apksigner)
aapt2=$(build_tool aapt2)
zipalign=$(build_tool zipalign)

verified=$("$apksigner" verify --print-certs "$apk" 2>&1) || no "$apk does not verify: $(head -n 2 <<< "$verified" | tr '\n' ' ')"
# Each signer's certificate is in a line that ends "certificate SHA-256 digest: <64 hex digits>". How the line begins
# differs between apksigner's versions ("Signer #1", "V2 Signer:"), and a newer one says a signer once for each
# signature scheme: so every certificate it names, each counted once.
signers=$({ grep -o 'certificate SHA-256 digest: [0-9a-f]\{64\}$' <<< "$verified" || true; } | sed 's/.*: //' | sort -u)
[ "$(grep -c . <<< "$signers")" = 1 ] || no "one signer was expected: $(grep -c . <<< "$signers") signed $apk (apksigner said: $(head -n 3 <<< "$verified" | tr '\n' ' '))"
debug=$(DEBUG_KEY_PASSWORD=android certificate_of "$here/../debug.keystore" androiddebugkey DEBUG_KEY_PASSWORD) || debug=
[[ $debug =~ ^[0-9a-f]{64}$ ]] || no "the debug key's certificate could not be read, to tell it from this APK's"
[ "$signers" != "$debug" ] || no "$apk is signed with the debug key, which is in the repository for anyone to use"
[ "$signers" = "$want" ] || no "$apk is signed with another key: its certificate is $signers, not $want"

said=$("$aapt2" dump badging "$apk")
id=$(sed -n "s/^package: name='\([^']*\)'.*/\1/p" <<< "$said")
code=$(sed -n "s/^package: .* versionCode='\([^']*\)'.*/\1/p" <<< "$said")
name=$(sed -n "s/^package: .* versionName='\([^']*\)'.*/\1/p" <<< "$said")
[ "$id" = org.acroscope.companion ] || no "its id is '$id', not org.acroscope.companion"
! grep -qx 'application-debuggable' <<< "$said" || no "it is debuggable"
[[ $code =~ ^[1-9][0-9]*$ ]] || no "its versionCode is '$code', no number"
[[ $name =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || no "its version is '$name': a release's is a plain X.Y.Z, with nothing after it"
"$zipalign" -c -P 16 4 "$apk" > /dev/null || no "$apk is not aligned: a phone does not install it"

printf 'versionName=%s\nversionCode=%s\nsha256=%s\ncertificate=%s\n' "$name" "$code" "$(sha256sum "$apk" | cut -d' ' -f1)" "$signers"
