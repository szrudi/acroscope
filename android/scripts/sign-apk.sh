#!/usr/bin/env bash
# Signs a release APK of the companion app with the key the environment hands over, and with nothing else.
#
#   ANDROID_KEYSTORE_BASE64   the key store, base64: PKCS12, the key under the alias `acroscope`
#   ANDROID_KEY_PASSWORD      its password, the store's and the key's alike
#   sign-apk.sh <unsigned.apk> <signed.apk>
#
# Gradle leaves the release build unsigned (app/build.gradle.kts); this is the one place a key meets an APK, and it
# runs the SDK's apksigner and nothing else. Without a key it stops and signs nothing. The key store is written to a
# folder of its own under the runner's temp dir (RUNNER_TEMP; TMPDIR or /tmp on a dev machine), which only this user
# reads, and that folder is removed when the script ends, however it ends. The key and its password travel through
# the environment and a pipe, never on a command line and never through a here-document (which the shell may keep
# in a file of its own), and nothing of them is printed: no tracing here.
set -euo pipefail
. "$(dirname "$0")/tools.sh"

[ $# -eq 2 ] || { echo "usage: sign-apk.sh <unsigned.apk> <signed.apk>" >&2; exit 2; }
unsigned=$1 signed=$2
[ -f "$unsigned" ] || { echo "no APK to sign: $unsigned" >&2; exit 1; }
rm -f "$signed" "$signed.idsig"                 # what was there is never taken for what this run signed
if [ -z "${ANDROID_KEYSTORE_BASE64:-}" ] || [ -z "${ANDROID_KEY_PASSWORD:-}" ]; then
  echo "no key: ANDROID_KEYSTORE_BASE64 and ANDROID_KEY_PASSWORD are not both set. Nothing is signed: $unsigned stays as it is." >&2
  exit 1
fi
apksigner=$(build_tool apksigner)

umask 077
dir=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/acroscope-key.XXXXXX")
trap 'rm -rf "$dir"' EXIT
if ! printf '%s' "$ANDROID_KEYSTORE_BASE64" | base64 --decode > "$dir/key.p12" 2> /dev/null; then
  echo "the key store in ANDROID_KEYSTORE_BASE64 is no base64. Nothing is signed." >&2
  exit 1
fi

# into the key's folder first: a signing that fails halfway leaves nothing under the name asked for
if ! "$apksigner" sign --ks "$dir/key.p12" --ks-type PKCS12 --ks-key-alias acroscope \
    --ks-pass env:ANDROID_KEY_PASSWORD --key-pass env:ANDROID_KEY_PASSWORD \
    --v4-signing-enabled false --out "$dir/signed.apk" "$unsigned" > "$dir/said" 2>&1; then
  # apksigner's own words name the key store's file and can run to a stack trace: its first line that is no
  # warning of the JVM's says what it was
  echo "apksigner did not sign $unsigned: $(grep -v -m 1 '^WARNING' "$dir/said"). Nothing is signed." >&2
  exit 1
fi
umask 022
cp "$dir/signed.apk" "$signed"
echo "signed: $signed"
