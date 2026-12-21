#!/bin/bash
# Runs the test files that match a pattern on one backend, one process per
# file, so that an abort in the C++ runtime fails one file and not the run.
# Usage: run-tests.sh cxx 'unit_*.py' [k/n]
# With k/n, only every n-th file starting at the k-th (1-based) runs, so that
# a matrix can spread the files over several runners.  SPRITE_TEST_FLAGS in
# the environment adds interpreter flags to the backend flag, in the syntax
# of SPRITE_INTERPRETER_FLAGS (for one, interpret:all).
# On the C++ backend the prepare pass of the runner (./run_tests
# --prepare-only; section 10 of tests/README) compiles the shared Curry
# products that the files of the shard use, once, before the test files.  Under
# the tiered default a test process interprets a module whose object is
# missing and never compiles it: without the pass, the files that inspect a
# compiled object fail on a fresh checkout, and the rest run interpreted.  A
# failed pass fails the shard.  The workflow extracts the overlay archive
# after the stage: the pass makes the module whose preprocessor the runner
# lacks (poker_four_of_a_kind of smap, currypp) from its archived FlatCurry.
# Under interpret:all and interpret:new a test process never compiles, and
# the pass is skipped.
# Files run in parallel under the runner's core count and memory budget.
# SPRITE_TEST_MEM_GB optionally fixes that budget for a local CI measurement.
set -uo pipefail
backend=$1
[ "$backend" = cxx ] || { echo "the backend must be cxx" >&2; exit 2; }
pattern=$2
shard=${3:-1/1}
k=${shard%/*}
n=${shard#*/}
if ! [[ "$shard" =~ ^[1-9][0-9]*/[1-9][0-9]*$ ]] || [ "$k" -gt "$n" ]; then
  echo "invalid shard: $shard (expected k/n, 1 <= k <= n)" >&2
  exit 2
fi
cd "$(dirname "$0")/../../tests"
export SPRITE_HOME
SPRITE_HOME="$(cd ../install && pwd)"
export PYTHONPATH="$PWD/lib"
export CURRYPATH="$PWD/data/curry"
extra="${SPRITE_TEST_FLAGS:+,$SPRITE_TEST_FLAGS}"
export SPRITE_INTERPRETER_FLAGS="backend:$backend$extra"
export LC_ALL=C.UTF-8
# The rotation of the C++ backend in step mode, as the test runner sets it:
# the exact counters and the order of the values of a search then reproduce
# (the flag "rotation" in curry.interpreter.flags).  A value set by the job
# wins; an empty value counts as unset.
export SPRITE_ROTATION="${SPRITE_ROTATION:-steps:65536}"
# The ICurry cache keeps the output of the Curry front end between runs; the
# workflow restores and saves its directory.  The directory exists even when
# no test compiles Curry, so the save step has something to save.
export SPRITE_CACHE_FILE="${SPRITE_CACHE_FILE-$PWD/.cache/icurry.db}"
mkdir -p "$(dirname "$SPRITE_CACHE_FILE")"
# A diverging program fails with an allocation error instead of taking the
# machine down.  macOS does not enforce the address-space limit, and its
# shell refuses to set it; the memory watchdog of the runner is the cap
# there.  The timeout command is GNU coreutils' (a cached source build on
# Intel macOS CI, or Homebrew on arm64 macOS CI).
ulimit -v 6291456 2>/dev/null || echo "note: no address-space cap on this platform"
timeout=$(command -v timeout || command -v gtimeout) \
  || { echo "the timeout command of GNU coreutils is needed" >&2; exit 2; }
# The files of the shard: every n-th file of the pattern from the k-th.
files=()
index=0
for file in $(ls $pattern | sort); do
  index=$((index + 1))
  if [ $(( (index - 1) % n + 1 )) -eq "$k" ]; then
    files+=("$file")
  fi
done
# An empty shard must not become the runner's default selection (all files).
if [ ${#files[@]} -eq 0 ]; then
  echo "no files selected for $pattern, shard $shard" >&2
  exit 2
fi
# Bash 3.2 treats an empty array as unset under nounset. Keep the shared
# argument array nonempty, including when no memory override was requested.
runner_args=(--backend "$backend")
if [ -n "${SPRITE_TEST_MEM_GB:-}" ]; then
  runner_args+=(--mem "$SPRITE_TEST_MEM_GB")
fi
case "$backend,$SPRITE_INTERPRETER_FLAGS," in
  cxx,*,interpret:all,*|cxx,*,interpret:new,*) prepare=no ;;
  cxx,*) prepare=yes ;;
  *) prepare=no ;;
esac
if [ "$prepare" = yes ] && [ ${#files[@]} -gt 0 ]; then
  echo "::group::$backend prepare pass"
  start=$(date +%s)
  if "$timeout" 3600 "$SPRITE_HOME/bin/python" -B -m testrunner -v \
       "${runner_args[@]}" --prepare-only "${files[@]}"; then
    status=ok
  else
    status=FAILED
  fi
  echo "$backend prepare pass $status $(( $(date +%s) - start ))s"
  echo "::endgroup::"
  if [ "$status" = FAILED ]; then
    echo "::error::$backend prepare pass failed"
    exit 1
  fi
fi
# --prepare is advisory in the runner; keep the strict prepare-only call
# above. auto respects CPU affinity and the platform core count, and the
# manifest caps limit admission to 60% of available memory by default.
# -v prints each file's complete output when it finishes, including failures.
exec "$SPRITE_HOME/bin/python" -B -m testrunner -v \
  "${runner_args[@]}" -j auto --timeout 1800 "${files[@]}"
