#!/usr/bin/env bash
# The release build's signing, rehearsed with a key made here and thrown away, and everything that must not pass.
#
#   test-signing.sh [<the unsigned release APK> [<the debug APK>]]
#
# After `./gradlew :app:assembleRelease :app:assembleDebug`, with ANDROID_HOME set and a JDK (JAVA_HOME, or on the
# PATH). Every pull request's run does this, and a release's run before the real key is touched. The key made here
# is shaped like the release's (PKCS12, the alias `acroscope`, one password, RSA 4096) and reaches sign-apk.sh as
# the release's does, through the two variables; check-apk.sh is then asked for this key's certificate instead of
# the release's. Nothing made here is kept, and no secret is needed.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
. "$here/tools.sh"
unsigned=${1:-$here/../app/build/outputs/apk/release/app-release-unsigned.apk}
debug_apk=${2:-$here/../app/build/outputs/apk/debug/app-debug.apk}
for f in "$unsigned" "$debug_apk"; do [ -f "$f" ] || { echo "no APK at $f: build it first" >&2; exit 2; }; done
apksigner=$(build_tool apksigner) && aapt2=$(build_tool aapt2) && zipalign=$(build_tool zipalign) || exit 2

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/temp"
passed=0 failed=0
ok() { echo "ok: $1"; passed=$((passed + 1)); }
bad() { echo "FAILED: $1" >&2; failed=$((failed + 1)); }
# passes <what> <command…>: the command must succeed.
passes() {
  local what=$1; shift
  if "$@" > "$work/out" 2>&1; then ok "$what"; else bad "$what: $(tail -n 3 "$work/out")"; fi
}
# fails <what> <words> <command…>: the command must fail, and say the words.
fails() {
  local what=$1 words=$2; shift 2
  if "$@" > "$work/out" 2>&1; then bad "$what: it passed"
  elif grep -qF -- "$words" "$work/out"; then ok "$what"
  else bad "$what: it failed without saying \"$words\": $(tail -n 3 "$work/out")"; fi
}
# holds <what> <test…>: a plain condition.
holds() { local what=$1; shift; if "$@"; then ok "$what"; else bad "$what"; fi; }
nothing_in() { [ -z "$(ls -A "$1")" ]; }

# a key store like the release's, and one whose key has another name
password=$(head -c 18 /dev/urandom | base64 | tr -d '/+=')
store() {   # store <file> <alias>
  THROWAWAY=$password keytool -genkeypair -keystore "$1" -storetype PKCS12 -alias "$2" -keyalg RSA -keysize 4096 \
    -validity 2 -dname "CN=acroscope throwaway" -storepass:env THROWAWAY > /dev/null 2>&1
}
store "$work/throwaway.p12" acroscope && store "$work/named-otherwise.p12" somebody || { echo "keytool made no key" >&2; exit 2; }
key=$(base64 -w0 "$work/throwaway.p12")
certificate=$(THROWAWAY=$password certificate_of "$work/throwaway.p12" acroscope THROWAWAY)
debug_certificate=$(DEBUG=android certificate_of "$here/../debug.keystore" androiddebugkey DEBUG)
another=$(printf 'another key' | sha256sum | cut -d' ' -f1)
with_colons=$(printf '%s' "$certificate" | tr 'a-f' 'A-F' | sed 's/../&:/g; s/:$//')

# sign <key store, base64> <password> <in> <out>: sign-apk.sh as the release workflow runs it
sign() { ANDROID_KEYSTORE_BASE64=$1 ANDROID_KEY_PASSWORD=$2 RUNNER_TEMP=$work/temp "$here/sign-apk.sh" "$3" "$4"; }
# what no run of sign-apk.sh may do: say the password or the key, or leave something of the key behind
quiet() { ! grep -qF -e "$password" -e "${key:0:64}" "$work/out" && nothing_in "$work/temp"; }

echo "# what Gradle built"
fails "the release APK comes out of Gradle unsigned" "does not verify" "$here/check-apk.sh" "$unsigned" "$certificate"

