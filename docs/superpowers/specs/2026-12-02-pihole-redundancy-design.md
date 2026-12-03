# Pi-hole redundancy design

## Why

LAN DNS is one Pi-hole LXC (CT 1030, `192.168.10.30`) on evanthoulaki, with Unbound inside it as the upstream. Proxmox node auto-updates (`2026-12-02-proxmox-auto-update-design.md`) reboot every node, evanthoulaki included, so DNS would go down for 5 to 10 minutes. Spyros wants one Pi-hole on each of the four Proxmox nodes, so DNS keeps working while any node, or up to three, is down.

## Goals

- Four Pi-holes, one per node: evanthoulaki (existing CT 1030), takaros, shypowder, patroklos.
- `192.168.10.30` keeps answering DNS as long as one Pi-hole is healthy. Nothing that uses `.30` for DNS changes.
- All four answer the same: same LAN records, same blocklists, groups and clients, same Unbound setup.
- A failed sync reaches Spyros.

## Non-goals

- Merged query logs or statistics. Each Pi-hole keeps its own.
- Pi-hole DHCP. It stays off.
- Updating Pi-hole itself on a schedule.
- Changing the `1.1.1.1` fallback on the nodes or the router's DHCP settings.

## Anti-goals

- A sync that overwrites a replica's own network or interface settings and breaks it.
- A change in the Pi-hole UI that silently disappears.
- `appliances-offline` getting lost on a replica, which would let the appliances reach their vendor clouds, or a `.*` deny rule reaching the Default group, which would block DNS for the whole LAN.

## Constraints and facts

- CT 1030: Debian 13, unprivileged, 1 core, 512 MB, `local-raid`, tags `adblock;community-script`. Pi-hole Core v6.4.2, Web v6.5, FTL v6.6.2. Unbound listens on `127.0.0.1#5335` and is Pi-hole's only upstream.
- Live `/etc/unbound/unbound.conf.d/` on CT 1030 has `pi-hole.conf`, `vm-epaflix.conf`, `no-aaaa-leak.conf`, `disable-ipv6.conf` and `remote-control.conf`. Git tracks only the `local-zone` lines of `no-aaaa-leak.conf`.
- Git tracks `dnsmasq.d/*.conf`. The README says LAN records belong there, not in the Pi-hole API.
- CT 1030 `pihole.toml` on 2026-12-02: `dns.rateLimit.count` 1000, `dns.revServers` empty, `dns.domain` `lan`, `dns.listeningMode` `LOCAL`, `dns.hosts` and `misc.dnsmasq_lines` empty, upstream `127.0.0.1#5335`. `pihole.toml` also holds the web password hash, so the whole file cannot go into this public repo.
- The latest Pi-hole releases on 2026-12-02 were Core v6.6, Web v6.6.1 and FTL v6.9. The installer and community script install the latest release only.
- CT 1030 is in the 03:00 vzdump job.
- kube-prometheus-stack and blackbox exporter run in `2-k3s/10.observability`, with Alertmanager routing to Discord.
- `192.168.10.32` to `.39` did not answer ping or ARP on 2026-12-02 and appear in no repo file or guest config.
- The Archer AX90 is the LAN DHCP server. On 2026-12-02 its pool was `192.168.10.200` to `.249`, it had no reservations or leases in `.30` to `.39`, and it gave `192.168.10.30` as both primary and secondary DNS.
- These use `.30` for something other than DNS, and pin its SSH host key:
  - `pihole.epaflix.lan` in `30-epaflix-lan.conf`, which generates the `pihole` SSH alias in `homelab-ssh.conf`;
  - the aaaa-tripwire CronJob, `2-k3s/maintenance/`;
  - homelable sync, `2-k3s/40.homelable/` (known hosts and network policy);
  - gh-runner, `2-k3s/22.gh-runner/deployment.yaml` (`ssh-keyscan`);
  - `2-k3s/13.t3code/one/files/` (SSH config and its test);
  - `.github/workflows/dns-tripwire.yml`, which SSHes to `.30` on every push to `1-proxmox/pihole/**`;
  - `images/homelab-sync/test_homelable.py`.

  Once `.30` floats between four CTs with different host keys, SSH to `.30` breaks.
- These use `.30` for DNS and keep working unchanged: CoreDNS forward, Tailscale `dns.json`, Proxmox and k3s node resolvers, TrueNAS.

## Approaches

- **O5 (chosen): one shared address.** keepalived on all four CTs moves `.30` to a healthy Pi-hole. Every CT also has its own fixed IP.
- O4: four separate addresses given to clients. Rejected. Many clients use only the first two or three servers, and every place with `.30` would need the new addresses.
- Sync: **nebula-sync (chosen)**, a maintained tool that copies Pi-hole v6 settings through the API. Selective sync, not a full Teleporter restore, because a full restore also copies each Pi-hole's own settings.

