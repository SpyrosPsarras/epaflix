#!/usr/bin/env bash
# Offline checks for check-dns.sh with a stub dig.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
cat >"$work/dig" <<'STUB'
#!/usr/bin/env bash
case " $* " in
  *" -p 5335 @127.0.0.1 vm.epaflix.com "*) printf '%s\n' "$UNBOUND"; exit "${UNBOUND_EXIT:-0}" ;;
  *" @127.0.0.1 takaros.epaflix.lan "*) printf '%s' "$ANSWER"; exit "${DIG_EXIT:-0}" ;;
  *" @127.0.0.1 hc-"*".epaflix.com "*) echo "$*" >>"$WORK/public-names"; printf '%s' "$PUBLIC"; exit 0 ;;
  *) exit 9 ;;
esac
STUB
chmod +x "$work/dig"
nx=';; ->>HEADER<<- opcode: QUERY, status: NXDOMAIN, id: 1'
check() {
    PATH="$work:$PATH" ANSWER="$1" DIG_EXIT="${2:-0}" UNBOUND="${3-$nx}" UNBOUND_EXIT="${4:-0}" \
        bash "$dir/check-dns.sh"
}

check $'192.168.10.10\n' || fail "ok: the right answer must pass"
check '' && fail "servfail: an empty answer must fail"
check $'1.2.3.4\n' && fail "wrong_answer: another address must fail"
check '' 9 && fail "timeout: a dig error must fail"
check $'192.168.10.10\n192.168.10.11\n' && fail "extra answers must fail"
check $'192.168.10.10\n' 0 ';; communications error to 127.0.0.1#5335: connection refused' 9 \
    && fail "unbound_down: FTL answering while Unbound is down must fail"
check $'192.168.10.10\n' 0 ';; ->>HEADER<<- opcode: QUERY, status: SERVFAIL, id: 1' \
    && fail "unbound_servfail: Unbound must answer its local zone"
public() { PATH="$work:$PATH" WORK="$work" PUBLIC="$1" bash "$dir/check-dns.sh" public; }
public $'104.16.133.229\n104.16.132.229\n' || fail "public_ok: a public answer must pass"
public '' && fail "public_servfail: no public answer must fail"
public $'0.0.0.0\n' && fail "public_blocked: a block answer must fail"
public $'104.16.133.229\n' 2>/dev/null; PATH="$work:$PATH" PUBLIC='' ANSWER=$'192.168.10.10\n' UNBOUND="$nx" bash "$dir/check-dns.sh" \
    || fail "lan_mode_ignores_public: the default check must not need the internet"
: >"$work/public-names"; public $'104.21.59.155\n'; sleep 1.1; public $'104.21.59.155\n'
[[ $(sort -u "$work/public-names" | wc -l) == 2 ]] || fail "public_uncached: each public check must ask a new name"
echo "check-dns.test.sh: ok"
