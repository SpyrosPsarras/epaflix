Git holds every Pi-hole's host files:

- `dnsmasq.d/` for `/etc/dnsmasq.d/`, the LAN records;
- `unbound.conf.d/` for `/etc/unbound/unbound.conf.d/`, the Unbound setup and the `no-aaaa-leak.conf` local-zones;
- `pihole-config.txt` for the `pihole.toml` settings that must be the same everywhere.

Apply them after a merge with `bash 1-proxmox/pihole/push.sh`. It copies the files to each Pi-hole, applies the settings with `pihole-FTL --config`, restarts Unbound and `pihole-FTL`, and checks that `takaros.epaflix.lan` resolves. It goes one Pi-hole at a time, replicas first, and stops at the first one that fails, so the others keep answering. Name SSH aliases to push to only some, for example `push.sh pihole-takaros`. `bash 1-proxmox/pihole/push.test.sh` checks it offline.

Change those settings only here, never in the Pi-hole UI. Change blocklists, groups, allow and deny rules and clients only in the UI of the primary, `https://192.168.10.32/admin`. Upgrade Pi-hole by hand on all four the same day, replicas first.

`pihole reloaddns` only flushes the cache: dnsmasq reads `address=` lines at startup, not on reload. `pihole restartdns` on v6.4.2 fails silently (`utils.sh: FTL_PID_FILE: readonly variable`). Check that it took with `ps -o lstart= -C pihole-FTL` and `dig +short @127.0.0.1 <name>`.

## Shared address

Four Pi-holes answer DNS, one per Proxmox node: `pihole` (CT 1030, `192.168.10.32`, the primary), `pihole-takaros` (CT 1033, `.33`), `pihole-shypowder` (CT 1034, `.34`) and `pihole-patroklos` (CT 1035, `.35`). Clients use `192.168.10.30`, which keepalived holds on the healthy Pi-hole with the highest priority, in that order. `keepalived/<alias>.conf` is each CT's `/etc/keepalived/keepalived.conf`. The peers talk unicast VRRP. `keepalived/check-dns.sh`, installed as `/usr/local/sbin/pihole-check-dns`, takes a Pi-hole out when FTL stops answering `takaros.epaflix.lan` or Unbound stops answering its local `vm.epaflix.com` zone. `push.sh` installs both and reloads keepalived when it runs. Keep keepalived disabled on a new CT until it joins (`systemctl disable --now keepalived` right after installing it), or it takes `.30` at its next boot. `bash 1-proxmox/pihole/keepalived/check-dns.test.sh` checks the health check offline.

SSH and admin access use each CT's own address, never `.30`, because `.30` moves between CTs with different host keys.

Add a name's `local-zone` in `unbound.conf.d/no-aaaa-leak.conf` together with its dnsmasq line: a static zone without the dnsmasq `address=` answers NXDOMAIN for A as well.

Keep LAN records in `dnsmasq.d/`, not in the Pi-hole API (`dns.hosts`, `misc.dnsmasq_lines` in `/etc/pihole/pihole.toml`): API entries are not in git, and a `dns.hosts` record silently overrides a tracked `address=` line.

## Appliances without cloud

`appliances-offline.sh` gives the Samsung dryer (`192.168.10.204`), the Samsung washer (`192.168.10.219`), the Bosch dishwasher (`192.168.10.210`) and the Samsung air conditioner (`192.168.10.221`) no DNS answers at all, so they cannot reach SmartThings or Home Connect. Home Assistant controls them over the LAN by IP (`2-k3s/36.home-assistant/README.md`). The script creates group `appliances-offline` with one regex deny rule `.*` and moves the four clients from Default into it, so no allowlist entry of another group lets a lookup through. Pi-hole's database attaches every new rule to the Default group first, and `.*` there would block DNS for the whole network, so everything runs in one transaction with `.bail on` and guard checks before `COMMIT`: the rule must be linked only to the appliance group, the group must hold exactly the four appliances, no `.*` rule the script does not own may exist, and no allowlist entry may be in the appliance group. If a check fails, nothing is written and Pi-hole is not reloaded.

Run it on the CT as root: `sh appliances-offline.sh` to block, `sh appliances-offline.sh off` to disable the group and put them back in Default, for example for a firmware update. Losses while blocked: the SmartThings and Home Connect apps no longer reach them, the Samsung energy totals stop counting, and the appliance clocks drift. This blocks names, not addresses: a device that connects by hard-coded IP is not stopped. The TV is not in the group.
