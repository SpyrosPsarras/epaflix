#!/bin/sh
# keepalived health checks.
# Default: FTL answers a LAN name, and Unbound, FTL's only upstream, answers its
# local vm.epaflix.com zone. Neither needs the internet.
# "public": FTL resolves a new name under the Cloudflare *.epaflix.com wildcard
# to a real address. A new name every run, because Unbound serves expired
# answers from its cache for up to an hour.
if [ "${1:-}" = public ]; then
    dig +short +time=2 +tries=1 @127.0.0.1 "hc-$(hostname -s)-$(date +%s%N).epaflix.com" |
        grep -Eq '^[1-9][0-9]*\.[0-9]+\.[0-9]+\.[0-9]+$'
    exit
fi
[ "$(dig +short +time=1 +tries=1 @127.0.0.1 takaros.epaflix.lan)" = 192.168.10.10 ] &&
    dig +time=1 +tries=1 -p 5335 @127.0.0.1 vm.epaflix.com | grep -q 'status: NXDOMAIN'