echo "# without a key"
echo "an older run's" > "$work/none.apk"
fails "no key: nothing is signed" "no key" env -u ANDROID_KEYSTORE_BASE64 -u ANDROID_KEY_PASSWORD "$here/sign-apk.sh" "$unsigned" "$work/none.apk"
holds "and what lay under the name asked for is gone" test ! -e "$work/none.apk"
fails "a key store without its password: nothing is signed" "no key" env -u ANDROID_KEY_PASSWORD ANDROID_KEYSTORE_BASE64="$key" "$here/sign-apk.sh" "$unsigned" "$work/none.apk"
fails "a password without its key store: nothing is signed" "no key" env -u ANDROID_KEYSTORE_BASE64 ANDROID_KEY_PASSWORD="$password" "$here/sign-apk.sh" "$unsigned" "$work/none.apk"
holds "neither left an APK" test ! -e "$work/none.apk"

echo "# with a key that is not the one"
fails "a wrong password: nothing is signed" "did not sign" sign "$key" "not-the-password" "$unsigned" "$work/none.apk"
holds "said without the key, and nothing of it left" quiet
fails "a key store that is no base64: nothing is signed" "no base64" sign "not base64 !!" "$password" "$unsigned" "$work/none.apk"
fails "a key store that is none: nothing is signed" "did not sign" sign "$(printf 'no key store' | base64 -w0)" "$password" "$unsigned" "$work/none.apk"
fails "a key under another name than acroscope: nothing is signed" "did not sign" sign "$(base64 -w0 "$work/named-otherwise.p12")" "$password" "$unsigned" "$work/none.apk"
holds "none of them left an APK, or anything of a key" eval '[ ! -e "$work/none.apk" ] && nothing_in "$work/temp"'

echo "# a signing that dies halfway"
# an apksigner that writes some of what it was asked for, and fails
mkdir -p "$work/dies/build-tools/1"
printf '#!/bin/sh\nwhile [ $# -gt 1 ]; do [ "$1" = --out ] && echo "half an APK" > "$2"; shift; done\necho "it died halfway" >&2\nexit 1\n' > "$work/dies/build-tools/1/apksigner"
chmod +x "$work/dies/build-tools/1/apksigner"
dies() { ANDROID_HOME=$work/dies sign "$key" "$password" "$unsigned" "$work/none.apk"; }
fails "an apksigner that fails after it began to write: nothing is signed" "did not sign $unsigned: it died halfway" dies
holds "and nothing lies under the name asked for, or is left of the key" eval '[ ! -e "$work/none.apk" ] && quiet'

echo "# with the throwaway key"
passes "signed" sign "$key" "$password" "$unsigned" "$work/signed.apk"
holds "said without the key, and nothing of it left" quiet
holds "the signed APK is there" test -s "$work/signed.apk"
passes "the check passes with this key's certificate" "$here/check-apk.sh" "$work/signed.apk" "$certificate"
cp "$work/out" "$work/facts"
build=$here/../app/build.gradle.kts
holds "it names the app's version as the build file has it" grep -qxF "versionName=$(sed -n 's/^ *versionName = "\(.*\)"$/\1/p' "$build")" "$work/facts"
holds "and its versionCode" grep -qxF "versionCode=$(sed -n 's/^ *versionCode = \([0-9]*\)$/\1/p' "$build")" "$work/facts"
holds "and the file's SHA-256" grep -qxF "sha256=$(sha256sum "$work/signed.apk" | cut -d' ' -f1)" "$work/facts"
holds "and the certificate" grep -qxF "certificate=$certificate" "$work/facts"
passes "a certificate written with colons and in capitals is the same one" "$here/check-apk.sh" "$work/signed.apk" "$with_colons"

echo "# what the check refuses"
fails "another key's certificate" "another key" "$here/check-apk.sh" "$work/signed.apk" "$another"
fails "a certificate that is none" "is no SHA-256" "$here/check-apk.sh" "$work/signed.apk" "7A:D8"
"$apksigner" sign --ks "$here/../debug.keystore" --ks-key-alias androiddebugkey --ks-pass pass:android --key-pass pass:android \
  --v4-signing-enabled false --out "$work/debug-key.apk" "$unsigned" > /dev/null 2>&1
fails "the release build signed with the debug key, even when that key's certificate is asked for" "the debug key" "$here/check-apk.sh" "$work/debug-key.apk" "$debug_certificate"
fails "the debug build" "the debug key" "$here/check-apk.sh" "$debug_apk" "$debug_certificate"
"$apksigner" sign --ks "$work/throwaway.p12" --ks-key-alias acroscope --ks-pass "pass:$password" \
  --next-signer --ks "$work/named-otherwise.p12" --ks-key-alias somebody --ks-pass "pass:$password" \
  --v3-signing-enabled false --v4-signing-enabled false --out "$work/two-keys.apk" "$unsigned" > /dev/null 2>&1
