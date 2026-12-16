# Homelable

Homelable is the homelab index: a drawn network and rack canvas with live up/down checks, Markdown pages, and a network scanner. It replaced RackPeek in 2026-11. Design: [docs/superpowers/specs/2026-11-24-homelable-design.md](../../docs/superpowers/specs/2026-11-24-homelable-design.md).

At https://homelable.epaflix.com, sign in through Authentik as a member of `authentik Admins`. The site is on Traefik's internal entrypoint only (LAN and Tailscale). Login is OpenID only (`AUTH_MODE=oidc`): Homelable turns its local login off, and it has no group check of its own, so the policy binding on Authentik application `homelable` is the only gate. The provider and application live in `2-k3s/07.authentik-deployment/authentik-iac-blueprint.enc.yaml`; the client id and secret exist there and in `secrets.enc.yaml`, so change them in both in the same commit.

## Pod

One pod with two containers. `backend` is the API on 8000 and runs as root, as the upstream image requires, with only `NET_RAW` added for ping and nmap SYN scans. `frontend` is nginx on 80 and proxies `/api` to `127.0.0.1:8000`. Both have a read-only root; nginx writes only to emptyDirs. The Service exposes port 80 only.

The pod sits on the normal pod network, so scans see hosts and open ports on `192.168.10.0/24` but no MAC addresses or mDNS names. The egress policy allows DNS, Traefik (Authentik and `git-internal.epaflix.com`) and the two homelab subnets, nothing else.

## Data

SQLite and uploads are on PVC `homelable-data-pithari` at `/app/data`. On a version change the backend copies the database to `homelab.db.back-<version>` once. Renovate opens Homelable updates for review only, because an upgrade migrates the database one way.

Settings saved in the UI go to `/app/data/scan_config.json` and would override the environment. The backend command deletes that file every time the container starts, so the manifests stay the source of truth. Change settings here, not in the UI.

## Keys

Secret `homelable-secrets` holds `SECRET_KEY`, `MCP_SERVICE_KEY`, the OIDC client and `GIT_SYNC_TOKEN`. `MCP_SERVICE_KEY` opens every API endpoint and never expires. Middleware `strip-service-key` removes the `X-MCP-Service-Key` header from every request through Traefik, so the key only works inside the cluster. `LIVEVIEW_KEY`, `DOCS_VIEW_KEY` and `HOMEPAGE_API_KEY` stay unset on purpose: any value turns on pages that need no login.

Scripts call `http://homelable.homelable.svc` with `X-MCP-Service-Key`. The ingress policy admits only Traefik and pods labelled `app: homelab-sync`. The homelab agent uses `kubectl -n homelable port-forward svc/homelable 8080:80` and reads the key inside the command that sends it.

## Git history

`GIT_SYNC_*` pushes documents and diagrams, including node notes and properties, to the private Forgejo repo `homelab-bot/homelable-config` over `https://git-internal.epaflix.com`, when someone presses Sync or the nightly sync calls it. The token is the bot's `write:repository` token. Homelable runs `git ls-remote` before its first push, and Forgejo answers 404 for a repo that does not exist, so the repo was created empty beforehand with the bot's `write:user` token (`POST /api/v1/user/repos`, `private: true`).

## Homelab index

The nightly sync owns the design `Homelab index` and rewrites it every night. Do not rename it: the next run would create a new `Homelab index` and move the synced nodes into it. Draw your own maps on other designs. The UI saves a whole design at once, so a tab opened on `Homelab index` before the 03:30 sync and saved after it deletes the nodes that run added; the next run puts them back.

## Nightly sync

CronJob `homelab-sync` runs at 03:30 Europe/Athens. It reads the Kubernetes API (never Secrets), runs the read-only scanner on every allowlisted host over SSH (`images/homelab-sync/homelab-scan.md` in the private `homelab/homelab-sync` repo), and clones this repo and the private `homelab/homelab-infra` (read-only account `reader-homelab-infra`, token in Secret `homelab-sync-infra`) for Git status. Then it:

1. commits the masked host files, package lists and ConfigMaps to Forgejo `homelab-bot/homelab-live`, after gitleaks drops anything it flags;
2. reads `Homelab index` again and saves it with every host, Proxmox host, guest, Argo app and namespace as a node;
3. writes each Argo app's workloads (and TrueNAS's apps) to that node's page, only when the text changed and the page is still titled `<node> workloads`. A page whose last workload is gone keeps its last list;
4. presses Git sync, so `homelab-bot/homelable-config` gets the night's state.

Sync nodes carry properties `managed-by: homelab-sync` and `index-name`. Their notes, position, size, colours, icon, edges and any property you add are carried over; their name, type, IP, ping check and the properties the sync sets come from the sync. Nodes without that property are sent back unchanged. A node that a successful source no longer reports gets property `gone-since: <date>` and stays until a person deletes it. If a source fails, its nodes keep their last facts, its pages are not rewritten, and the Job exits 1, which fires `KubeJobFailedLastRun`. If Homelable cannot be read, nothing is saved.

