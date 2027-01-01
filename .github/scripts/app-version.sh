#!/usr/bin/env bash
# Has the companion app's versionCode risen since the last release, if the app changed since?
#
# A phone tells a newer app from the one it has by that number alone: it takes an APK with a higher one as an
# update, one with the same as the same app, and refuses a lower one. Every release carries the app's APK, so an
# app that changed since the last release needs a higher number before the next. This says so in plain words, on
# a pull request and again before a release is built.
#
# The last release is the newest tag v<X.Y.Z> on the remote. The app is what goes into its APK: everything under
# android/ but its README, its scripts and its tests. The checkout is compared as it lies, committed or not.
#
#   app-version.sh [remote]      (from the checkout's root; the remote is `origin` unless named)
set -euo pipefail
remote=${1:-origin}
build=android/app/build.gradle.kts

# the one line the number is written on, read as text
number() { sed -n 's/^[[:space:]]*versionCode = \([0-9]*\)[[:space:]]*$/\1/p'; }
code=$(number < "$build")
if ! [[ "$code" =~ ^[1-9][0-9]*$ ]]; then
  echo "no versionCode in $build: a line \`versionCode = <a number>\` was expected, and '$code' was found" >&2
  exit 1
fi

plain='^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
tags=$(git ls-remote --tags --refs "$remote")             # a remote that does not answer ends the script here
newest=$(sed -n 's|^[0-9a-f]*[[:space:]]refs/tags/v||p' <<< "$tags" | grep -E "$plain" | sort -V | tail -n 1 || true)
if [ -z "$newest" ]; then
  echo "no release yet: nothing to compare the companion app's versionCode $code with"
  exit 0
fi

# the release's commit, without its history where the checkout has none (a workflow's), and without making a tag here
shallow=()
if [ "$(git rev-parse --is-shallow-repository)" = true ]; then shallow=(--depth 1); fi
git fetch --quiet --no-tags ${shallow[@]+"${shallow[@]}"} "$remote" "refs/tags/v$newest"
released=$(git rev-parse 'FETCH_HEAD^{commit}')
then=$(git show "$released:$build" 2> /dev/null | number || true)
if ! [[ "$then" =~ ^[1-9][0-9]*$ ]]; then
  echo "the release v$newest had no companion app with a versionCode: nothing to compare $code with"
  exit 0
fi

app=(android ':(exclude)android/README.md' ':(exclude)android/scripts' ':(exclude,glob)android/*/src/test/**' ':(exclude,glob)android/*/src/testFixtures/**')
changed=$({ git diff --name-only "$released" -- "${app[@]}"; git ls-files --others --exclude-standard -- "${app[@]}"; } | sort -u)
if [ -z "$changed" ]; then
  echo "The companion app is as it was released in v$newest (versionCode $code)."
  exit 0
fi
count=$(grep -c . <<< "$changed")
what="$(head -n 1 <<< "$changed")"
if [ "$count" -gt 1 ]; then what="$count files, $what among them"; fi
if [ "$code" -gt "$then" ]; then
  echo "The companion app changed since the release v$newest ($what), and its versionCode rose from $then to $code."
  exit 0
fi
if [ "$code" -lt "$then" ]; then
  how="its versionCode went down from $then to $code: a phone that has the app from v$newest refuses the new APK"
else
  how="its versionCode is still $code: a phone that has the app from v$newest cannot tell the new APK from the one it has"
fi
cat >&2 << SAID
The companion app changed since the release v$newest ($what), and $how.
Raise versionCode in $build above $then, and versionName with it.
SAID
exit 1
