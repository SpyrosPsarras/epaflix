#!/usr/bin/env bash
set -euo pipefail
if [[ $HEAD_REF != renovate/* ]]; then
  echo 'success|Not a Renovate PR'
elif [[ ",$LABELS," == *,renovate:breaking-reviewed,* ]]; then
  echo 'success|Breaking change reviewed by hand'
elif grep -qiE '^#+ .*breaking' <<<"$BODY" || grep -qE 'BREAKING[ _-]CHANGE' <<<"$BODY"; then
  echo "pending|Held: release notes flag a breaking change; review, then add label renovate:breaking-reviewed"
else
  # An assignment, so a failed lookup stops the script and the required status stays missing.
  files=$(gh api "${STATUS_URL/\/statuses\//\/commits\/}" --jq '.files[].filename')
  if grep -qx '2-k3s/23.mcp-hub/files/hub_services.py' <<<"$files"; then
    echo 'pending|Held: adds a service to the MCP hub; review, then add label renovate:breaking-reviewed'
  else
    echo 'success|Release notes flag no breaking change'
  fi
fi
