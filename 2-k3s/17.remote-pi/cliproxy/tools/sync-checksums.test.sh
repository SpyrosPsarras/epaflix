#!/usr/bin/env bash
set -euo pipefail
src="$(cd "$(dirname "$0")" && pwd)"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/cliproxy/tools" "$tmp/gh/o/a/releases/download/v1.2.0" "$tmp/gh/o/b/releases/download/v0.1.0"
cp "$src/sync-checksums.sh" "$tmp/cliproxy/tools/"
old=$(printf '0%.0s' $(seq 64))
want_a=$(printf 'a%.0s' $(seq 64))
want_b=$(printf 'B%.0s' $(seq 64))
cat > "$tmp/cliproxy/deployment.yaml" <<EOF
          command:
            - sh
            - /scripts/fetch-plugin.sh
          args:
            - plugin-a
            # renovate: datasource=github-releases depName=o/a
            - "1.2.0"
            - $old
            - o/a
          command:
            - sh
            - /scripts/fetch-plugin.sh
          args:
            - plugin-b
            - "0.1.0"
            - $old
            - o/b
EOF
printf '%s  plugin-a_1.2.0_linux_amd64.zip\n%s  plugin-a_1.2.0_darwin_arm64.zip\n' "$want_a" "$old" > "$tmp/gh/o/a/releases/download/v1.2.0/checksums.txt"
printf '%s *plugin-b_0.1.0_linux_amd64.zip\n' "$want_b" > "$tmp/gh/o/b/releases/download/v0.1.0/checksums.txt"
CLIPROXY_GITHUB="file://$tmp/gh" bash "$tmp/cliproxy/tools/sync-checksums.sh" >/dev/null
[ "$(grep -c "^            - $want_a$" "$tmp/cliproxy/deployment.yaml")" = 1 ]
[ "$(grep -c "^            - ${want_b,,}$" "$tmp/cliproxy/deployment.yaml")" = 1 ]
grep -qx '            - "1.2.0"' "$tmp/cliproxy/deployment.yaml"
sed -i 's/            - o\/b/            - not a repo/' "$tmp/cliproxy/deployment.yaml"
if CLIPROXY_GITHUB="file://$tmp/gh" bash "$tmp/cliproxy/tools/sync-checksums.sh" >/dev/null 2>&1; then
  echo 'accepted a fetch-plugin.sh initContainer it could not parse'; exit 1
fi
echo 'sync-checksums ok'
