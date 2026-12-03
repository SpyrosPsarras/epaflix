#!/usr/bin/env bash
# Copies the git-tracked Pi-hole files and settings to each Pi-hole, one at a time.
# Stops at the first Pi-hole that does not answer DNS afterwards.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=8)
hosts=("$@")
(( ${#hosts[@]} )) || hosts=(pihole-patroklos pihole-shypowder pihole-takaros pihole)

quote() { printf "'%s'" "${1//\'/\'\\\'\'}"; }

push_one() {
    local host=$1 key value
    tar -C "$here/dnsmasq.d" -cf - --exclude README.md . \
        | "${SSH[@]}" "$host" 'tar -C /etc/dnsmasq.d --no-same-owner -xf -' || return 1
    tar -C "$here/unbound.conf.d" -cf - . \
        | "${SSH[@]}" "$host" 'tar -C /etc/unbound/unbound.conf.d --no-same-owner -xf -' || return 1
    tar -C "$here/keepalived" -cf - "$host.conf" check-dns.sh \
        | "${SSH[@]}" "$host" "d=\$(mktemp -d) && tar -C \$d -xf - &&
            { [ -x /usr/local/sbin/pihole-check-dns ] || install -m 0755 \$d/check-dns.sh /usr/local/sbin/pihole-check-dns; } && keepalived -t -f \$d/$host.conf && install -m 0755 \$d/check-dns.sh /usr/local/sbin/pihole-check-dns && install -D -m 0644 \$d/$host.conf /etc/keepalived/keepalived.conf && rm -r \$d" || return 1
    while read -r key value; do
        [[ -z $key || $key == \#* ]] && continue
        "${SSH[@]}" "$host" "pihole-FTL --config $key $(quote "$value")" </dev/null >/dev/null || return 1
    done <"$here/pihole-config.txt"
    "${SSH[@]}" "$host" 'unbound-checkconf >/dev/null && systemctl restart unbound pihole-FTL' || return 1
    "${SSH[@]}" "$host" 'for i in 1 2 3 4 5 6 7 8 9 10; do
        /usr/local/sbin/pihole-check-dns && /usr/local/sbin/pihole-check-dns public && exit 0
        sleep 1
    done; exit 1' </dev/null || return 1
    "${SSH[@]}" "$host" 'keepalived -t -f /etc/keepalived/keepalived.conf &&
        { ! systemctl is-active --quiet keepalived || systemctl reload keepalived; }' </dev/null || return 1
    local extra
    extra=$(comm -23 <("${SSH[@]}" "$host" 'ls /etc/dnsmasq.d' | sort) \
        <( (cd "$here/dnsmasq.d" && ls; echo README) | sort))
    [[ -z $extra ]] || echo "push.sh: warning: $host has files not in git: $(echo $extra)"
}

for host in "${hosts[@]}"; do
    if ! push_one "$host"; then
        echo "push.sh: $host failed; stopped before the next Pi-hole" >&2
        exit 1
    fi
    echo "push.sh: $host ok"
done