The sync draws two kinds of line: each physical host to its Proxmox node (type `virtual`), and each k3s node VM to `k3s/epaflix` (type `cluster`). It redraws them every night and keeps their colour, shape and bends. Lines you draw yourself are kept as they are. Router, switch and cable links are not known to the sync; draw them by hand.

Switches and cables come from SNMP. `SNMP_TARGETS` in `homelab-sync-cronjob.yaml` lists each switch as `name=version@ip`: the Dell PowerConnect 8024F (10G) is read with SNMPv3 user `homelab-sync` (SHA, DES, read-only group `homelab-ro` on view `Default`), the Netgear GS724Tv3 `epaflix-switch-100` (1G) with a random read-only v2c community limited to `192.168.10.0/24`. The factory `public` and `private` communities on the Netgear were deleted on 2026-11-29. Credentials are in `homelab-sync-secrets` (`SNMP_DELL_*`, `SNMP_NETGEAR_COMMUNITY`).

Each night the sync reads every switch's MAC table (Q-BRIDGE-MIB) and LLDP neighbours. A port with another switch behind it (LLDP chassis of a configured switch) is an uplink. On the other ports, a MAC that belongs to a Proxmox host's physical NIC (from the scan's `ip -j addr`) becomes a line `hw/<host>` → `sw/<switch>` labelled `<nic> ↔ <port>`, and the gateway's MAC (the scanner's `gateway` probe) becomes `router/<ip>` → `sw/<switch>`. Switch-to-switch lines come from LLDP. Each switch node keeps its chassis id, so a switch that cannot be read keeps its lines and the others still know which of their ports face it. Management cards are drawn too: the scanner reads the iLO or iDRAC MAC and IP with `ipmitool lan print` on hosts with `/dev/ipmi0`, and the line is labelled `iLO ↔ g1` or `iDRAC ↔ g6`. A switch's own management port shows as `mgmt ↔ <port>`: a switch owns the MACs in `ifPhysAddress`, its chassis MAC and the next one, because the Dell's out-of-band port (`…:c4`, chassis + 1) is not in IF-MIB. If `ipmitool` fails on a host, that host keeps its last management line. BMCs go quiet and age out of the switch tables after 300 s, so before reading the switches the sync opens one TCP connection to each BMC on 443, which makes the switches learn its MAC again; the NetworkPolicy allows that to `192.168.10.2-4` only. A NIC whose MAC is still missing from every switch's table loses its line until it is seen again.

Apps sit inside the `k3s/epaflix` box (Proxmox-type container, icon `brand:k3s`, 8 per row). An app that was placed outside is moved into the box once; after that its position inside the box is kept.

To add a switch: give it read-only SNMP, add it to `SNMP_TARGETS`, its credentials to the CronJob env and its address to the UDP 161 rule in `homelab-sync-network-policy.yaml`.

Hosts and guests with a known address (the `HOSTS` list, or a static `ip=` in the Proxmox guest config) get a ping check. Guests on DHCP get none. Guests sit inside their Proxmox host's box.

Notes came over from RackPeek, which Homelable replaced, on the first run (2026-11-28).

The scan key is Secret `homelab-scan-key` (type `kubernetes.io/ssh-auth`); its public half is `homelab-scan-key.pub`. Host keys are pinned in ConfigMap `homelab-known-hosts`. The ServiceAccount reads through ClusterRole `homelab-sync-reader`, bound per namespace in `homelab-sync-rbac.yaml`; a namespace without a binding is not indexed. `t3code-work` and `mcp-hub-work` are never bound and are skipped in code. `jumpbox` is not scanned: its login user has no sudo. It still appears as a guest from Proxmox.

Run it now:

```sh
kubectl -n homelable create job --from=cronjob/homelab-sync homelab-sync-manual
kubectl -n homelable logs -f job/homelab-sync-manual
```

## Notes and rescans

Each node's notes say what it is, why it is set up that way and how it updates. The homelab agent writes them, and people can edit them in the UI. Workload notes go in the app's notes. Do not edit the workload pages; the next run overwrites them.

The image is built and node-tested by the release runner from the private `homelab/homelab-sync` repo (`29.t3-build/README.md`, Release runner), pinned by digest in `kustomization.yaml` and pulled with the read-only Secret `homelab-sync-registry-pull`. Renovate proposes each new `latest` and merges it after checks. To roll back, pin the previous digest by pull request and set `enabled: false` for `git.epaflix.com/homelab/homelab-sync` in `.github/renovate.json` until the fix is released.

To change a node's notes from a script, `PATCH /api/v1/nodes/<id>` with `{"notes": "..."}`.

To scan a new host: copy `images/homelab-sync/homelab_scan.py` from the released `homelab/homelab-sync` commit to `/usr/local/sbin/homelab-scan`, add the scan key line from `homelab-scan.md` there for the host's SSH user, add its host key to `homelab-known-hosts.yaml`, its address to `homelab-sync-network-policy.yaml` and its entry to `HOSTS` in `homelab-sync-cronjob.yaml`.
