#!/usr/bin/env bash
set -euo pipefail
script=.github/scripts/renovate-hold-state.sh
fails=0
bin=$(mktemp -d)
trap 'rm -r "$bin"' EXIT
# A stand-in gh: checks the commit URL, prints $FILES as the changed files, fails when FILES is "error".
cat >"$bin/gh" <<'EOF'
#!/usr/bin/env bash
[[ $2 == repos/o/r/commits/abc && $FILES != error ]] || exit 1
printf '%s\n' "$FILES"
EOF
chmod +x "$bin/gh"
export PATH="$bin:$PATH" STATUS_URL=repos/o/r/statuses/abc FILES=2-k3s/43.snapotter/kustomization.yaml
check() {
  local expected=$1 head=$2 labels=$3 body=$4 got
  got=$(HEAD_REF=$head LABELS=$labels BODY=$body bash "$script" | cut -d'|' -f1) || got=failed
  if [[ $got == "$expected" ]]; then echo "ok - $head [$labels] -> $got"; else echo "not ok - $head [$labels] -> $got, expected $expected"; fails=1; fi
}
breaking=$'Release notes\n### ⚠ BREAKING CHANGES\n- removed flag'
check success t3/some-fix '' "$breaking"
check pending renovate/foo-1.x '' "$breaking"
check pending renovate/foo-1.x renovate,other 'BREAKING CHANGE: api'
check pending renovate/foo-1.x breaking-reviewed "$breaking"
check success renovate/foo-1.x renovate,renovate:breaking-reviewed "$breaking"
check success renovate/foo-1.x renovate 'Bug fixes only'
hub=$'2-k3s/43.snapotter/kustomization.yaml\n2-k3s/23.mcp-hub/files/hub_services.py'
FILES=$hub check pending renovate/snapotter-snapotter-2.x renovate 'Bug fixes only'
FILES=$hub check success renovate/snapotter-snapotter-2.x renovate:breaking-reviewed 'Bug fixes only'
FILES=$hub check success feat/some-service '' 'Bug fixes only'
FILES=error check failed renovate/foo-1.x renovate 'Bug fixes only'
exit $fails
