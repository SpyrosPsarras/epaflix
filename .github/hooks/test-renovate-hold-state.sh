#!/usr/bin/env bash
set -euo pipefail
script=.github/scripts/renovate-hold-state.sh
fails=0
check() {
  local expected=$1 head=$2 labels=$3 body=$4 got
  got=$(HEAD_REF=$head LABELS=$labels BODY=$body bash "$script" | cut -d'|' -f1)
  if [[ $got == "$expected" ]]; then echo "ok - $head [$labels] -> $got"; else echo "not ok - $head [$labels] -> $got, expected $expected"; fails=1; fi
}
breaking=$'Release notes\n### ⚠ BREAKING CHANGES\n- removed flag'
check success t3/some-fix '' "$breaking"
check success renovate/t3code-runtime-inputs '' "$breaking"
check pending renovate/foo-1.x '' "$breaking"
check pending renovate/foo-1.x renovate,other 'BREAKING CHANGE: api'
check pending renovate/foo-1.x breaking-reviewed "$breaking"
check success renovate/foo-1.x renovate,renovate:breaking-reviewed "$breaking"
check success renovate/foo-1.x renovate 'Bug fixes only'
exit $fails
