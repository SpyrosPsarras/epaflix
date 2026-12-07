#!/usr/bin/env bash
set -euo pipefail
if [[ $HEAD_REF != renovate/* ]]; then
  echo 'success|Not a Renovate PR'
elif [[ $HEAD_REF == renovate/t3code-runtime-inputs ]]; then
  echo 'success|Exempt: the T3 runtime smoke tests cover breaking changes'
elif [[ ",$LABELS," == *,renovate:breaking-reviewed,* ]]; then
  echo 'success|Breaking change reviewed by hand'
elif grep -qiE '^#+ .*breaking' <<<"$BODY" || grep -qE 'BREAKING[ _-]CHANGE' <<<"$BODY"; then
  echo "pending|Held: release notes flag a breaking change; review, then add label renovate:breaking-reviewed"
else
  echo 'success|Release notes flag no breaking change'
fi
