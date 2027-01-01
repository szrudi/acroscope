# Sourced by the scripts beside it: where the Android SDK's own tools are, and how a certificate's SHA-256 is written
# when two of them are compared. Nothing here downloads anything: the tools are the machine's.

# apksigner runs the `java` on the PATH, and keytool lies beside that one: JAVA_HOME's, when it is set
if [ -n "${JAVA_HOME:-}" ]; then PATH="$JAVA_HOME/bin:$PATH"; fi

# build_tool <name>: the path of apksigner, aapt2 or zipalign in the newest build-tools the SDK holds.
build_tool() {
  local sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}
  [ -n "$sdk" ] || { echo "no Android SDK: ANDROID_HOME is not set" >&2; return 1; }
  local newest
  newest=$(ls "$sdk/build-tools" 2> /dev/null | sort -V | tail -n 1)
  [ -n "$newest" ] && [ -x "$sdk/build-tools/$newest/$1" ] || { echo "no $1 in $sdk/build-tools" >&2; return 1; }
  echo "$sdk/build-tools/$newest/$1"
}

# plain <fingerprint>: 64 hex digits in lower case, from either way of writing one (with colons, in capitals).
plain() { printf '%s' "$1" | tr -d ':[:space:]' | tr 'A-F' 'a-f'; }

# certificate_of <key store> <alias> <the name of the variable that holds its password>: the certificate's SHA-256.
certificate_of() {
  local listed
  listed=$(keytool -list -v -keystore "$1" -alias "$2" -storepass:env "$3") || return 1
  plain "$(printf '%s\n' "$listed" | sed -n 's/^[[:space:]]*SHA256: //p' | head -n 1)"
}
