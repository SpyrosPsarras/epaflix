Git holds every Pi-hole's host files:

- `dnsmasq.d/` for `/etc/dnsmasq.d/`, the LAN records;
- `unbound.conf.d/` for `/etc/unbound/unbound.conf.d/`, the Unbound setup and the `no-aaaa-leak.conf` local-zones;
- `pihole-config.txt` for the `pihole.toml` settings that must be the same everywhere.

Apply them after a merge with `bash 1-proxmox/pihole/push.sh`. It copies the files to each Pi-hole, applies the settings with `pihole-FTL --config`, restarts Unbound and `pihole-FTL`, and checks that `takaros.epaflix.lan` resolves. It goes one Pi-hole at a time, replicas first, and stops at the first one that fails, so the others keep answering. Name SSH aliases to push to only some, for example `push.sh pihole-takaros`. `bash 1-proxmox/pihole/push.test.sh` checks it offline.

Change those settings only here, never in the Pi-hole UI. Change blocklists, groups, allow and deny rules and clients only in the UI of the primary, `https://192.168.10.32/admin`. Upgrade Pi-hole by hand on all four the same day, replicas first.

Every fixed IP in an `address=` line also needs a reverse record in `dnsmasq.d/16-ptr.conf`, because `address=` answers forward lookups only. Without the PTR, systemd-resolved clients wait about 7.5 s on mDNS for each reverse lookup. Use one of the IP's own names, the `.epaflix.lan` one when there are several. `python3 1-proxmox/pihole/ptr.test.py` fails when an IP has no PTR.

`pihole reloaddns` only flushes the cache: dnsmasq reads `address=` lines at startup, not on reload. `pihole restartdns` on v6.4.2 fails silently (`utils.sh: FTL_PID_FILE: readonly variable`). Check that it took with `ps -o lstart= -C pihole-FTL` and `dig +short @127.0.0.1 <name>`.

## Shared address

Four Pi-holes answer DNS, one per Proxmox node: `pihole` (CT 1030, `192.168.10.32`, the primary), `pihole-takaros` (CT 1033, `.33`), `pihole-shypowder` (CT 1034, `.34`) and `pihole-patroklos` (CT 1035, `.35`). Clients use `192.168.10.30`, which keepalived holds on the healthy Pi-hole with the highest priority, in that order. `keepalived/<alias>.conf` is each CT's `/etc/keepalived/keepalived.conf`. The peers talk unicast VRRP. `keepalived/check-dns.sh`, installed as `/usr/local/sbin/pihole-check-dns`, takes a Pi-hole out when FTL stops answering `takaros.epaflix.lan` or Unbound stops answering its local `vm.epaflix.com` zone. `check-dns.sh public` lowers a Pi-hole's priority by 50 when it cannot resolve `cloudflare.com`, so `.30` moves away from a Pi-hole with a broken upstream but stays put when the internet is down for all four. `push.sh` installs both and reloads keepalived when it runs. Keep keepalived disabled on a new CT until it joins (`systemctl disable --now keepalived` right after installing it), or it takes `.30` at its next boot. `bash 1-proxmox/pihole/keepalived/check-dns.test.sh` checks the health check offline.

### Build a Pi-hole CT

The replicas were built on 2026-12-03 from `debian-13-standard_13.6-1_amd64.tar.zst`, on the node's local storage (`local-raid` on takaros, `local-zfs` on shypowder and patroklos):

```sh
pct create <vmid> local:vztmpl/debian-13-standard_13.6-1_amd64.tar.zst \
  --hostname pihole-<node>.epaflix.com --cores 1 --memory 512 --swap 512 --rootfs <storage>:4 \
  --net0 name=eth0,bridge=vmbr0,gw=192.168.10.1,ip=192.168.10.<vmid-1000>/24,ip6=auto,type=veth \
  --unprivileged 1 --features nesting=1,keyctl=1 --onboot 1 --ostype debian \
  --timezone host --tags adblock --ssh-public-keys <copy of CT 1030's /root/.ssh/authorized_keys> --start 1
```

Inside the CT, as root:

1. `systemctl mask keepalived`, then `apt-get install curl bind9-dnsutils unbound keepalived python3`, then `systemctl unmask keepalived && systemctl disable keepalived`.
2. Write `/etc/pihole/pihole.toml` with `[dns]` `upstreams = ["127.0.0.1#5335"]`, `interface = "eth0"`, `listeningMode = "LOCAL"`, then run the Pi-hole installer with `PIHOLE_SKIP_OS_CHECK=true bash install.sh --unattended`.
3. Rename `/etc/unbound/unbound.conf.d/root-auto-trust-anchor-file.conf` to `root-auto-trust-anchor-file.conf.disabled`. CT 1030 runs Unbound without DNSSEC validation, and the replicas must answer the same.
4. Install `1-proxmox/homelab-scan/homelab-scan.py` as `/usr/local/sbin/homelab-scan`, mode 0755.
5. Set the web password from vault item `pihole - web admin` with `pihole-FTL --config webserver.api.password`.
6. Run `push.sh <alias>`, add the CT to the 03:00 vzdump job, and add its host key to `2-k3s/40.homelable/homelab-known-hosts.yaml`.

SSH and admin access use each CT's own address, never `.30`, because `.30` moves between CTs with different host keys.

The hourly CronJob `kube-system/nebula-sync` (`2-k3s/maintenance/nebula-sync-cronjob.yaml`) copies groups, ad lists, domain lists and clients from the primary to the replicas. A change made on a replica is overwritten within the hour. A newly added ad list is downloaded on the replicas by their weekly gravity run; run `pihole -g` on each replica to apply it sooner. A failed run raises `KubeJobFailedLastRun`; read `kubectl -n kube-system logs job/<job>`. All four Pi-holes use the web password in vault item `pihole - web admin`; the CronJob file shows how to recreate its Secret.

Add a name's `local-zone` in `unbound.conf.d/no-aaaa-leak.conf` together with its dnsmasq line: a static zone without the dnsmasq `address=` answers NXDOMAIN for A as well.

Keep LAN records in `dnsmasq.d/`, not in the Pi-hole API (`dns.hosts`, `misc.dnsmasq_lines` in `/etc/pihole/pihole.toml`): API entries are not in git, and a `dns.hosts` record silently overrides a tracked `address=` line.

## Appliances without cloud

`appliances-offline.sh` gives the Samsung dryer (`192.168.10.204`), the Samsung washer (`192.168.10.219`), the Bosch dishwasher (`192.168.10.210`) and the Samsung air conditioner (`192.168.10.221`) no DNS answers at all, so they cannot reach SmartThings or Home Connect. Home Assistant controls them over the LAN by IP (`2-k3s/36.home-assistant/README.md`). The script creates group `appliances-offline` with one regex deny rule `.*` and moves the four clients from Default into it, so no allowlist entry of another group lets a lookup through. Pi-hole's database attaches every new rule to the Default group first, and `.*` there would block DNS for the whole network, so everything runs in one transaction with `.bail on` and guard checks before `COMMIT`: the rule must be linked only to the appliance group, the group must hold exactly the four appliances, no `.*` rule the script does not own may exist, and no allowlist entry may be in the appliance group. If a check fails, nothing is written and Pi-hole is not reloaded.

Run it on the CT as root: `sh appliances-offline.sh` to block, `sh appliances-offline.sh off` to disable the group and put them back in Default, for example for a firmware update. Losses while blocked: the SmartThings and Home Connect apps no longer reach them, the Samsung energy totals stop counting, and the appliance clocks drift. This blocks names, not addresses: a device that connects by hard-coded IP is not stopped. The TV is not in the group.
