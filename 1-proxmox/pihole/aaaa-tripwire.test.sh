#!/usr/bin/env bash
# Offline checks for aaaa-tripwire.sh with stub ssh, dig and ip. No host is touched.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

mkdir "$work/bin"
cat >"$work/bin/ssh" <<'STUB'
#!/usr/bin/env bash
while [[ $1 == -* ]]; do [[ $1 == -n ]] && shift || shift 2; done
ip=${1#root@}; shift
case $* in
  *'ip -6 addr'*) echo "0 0 0" ;;
  *do-ip6*) echo no ;;
  *"grep -h '^address=/'"*) cat "$WORK/$ip.records" 2>/dev/null ;;
  *local-zone*) cat "$WORK/$ip.guards" 2>/dev/null ;;
  *) : ;;
esac
STUB
printf '#!/bin/sh\nexit 0\n' >"$work/bin/dig"
printf '#!/bin/sh\nexit 0\n' >"$work/bin/ip"
chmod +x "$work/bin/"*

piholes='192.168.10.32 192.168.10.33 192.168.10.34 192.168.10.35'
records=$'address=/a.epaflix.com/192.168.10.5\naddress=/b.epaflix.com/192.168.10.6'
guards=$'a.epaflix.com\nb.epaflix.com'
reset() { for p in $piholes; do echo "$records" >"$work/$p.records"; echo "$guards" >"$work/$p.guards"; done; }
run() { WORK="$work" PATH="$work/bin:$PATH" bash "$dir/aaaa-tripwire.sh" >"$work/out" 2>&1; }

# all_equal
reset
run || fail "all_equal: four identical Pi-holes must pass: $(tail -5 "$work/out")"
grep -q 'TRIPWIRE PASS' "$work/out" || fail "all_equal: no PASS line"
for p in $piholes; do
    grep -q "aaaa/a.epaflix.com@$p" "$work/out" || fail "all_equal: $p was not checked"
done

# drift
reset
echo 'address=/a.epaflix.com/192.168.10.5' >"$work/192.168.10.33.records"
run && fail "drift: a Pi-hole with fewer records must fail"
grep -q '^FAIL  drift/192.168.10.33' "$work/out" || fail "drift: no FAIL drift/192.168.10.33 line"

# guard_drift
reset
echo 'a.epaflix.com' >"$work/192.168.10.34.guards"
run && fail "guard_drift: a Pi-hole with fewer local-zones must fail"
grep -q '^FAIL  drift/192.168.10.34' "$work/out" || fail "guard_drift: no FAIL drift/192.168.10.34 line"

# locale_order: the same records sorted in another order are not drift
reset
printf 'address=/b.epaflix.com/192.168.10.6\naddress=/a.epaflix.com/192.168.10.5\n' >"$work/192.168.10.33.records"
printf 'b.epaflix.com\na.epaflix.com\n' >"$work/192.168.10.33.guards"
run || fail "locale_order: a different sort order must not count as drift: $(grep FAIL "$work/out")"

# unreachable
reset
rm "$work/192.168.10.35.records"
run && fail "unreachable: a Pi-hole that cannot be read must fail"
grep -q '^FAIL  records/read@192.168.10.35' "$work/out" || fail "unreachable: no records/read FAIL line"

echo "aaaa-tripwire.test.sh: ok"
