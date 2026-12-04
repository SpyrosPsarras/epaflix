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
cat >"$work/bin/dig" <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"$WORK/dig.args"
case "$(cat "$WORK/dig.mode" 2>/dev/null) $*" in
  "timeout "*"a.epaflix.com @192.168.10.35")
    echo ';; communications error to 192.168.10.35#53: timed out'; echo ';; no servers could be reached'; exit 9 ;;
  "warning "*"a.epaflix.com @192.168.10.35") echo ';; Warning: query response not set' ;;
  "leak "*"a.epaflix.com @192.168.10.35") echo '2001:db8::1' ;;
  "down "*"@192.168.10.35") echo ';; no servers could be reached'; exit 9 ;;
  "public "*"@1.1.1.1") echo ';; no servers could be reached'; exit 9 ;;
esac
exit 0
STUB
printf '#!/bin/sh\nexit 0\n' >"$work/bin/ip"
chmod +x "$work/bin/"*

piholes='192.168.10.32 192.168.10.33 192.168.10.34 192.168.10.35'
records=$'address=/a.epaflix.com/192.168.10.5\naddress=/b.epaflix.com/192.168.10.6'
guards=$'a.epaflix.com\nb.epaflix.com'
reset() { rm -f "$work/dig.mode" "$work/dig.args"; for p in $piholes; do echo "$records" >"$work/$p.records"; echo "$guards" >"$work/$p.guards"; done; }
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

# dns_timeout: a Pi-hole that does not answer is reported as no reply, not as an AAAA leak
reset
echo timeout >"$work/dig.mode"
run && fail "dns_timeout: a Pi-hole with no DNS reply must fail"
grep -q '^FAIL  dns/a.epaflix.com@192.168.10.35 .*no DNS reply in 3 tries' "$work/out" || fail "dns_timeout: no FAIL dns line"
grep -q '^FAIL  aaaa/' "$work/out" && fail "dns_timeout: a timeout was reported as an AAAA answer"
grep -q -- '+tries=3' "$work/dig.args" || fail "dns_timeout: dig is not asked to retry"

# dns_warning: dig comment lines are not AAAA answers
reset
echo warning >"$work/dig.mode"
run || fail "dns_warning: a ';;' comment line must not count as an answer: $(grep FAIL "$work/out")"

# pihole_down: a Pi-hole that stops answering is reported once and not queried for every name
reset
echo down >"$work/dig.mode"
run && fail "pihole_down: a silent Pi-hole must fail"
[[ $(grep -c '@192.168.10.35$' "$work/dig.args") == 1 ]] || fail "pihole_down: the silent Pi-hole was queried more than once"
[[ $(grep -c '^FAIL  dns/' "$work/out") == 1 ]] || fail "pihole_down: expected one FAIL dns line"

# public_down: 1.1.1.1 that stops answering is queried once, and local-zone guards still pass
reset
echo public >"$work/dig.mode"
run || fail "public_down: guarded names must pass without 1.1.1.1: $(grep FAIL "$work/out")"
[[ $(grep -c '@1.1.1.1$' "$work/dig.args") == 1 ]] || fail "public_down: 1.1.1.1 was queried more than once"

# public_down_unguarded: without a local-zone, a silent 1.1.1.1 never turns into a PASS
reset
echo public >"$work/dig.mode"
for p in $piholes; do : >"$work/$p.guards"; done
run && fail "public_down_unguarded: unguarded names must fail when 1.1.1.1 cannot be checked"
grep -q '^PASS  aaaa/' "$work/out" && fail "public_down_unguarded: an unguarded name passed: $(grep '^PASS  aaaa/' "$work/out")"
grep -q '^FAIL  guard/a.epaflix.com@192.168.10.32 .*1.1.1.1 gave no reply' "$work/out" || fail "public_down_unguarded: no FAIL guard line for the first name"

# leak: a real AAAA answer still fails
reset
echo leak >"$work/dig.mode"
run && fail "leak: an AAAA answer must fail"
grep -q '^FAIL  aaaa/a.epaflix.com@192.168.10.35 .*2001:db8::1' "$work/out" || fail "leak: no FAIL aaaa line"

echo "aaaa-tripwire.test.sh: ok"
