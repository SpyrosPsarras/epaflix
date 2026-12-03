#!/usr/bin/env bash
# Offline checks for push.sh with a stub ssh. No Pi-hole is touched.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

mkdir "$work/bin"
cat >"$work/bin/ssh" <<'STUB'
#!/usr/bin/env bash
while [[ $1 == -o ]]; do shift 2; done
host=$1; shift
echo "$host ${*//$'\n'/ }" >>"$WORK/calls"
case $* in
  *'tar -C /etc/dnsmasq.d'*) tar -tf - | sed "s#^#$host dnsmasq #" >>"$WORK/files" ;;
  *'tar -C /etc/unbound/unbound.conf.d'*) tar -tf - | sed "s#^#$host unbound #" >>"$WORK/files" ;;
  *'/etc/keepalived/keepalived.conf'*) tar -tf - | sed "s#^#$host keepalived #" >>"$WORK/files" ;;
  *'ls /etc/dnsmasq.d'*) echo README; echo old-extra.conf ;;
  *pihole-check-dns*) cat >/dev/null; [[ $host != "${BROKEN:-}" ]] ;;
  *) cat >/dev/null ;;
esac
STUB
chmod +x "$work/bin/ssh"

run() { : >"$work/calls"; : >"$work/files"; WORK="$work" PATH="$work/bin:$PATH" BROKEN="${BROKEN:-}" bash "$dir/push.sh" "$@" >"$work/out" 2>&1; }
hosts_in_order() { awk '{print $1}' "$work/calls" | uniq | tr '\n' ' '; }

# default_order
run || fail "default run failed: $(cat "$work/out")"
[[ $(hosts_in_order) == 'pihole-patroklos pihole-shypowder pihole-takaros pihole ' ]] \
    || fail "default order was: $(hosts_in_order)"

# copies_and_applies
for f in "$dir"/dnsmasq.d/*.conf; do
    grep -qx "pihole dnsmasq ./$(basename "$f")" "$work/files" || fail "pihole did not get dnsmasq.d/$(basename "$f")"
done
grep -q 'dnsmasq ./README' "$work/files" && fail "README must not be pushed"
for f in "$dir"/unbound.conf.d/*.conf; do
    grep -qx "pihole unbound ./$(basename "$f")" "$work/files" || fail "pihole did not get unbound.conf.d/$(basename "$f")"
done
lines=$(grep -cv '^\s*\(#\|$\)' "$dir/pihole-config.txt")
(( lines > 0 )) || fail "pihole-config.txt has no settings"
[[ $(grep -c '^pihole pihole-FTL --config ' "$work/calls") == "$lines" ]] \
    || fail "expected $lines pihole-FTL --config calls on pihole"
grep -q "^pihole pihole-FTL --config dns.upstreams '\[\"127.0.0.1#5335\"\]'" "$work/calls" \
    || fail "dns.upstreams must reach pihole-FTL as one quoted argument"
grep -q 'old-extra.conf' "$work/out" || fail "an extra file on the Pi-hole must be reported"
for h in pihole pihole-takaros pihole-shypowder pihole-patroklos; do
    [[ $(grep "^$h keepalived " "$work/files" | sort | tr '\n' ' ') == "$h keepalived check-dns.sh $h keepalived $h.conf " ]] \
        || fail "$h must get exactly its own keepalived config and the check script"
done
grep -q '^pihole .*{ \[ -x /usr/local/sbin/pihole-check-dns \] || install -m 0755 [^ ]*/check-dns.sh /usr/local/sbin/pihole-check-dns; } && keepalived -t -f [^ ]*/pihole.conf && install -m 0755 [^ ]*/check-dns.sh /usr/local/sbin/pihole-check-dns && install -D -m 0644' "$work/calls" \
    || fail "an existing check script must only be replaced after the staged keepalived config validates"
grep -q '^pihole .*! systemctl is-active --quiet keepalived || systemctl reload keepalived' "$work/calls" \
    || fail "keepalived must be reloaded when running, and a failed reload must fail the push"
grep -q '^pihole .*pihole-check-dns public' "$work/calls" \
    || fail "the push check must include public resolution"

# stops_on_failed_check
BROKEN=pihole-shypowder run && fail "push.sh must fail when a DNS check fails"
grep -q '^pihole-takaros ' "$work/calls" && fail "pihole-takaros must not be touched after a failure"
grep -q '^pihole ' "$work/calls" && fail "pihole must not be touched after a failure"
grep -q 'pihole-shypowder' "$work/out" || fail "the failure must name the Pi-hole"

# explicit_hosts
run pihole-takaros || fail "explicit run failed"
[[ $(hosts_in_order) == 'pihole-takaros ' ]] || fail "explicit hosts were: $(hosts_in_order)"

echo "push.test.sh: ok"