fails "the release build signed with two keys, the right one among them" "one signer was expected" "$here/check-apk.sh" "$work/two-keys.apk" "$certificate"
"$apksigner" sign --ks "$work/throwaway.p12" --ks-key-alias acroscope --ks-pass "pass:$password" \
  --v4-signing-enabled false --out "$work/debug-build.apk" "$debug_apk" > /dev/null 2>&1
fails "the debug build signed with the right key" "its id is" "$here/check-apk.sh" "$work/debug-build.apk" "$certificate"

# one fact wrong at a time: the SDK's tools with an aapt2 and an apksigner that read the signed APK and change one
# thing they say
mkdir -p "$work/sdk/build-tools/1"
printf '#!/bin/sh\nexec "%s" "$@"\n' "$zipalign" > "$work/sdk/build-tools/1/zipalign"
printf '#!/bin/sh\n"%s" "$@" | sed "$SAID_OTHERWISE"\n' "$aapt2" > "$work/sdk/build-tools/1/aapt2"
printf '#!/bin/sh\nsaid=$("%s" "$@" 2>&1); code=$?\nprintf "%%s\\n" "$said" | sed "$SIGNERS_SAID_OTHERWISE"\nexit $code\n' "$apksigner" > "$work/sdk/build-tools/1/apksigner"
chmod +x "$work/sdk/build-tools/1/"*
otherwise() { SAID_OTHERWISE=$1 SIGNERS_SAID_OTHERWISE=${2:-} ANDROID_HOME=$work/sdk "$here/check-apk.sh" "$work/signed.apk" "$certificate"; }
passes "(the stand-in tools, with nothing changed, pass)" otherwise ''
# apksigner's versions name a signer in two ways: the build tools up to 36 as "Signer #1 certificate …", those from
# 37 on as "V2 Signer: certificate …", once for each signature scheme. Whichever this machine has, both are read.
digest='certificate SHA-256 digest: '
passes "a signer named as the older apksigner names one" otherwise '' "s/^.*$digest/Signer #1 $digest/"
passes "a signer named as the newer one does, once for each signature scheme" otherwise '' "s/^.*\($digest.*\)$/V2 Signer: \1\nV3 Signer: \1/"
fails "a second certificate among the signers" "one signer was expected: 2" otherwise '' "\$a V3 Signer: $digest$another"
fails "no certificate among what apksigner says" "one signer was expected: 0" otherwise '' "/$digest/d"
fails "the debug build's id" "its id is" otherwise "s/^package: name='org.acroscope.companion'/package: name='org.acroscope.companion.debug'/"
fails "another app's id" "its id is" otherwise "s/^package: name='org.acroscope.companion'/package: name='org.acroscope.companionx'/"
fails "a debuggable build" "debuggable" otherwise '$a application-debuggable'
fails "a version with a suffix" "its version is" otherwise "s/ versionName='\([^']*\)'/ versionName='\1-debug'/"
fails "no versionCode" "its versionCode is" otherwise "s/ versionCode='[^']*'/ versionCode=''/"

# an APK whose stored entries lie anywhere: a phone refuses to install it, signed or not
python3 - "$unsigned" "$work/unaligned.apk" << 'EOF'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as old, zipfile.ZipFile(sys.argv[2], "w") as new:
    new.writestr(zipfile.ZipInfo("x"), b"x")                    # one byte in front, so that what follows is off
    for entry in old.infolist():
        new.writestr(entry, old.read(entry), compress_type=entry.compress_type)
EOF
passes "(apksigner puts it right by itself, as sign-apk.sh runs it)" eval 'sign "$key" "$password" "$work/unaligned.apk" "$work/aligned-again.apk" && "$here/check-apk.sh" "$work/aligned-again.apk" "$certificate"'
"$apksigner" sign --ks "$work/throwaway.p12" --ks-key-alias acroscope --ks-pass "pass:$password" --alignment-preserved true \
  --v4-signing-enabled false --out "$work/unaligned-signed.apk" "$work/unaligned.apk" > /dev/null 2>&1
fails "an APK that is not aligned" "not aligned" "$here/check-apk.sh" "$work/unaligned-signed.apk" "$certificate"

echo
if [ "$failed" -ne 0 ]; then echo "signing: $failed of $((passed + failed)) FAILED" >&2; exit 1; fi
echo "signing: all $passed passed"
