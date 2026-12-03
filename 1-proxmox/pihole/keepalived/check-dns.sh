#!/bin/sh
# keepalived health check. FTL must answer a LAN name, and Unbound, FTL's only upstream,
# must answer its local vm.epaflix.com zone, which needs no internet.
[ "$(dig +short +time=1 +tries=1 @127.0.0.1 takaros.epaflix.lan)" = 192.168.10.10 ] &&
    dig +time=1 +tries=1 -p 5335 @127.0.0.1 vm.epaflix.com | grep -q 'status: NXDOMAIN'
