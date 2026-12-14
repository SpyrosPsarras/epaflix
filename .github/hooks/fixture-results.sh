#!/usr/bin/env bash
# Suites capture command diagnostics in $output before reporting a failure.
pass_count=0
fail_count=0

pass() {
  pass_count=$((pass_count + 1))
  printf 'ok - %s\n' "$1"
}

fail() {
  fail_count=$((fail_count + 1))
  printf 'not ok - %s\n' "$1" >&2
  if [ -s "$output" ]; then
    sed 's/^/  /' "$output" >&2
  fi
}

finish_fixtures() {
  printf '%s\n' "1..$((pass_count + fail_count))"
  if [ "$fail_count" -ne 0 ]; then
    printf '%s fixture test(s) failed\n' "$fail_count" >&2
    exit 1
  fi
  printf 'All %s fixture tests passed.\n' "$pass_count"
}
