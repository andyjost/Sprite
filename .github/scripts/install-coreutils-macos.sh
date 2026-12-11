#!/bin/bash
# Builds pinned GNU coreutils for Intel macOS, which has no Homebrew bottle.
# Both macOS workflows cache PREFIX outside the checkout.  Issue #445.
set -euo pipefail
VERSION=9.12
SHA256=a480198559733e9b3da999e90543ac6f888a2caa544d8d664c5a1f17e528e210
# These environment overrides exist for the test of this script.
urls=${COREUTILS_URLS:-"https://ftpmirror.gnu.org/coreutils/coreutils-$VERSION.tar.xz https://mirrors.kernel.org/gnu/coreutils/coreutils-$VERSION.tar.xz https://ftp.gnu.org/gnu/coreutils/coreutils-$VERSION.tar.xz"}
digest=${COREUTILS_SHA256:-$SHA256}
if [ "$#" -ne 1 ] || [ -z "$1" ]; then
  echo "usage: $0 PREFIX" >&2
  exit 2
fi
PREFIX=$1
if [ -e "$PREFIX" ] || [ -L "$PREFIX" ]; then
  if [ ! -d "$PREFIX" ] || [ -n "$(ls -A "$PREFIX")" ]; then
    echo "PREFIX must be absent or an empty directory" >&2
    exit 2
  fi
fi
work=
cleanup() {
  status=$?
  trap - EXIT
  if [ "$status" -ne 0 ]; then rm -rf -- "$PREFIX"; fi
  if [ -n "$work" ]; then rm -rf -- "$work"; fi
  exit "$status"
}
trap cleanup EXIT
mkdir -p "$PREFIX"
PREFIX=$(cd "$PREFIX" && pwd -P)
work=$(mktemp -d /tmp/sprite-coreutils.XXXXXXXX)
archive=$work/coreutils.tar.xz
found=false
for round in 1 2; do
  for url in $urls; do
    if curl --fail --location --silent --show-error --connect-timeout 15 --max-time 300 \
        "$url" --output "$archive"; then
      if command -v shasum >/dev/null; then
        actual=$(shasum -a 256 "$archive")
      else
        actual=$(sha256sum "$archive")
      fi
      actual=${actual%% *}
      if [ "$actual" = "$digest" ]; then
        found=true
        break 2
      fi
      echo "Attempt $round: $url: SHA-256 $actual (expected $digest)" >&2
    else
      status=$?
      echo "Attempt $round: $url: curl status $status" >&2
    fi
    rm -f "$archive"
  done
done
if [ "$found" != true ]; then
  echo "No URL supplied the verified coreutils archive" >&2
  exit 1
fi
tar -xf "$archive" -C "$work"
cd "$work/coreutils-$VERSION"
./configure --prefix="$PREFIX" --without-openssl --without-libgmp \
  --without-selinux --disable-nls
if [ "$(uname -s)" = Darwin ]; then
  jobs=$(sysctl -n hw.ncpu)
elif command -v nproc >/dev/null; then
  jobs=$(nproc)
else
  jobs=$(getconf _NPROCESSORS_ONLN)
fi
make -j "$jobs"
make install
version=$("$PREFIX/bin/timeout" --version)
if [ "${version%%$'\n'*}" != "timeout (GNU coreutils) $VERSION" ]; then
  echo "Unexpected timeout version: $version" >&2
  exit 1
fi
status=0
"$PREFIX/bin/timeout" 1 sleep 5 || status=$?
if [ "$status" -ne 124 ]; then
  echo "timeout check returned $status; expected 124" >&2
  exit 1
fi
