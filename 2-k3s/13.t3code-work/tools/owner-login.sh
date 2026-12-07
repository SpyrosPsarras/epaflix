#!/usr/bin/env bash
set +x
set -euo pipefail

if [[ ! -t 0 || ! -t 1 ]]; then
  printf '%s\n' 'Run this script in your private interactive administrative terminal.' >&2
  exit 1
fi

TOOLS=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
case "${1:-}" in
  github)
    printf '%s\n' \
      'Log in to GitHub CLI with the code shown below. The token stays in a throwaway gh config.' \
      'If GitHub asks, approve GitHub CLI for the work organization.' \
      'The script then checks the token and saves it to the work grants Secret.'
    python3 "$TOOLS/provision.py" github "${@:2}"
    ;;
  azure)
    printf '%s\n' 'Follow the device-code instructions in this private terminal. The session persists in the work home.'
    kubectl --context epaflix -n t3code-work exec -it work-0 -c t3 -- az login --use-device-code "${@:2}"
    ;;
  *)
    printf '%s\n' 'Usage: bash owner-login.sh github [--replace] | azure [az login flags, e.g. --tenant <id>]' >&2
    exit 2
    ;;
esac
