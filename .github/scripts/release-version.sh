#!/usr/bin/env bash
# What the release workflow does with the commit checked out here. It prints, as a workflow step's outputs,
#   version=<the version in acroscope/__init__.py>   tag=v<version>   release=true|false
# release=true for a plain X.Y.Z that is newer than every release (the tags v<X.Y.Z> on the remote). A version in
# the making (X.Y.Z.devN) releases nothing, nor does one that is out already, nor one older than the newest
# release: `latest` never goes back. Not knowing which tags are there is an error, never a release: the image of a
# version already out would be built again from another commit and pushed over it.
#
#   release-version.sh [remote]      (from the checkout's root; the remote is `origin` unless named)
set -euo pipefail
remote=${1:-origin}

# the one line the version is written on, read as text: nothing of the commit is run to decide a release
version=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' acroscope/__init__.py)
tag="v$version"
release=false
plain='^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
if ! [[ "$version" =~ $plain ]]; then
  echo "version '$version' is no plain X.Y.Z: nothing to release" >&2
else
  tags=$(git ls-remote --tags --refs "$remote")           # a remote that does not answer ends the script here
  released=$(sed -n 's|^[0-9a-f]*[[:space:]]refs/tags/v||p' <<< "$tags" | grep -E "$plain" || true)
  newest=$(sort -V <<< "$released" | tail -n 1)
  if grep -qxF "$version" <<< "$released"; then
    echo "$tag is out already: nothing to release" >&2
  elif [ -n "$newest" ] && [ "$(printf '%s\n%s\n' "$newest" "$version" | sort -V | tail -n 1)" != "$version" ]; then
    echo "$version is older than the newest release, $newest: nothing to release" >&2
  else
    release=true
  fi
fi
printf 'version=%s\ntag=%s\nrelease=%s\n' "$version" "$tag" "$release"
