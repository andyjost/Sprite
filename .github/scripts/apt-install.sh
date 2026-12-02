#!/bin/sh
# Shared CI apt setup; also valid when invoked with bash.
set -eu

# CI policy for transient mirrors: three tries, ten seconds between tries.
APT_ATTEMPTS=${APT_ATTEMPTS:-3}
APT_PAUSE=${APT_PAUSE:-10}
# Three minutes per update (including candidate checks) or install/recovery.
APT_LIMIT=${APT_LIMIT:-180}
# Five seconds for TERM cleanup before KILL; apt gets 20 s network timeouts
# and two internal retries. Outer deadline includes all apt internal retries.
APT_GRACE=${APT_GRACE:-5}
APT_NETWORK_TIMEOUT=${APT_NETWORK_TIMEOUT:-20}
APT_NETWORK_RETRIES=${APT_NETWORK_RETRIES:-2}
# Final reap gets at most 5 s after KILL. Worst case (excluding startup):
# 6 * (180 + 5 + 5) + 4 * 10 = 1180 s, under 20 minutes.
# Update exhaustion: 3 * 190 + 2 * 10 = 590 s, under 10 minutes.
# Repair shares the install attempt limit; it does not add an attempt.

# Internal attempt runs inside the deadline and, if needed, under sudo.
if [ "${1:-}" = --attempt ]; then
  call=$2
  attempt=$3
  shift 3
  export LC_ALL=C
  apt_call() {
    apt-get -o Acquire::http::Timeout="$APT_NETWORK_TIMEOUT" \
      -o Acquire::https::Timeout="$APT_NETWORK_TIMEOUT" \
      -o Acquire::Retries="$APT_NETWORK_RETRIES" \
      -o Dpkg::Use-Pty=0 "$@"
  }
  if [ "$call" = install ] && [ "$attempt" -gt 1 ]; then
    # A killed dpkg may have unpacked packages without configuring them.
    dpkg --configure -a || apt_call --fix-broken install -y --no-install-recommends || exit "$?"
  fi
  if [ "$call" = install ]; then
    set -- install -y --no-install-recommends "$@"
  else
    set -- update
  fi
  # The last try tolerates a repository that cannot be refreshed when every
  # requested package has a candidate, possibly from lists fetched earlier.
  if [ "$call" = update ] && [ "$attempt" -lt "$APT_ATTEMPTS" ]; then
    set -- -o APT::Update::Error-Mode=any "$@"
  fi
  apt_call "$@" && status=0 || status=$?
  [ "$status" -eq 0 ] || exit "$status"
  if [ "$call" = update ]; then
    for package in $APT_PACKAGES; do
      candidate=$(apt-cache policy "$package") || exit 1
      case "$candidate" in
        *'Candidate: (none)'*|'') echo "No installation candidate: $package" >&2; exit 1 ;;
        *'Candidate: '*) ;;
        *) echo "No installation candidate: $package" >&2; exit 1 ;;
      esac
    done
  fi
  exit 0
fi

[ "$#" -gt 0 ] || { echo 'Usage: apt-install.sh PACKAGE...' >&2; exit 2; }
APT_PACKAGES="$*"
export APT_PACKAGES APT_NETWORK_TIMEOUT APT_NETWORK_RETRIES APT_ATTEMPTS

# Neither timeout nor bash is guaranteed by the slim image configuration.
# Use its existing Python (also present on Ubuntu runners) to kill the group.
# The limit cannot reach a program that leaves the group on purpose.
bounded() {
  python3 - "$APT_LIMIT" "$APT_GRACE" "$@" <<'PY'
import os
import signal
import subprocess
import sys
process = subprocess.Popen(sys.argv[3:], start_new_session=True)
try:
    status = process.wait(timeout=float(sys.argv[1]))
except subprocess.TimeoutExpired:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError:
        # Darwin answers EPERM when the group contains only zombies.
        if sys.platform != 'darwin':
            raise
    # Keep the group alive until the grace expires, even if its leader exits.
    import time
    time.sleep(float(sys.argv[2]))
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        if sys.platform != 'darwin':
            raise
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        print("apt-install: process not reaped within 5 s after KILL",
              file=sys.stderr)
    status = 124
sys.exit(status if status >= 0 else 128 - status)
PY
}

# Run the deadline as root too, so it can signal apt's privileged children.
if [ "$(id -u)" -ne 0 ]; then
  exec sudo env APT_ATTEMPTS="$APT_ATTEMPTS" APT_PAUSE="$APT_PAUSE" \
    APT_LIMIT="$APT_LIMIT" APT_GRACE="$APT_GRACE" \
    APT_NETWORK_TIMEOUT="$APT_NETWORK_TIMEOUT" \
    APT_NETWORK_RETRIES="$APT_NETWORK_RETRIES" sh "$0" "$@"
fi

for call in update install; do
  attempt=1
  while :; do
    # update has no package operands; candidate checks use APT_PACKAGES.
    if [ "$call" = update ]; then
      if bounded sh "$0" --attempt "$call" "$attempt"; then status=0; else status=$?; fi
    else
      if bounded sh "$0" --attempt "$call" "$attempt" "$@"; then status=0; else status=$?; fi
    fi
    echo "apt-install: $call attempt $attempt/$APT_ATTEMPTS ended with status $status"
    [ "$status" -ne 0 ] || break
    if [ "$attempt" -ge "$APT_ATTEMPTS" ]; then
      echo "apt-install: $call failed after $APT_ATTEMPTS attempts" >&2
      exit 1
    fi
    sleep "$APT_PAUSE"
    attempt=$((attempt + 1))
  done
done