## Design (decided)

1. **Addresses.** Every CT gets its own IP. CT 1030 moves from `.30` to `.32`. New CTs get `.33` (takaros), `.34` (shypowder) and `.35` (patroklos). `.30` becomes the shared keepalived address. *My call: these IPs, outside the Archer's DHCP pool.*
2. **New CTs.** Built like CT 1030: Debian 13, unprivileged, 512 MB, `onboot: 1`, on each node's local storage. All four run the same Pi-hole and Unbound versions. CT 1030 is upgraded to the current release first, with `pihole -up`, as its own approved live step, and the new CTs install the same release. Pi-hole upgrades after that are manual and cover all four on the same day, replicas first. *My call: upgrade rather than pin, because the installer cannot pin and mismatched versions can break nebula-sync's import.*
3. **keepalived.** Runs in every CT and holds `.30` on the healthiest one. A health check takes a CT out of the running when `dig @127.0.0.1` fails. CT 1030 has the highest priority so `.30` normally stays where it is today. Peers use unicast VRRP. The config for each CT lives in git.
4. **Git files (S1).** Git tracks the full Unbound files listed above, `dnsmasq.d/`, and a list of the `pihole.toml` keys that must match, such as upstreams, rate limit, domain and listening mode, applied with `pihole-FTL --config <key> <value>`. Pi-hole settings outside groups, lists and clients change only through git, never in the UI. The README says so. *My call: this follows the README rule that LAN records live in git, not the Pi-hole API.* A script in `1-proxmox/pihole/` copies them to all four CTs and restarts `pihole-FTL` and Unbound on one CT at a time, checking DNS before moving to the next. Run by hand after a merge, as today.
5. **UI settings (S2).** nebula-sync, primary CT 1030 at `.32`, replicas `.33`, `.34`, `.35`. It syncs groups, ad lists, ad lists by group, domain lists, domain lists by group, clients and clients by group. No config sections. It runs every hour without gravity; each Pi-hole's weekly gravity run fetches newly synced ad lists. UI changes happen only on the primary at `.32`. The README says so and why.
6. **Where nebula-sync runs.** An hourly k3s CronJob in `2-k3s/maintenance`, run once per Job without nebula-sync's own `CRON`. Pi-hole API passwords go in a Secret created by hand from vault, like `aaaa-tripwire-ssh`, because CI builds the maintenance overlay without SOPS. If k3s is down, syncing pauses and the Pi-holes keep their last copy.
7. **Failed syncs.** A failed nebula-sync Job fires an Alertmanager alert, the same way `aaaa-tripwire` does, so failures reach Discord without a webhook secret. *Decided while planning: a CronJob instead of a Deployment so the existing job-failed alert pattern applies.*
8. **SSH and admin users of `.30`** move to the primary's IP `.32`: the `pihole.epaflix.lan` record (and so the SSH alias), aaaa-tripwire, homelable, gh-runner, and the t3code SSH files. `appliances-offline.sh` runs on the primary only.
9. **Cutover order.** Build and sync the three new CTs on their own IPs first and check that they answer the same as CT 1030. Then, in one short window, move CT 1030 to `.32`, start keepalived everywhere and check `.30`. Installing and the cutover are live changes that Spyros approves separately.
10. **Order against auto-updates.** This goes live before the Proxmox auto-update timers are enabled.
11. **Health alerts.** blackbox exporter gets a DNS module that probes `.30`, `.32`, `.33`, `.34` and `.35` for a LAN record and a public name. An alert fires when any one fails for 15 minutes, which is longer than a node reboot in the auto-update rotation. A `.30` move on its own is not alerted. *My call: it reuses the existing Prometheus to Discord path, so a dropped replica cannot go unnoticed.*
12. **Full members of the inventory.** The three new CTs are treated like CT 1030: `# ssh-user=` lines in `30-epaflix-lan.conf` so `gen-homelab-ssh.py` creates their SSH aliases, homelable entries (known hosts, network policy, CronJob host list, homelab-scan), drift checks in aaaa-tripwire and dns-tripwire against all four, and the 03:00 vzdump job. The copy script in step 4 reaches the CTs through those SSH aliases. Spyros chose this so a drifted replica is caught before it holds `.30`.

## Left to the builder

- CT IDs, hostnames and the keepalived health-check details (interval, weights, preempt).
- How to build the new CTs (community script or by hand), as long as the versions match CT 1030.
- A test plan that proves `.30` survives stopping any one CT and any one node, and that a nebula-sync run on a replica that does not hold `.30` never links the `appliances-offline` `.*` rule to the Default group.
