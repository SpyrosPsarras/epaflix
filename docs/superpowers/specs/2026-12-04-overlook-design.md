# Overlook: one page for the whole homelab

Status: draft 4, 2026-12-04, after council rounds 1 to 3 and owner decisions.

## Why

Spyros wants one place to look for everything in epaflix. A rough overview of what is happening is enough; losing detail that other tools show is acceptable. Once the page proves itself, services it makes redundant get removed.

[Overlook](https://github.com/bnlqn/overlook) v0.8.1 (MIT) is a single read-only container. It reads the tools the homelab already runs with GET requests, plus one login POST for sources that offer no other way in (Pi-hole). It keeps no state, runs no checks and sends no alerts. It shows what is wrong, the state of four areas (Servers, Network, Storage, Apps), today's figures, the last seven days, links to every app and tool, and chores such as pending updates.

## Goals

- Every source epaflix runs that Overlook can read is read, with the least privilege its adapter allows.
- Every app and admin tool with a web page has a link with a status dot backed by an alert rule that watches only that app.
- The page is reachable on the LAN and over Tailscale, behind Authentik.
- Agents, in the T3 runtime and on the desktops, can read the page's snapshot over MCP through `mcp-hub-homelab`.

## Non-goals

- Removing any service in this change. That is decided one week after go-live (last section).
- Writing Overlook adapters or upstream feature requests.
- Changing existing alert rules, Grafana dashboards or Alertmanager routing. New per-app "is it up" rules and their probe targets are the one exception (owner decision, Q3).

## Anti-goals

- A key reaches git in plain text, a log, a process listing or chat.
- The page is reachable without Authentik from outside the cluster.
- MCP is reachable by anything but the authenticated hub gateway.
- A target's NetworkPolicy admits more than the Overlook pod on the source port.
- A credential that can change a source crosses the LAN in plain text. Pod-to-pod HTTP inside the cluster is accepted, as the servarr apps already do.

## Approaches

- **O1, chosen: k3s app under Argo CD**, `2-k3s/41.overlook`. Config in git, keys in a SOPS Secret, image updated by Renovate. Trade-off: when k3s is down the page is down too, together with Prometheus. The Watchdog dead-man ping to hc-ping covers a k3s outage.
- **O2: LXC on Proxmox with the release binary.** Survives a k3s outage but then shows only Proxmox and PBS. Config and keys sit outside Argo CD and SOPS, updates are manual.
- **Ruled out: Home Assistant add-on.** Home Assistant runs as a container in k3s, not Home Assistant OS.

## Owner decisions (2026-12-04)

- **Q2.** `Watchdog` fires on purpose and feeds the dead-man ping. Overlook cannot ignore a rule, and a silence or inhibition would break the ping. Accepted: "What's wrong" always lists Watchdog. No upstream request.
- **Q3.** Add an "is it up" alert rule for every linked app that has none, so every link has a dot.
- **Q5.** The Pi-holes get publicly trusted certificates in a separate change first. Overlook reads them over HTTPS after that.
- **Q6.** MCP is on, reached through `mcp-hub-homelab`.

## Facts the design rests on

- Overlook reads its config once at start, refuses unknown keys and duplicate source names, and stops on a `${VAR}` set nowhere. Environment variables win over `.env`. The image is scratch, runs as uid 65532, needs no writable path or capability, and serves the page and `/mcp` on one port, `:8080`.
- Per-adapter keys at v0.8.1: `link` exists on `prometheus`, `grafana`, `traefik`, `seerr` and `homeassistant`, and defaults to `url`. `paperless`, `immich` and the servarr adapters have none, so their sections link to the in-cluster address. `proxmox` has `ca` but no `server_name`; `pbs` has both; `pihole` has neither. Each adapter's default `name` is its product name.
- The Prometheus adapter makes every alerting rule a check and treats a firing rule as a problem unless Alertmanager silences or inhibits all its alerts. Any problem makes the homelab state "degraded". `check:` names one rule, so a rule covering several targets cannot light one app's dot. Loki ruler alerts do not show as checks.
- `defaultRules.general: true` creates `Watchdog` and `InfoInhibitor`. Info alerts, such as `KubeNodeEviction`, go to the null route. Whether Alertmanager inhibits them (Overlook then shows them as failing, not down) depends on `inhibit_rules`, which is SOPS-encrypted and unchecked.
- An area reads down when every check in it is a problem; one down area, or no check engine answering, makes the homelab down and every dot unknown. If Alertmanager does not answer, Overlook drops every Prometheus check.
- Prometheus runs two replicas (`prometheusSpec.replicas: 2`) on `local-path` volumes behind Service `kube-prometheus-stack-prometheus`, which kured and Grafana already use.
- Overlook has no login. `/mcp` has no login and refuses browser requests from other origins.
- Traefik v3.7.16 (chart 42.2.0). `api@internal` is served only at `traefik.epaflix.com` behind Authentik; `api.insecure` is off. The chart's `traefik` entrypoint (pod port 8080) is in no Service. The adapter supports an open API or basic auth. `traefik-system` has no NetworkPolicy. `05.traefik-deployment` has no ksops generator.
- Proxmox cluster `e-pavli`, four hosts, each `<node>.epaflix.com:8006` with a Let's Encrypt certificate. One entry reads the whole cluster.
- PBS at `192.168.10.31:8007`, self-signed, datastore `VMs-NFS`.
- Four Pi-holes at `192.168.10.32`–`.35`, named `pihole.epaflix.lan` and `pihole-<node>.epaflix.lan` today, self-signed. `PiholeDnsProbeFailed` covers five addresses, the VIP `.30` and the four, with a LAN and a public DNS probe per node.
- qBittorrent 5.3.1 seeds its one `WebUI\APIKey` from a Secret; Cleanuparr uses the same key.
- Paperless accepts `http://paperless:8000` in-cluster; paperless-gpt already calls it. Regular login is off (`PAPERLESS_DISABLE_REGULAR_LOGIN`), so a local user cannot sign in to make a token.
- Jellyfin API keys have full admin rights. Tdarr has no key and accepts full control from anyone who reaches 8265.
- Renovate runs on GitHub only, for `SpyrosPsarras/epaflix`, as `epaflix-homelab-renovate[bot]`. The repo auto-merges non-major updates. Forgejo has no Actions runners.
- The hub accepts only service names in `PATHS` (`23.mcp-hub/files/hub_services.py`), with byte copies kept by `13.t3code/one/tools/sync-shared.sh`. An unknown name stops the hub. `instances/README.md` requires each upstream to enforce its own authentication; a backend without it needs an authenticated gateway, and ordinary clients must not reach its raw port. `instances/google/gateway.py` is that pattern.
- Reloader has `watchGlobally: false` and a fixed namespace list.
- Namespaces with NetworkPolicies among the sources: `servarr`, `paperless`, `home-assistant`, `immich`. Exact-content tests: `08.servarr/tools/manifests.test.py`, `36.home-assistant/tools/manifests.test.py`, `.github/hooks/test-servarr-network-policies.py`.
- Per-app rules follow `max(kube_deployment_status_replicas_available{...}) == 0 or absent(...)`, `for: 15m`, `severity: warning`, tested in `custom-alerts-tests.yaml`. About 18 apps have one. Blackbox targets live in `10.observability/blackbox-values.yaml`; PDM, MinIO, PBS and PegaProx have none. The default module `https_certificate` accepts 302, 401, 403 and 404, and a target without its own `job` relabel lands in `job="tls-probe"`, which `TLSProbeFailed` and the expiry rules in `tls-alerts.yaml` select. PDM and PegaProx sit behind Authentik forward auth.
- Every internal hostname needs an `address=` line in `1-proxmox/pihole/dnsmasq.d/10-epaflix.conf` pointing at `192.168.10.102` and a `local-zone` in `unbound.conf.d/no-aaaa-leak.conf`, applied with `push.sh`.

## Design

### Order of changes

1. **Overlook** (this design), without Pi-hole and without MCP. The Pi-holes appear as links with dots.
2. **Pi-hole certificates**, a separate design and PR: publicly trusted certificates and `.com` names for the four Pi-holes, each name resolving to that Pi-hole's own IP.
3. **Pi-hole source**: four `pihole` entries over HTTPS, each with its own `name`, the app passwords and the egress rule.
4. **MCP through the hub** (below): hub code, gateway, owner staging, revision bumps.

### Deployment (`2-k3s/41.overlook`)

- Namespace `overlook`. Service `overlook` on TCP 8080. One Deployment, one replica, image `ghcr.io/bnlqn/overlook` pinned by tag and digest in `kustomization.yaml` `images:`.
- `configMapGenerator` builds a ConfigMap from `overlook.yaml` and PBS's `pbs.pem`, mounted read-only at `/etc/overlook`. The hash suffix restarts the pod on change.
- Keys come from Secret `overlook-keys` (ksops, `secrets.enc.yaml`) through `envFrom`, with `secret.reloader.stakater.com/reload: overlook-keys`. `overlook` is added to Reloader's namespace list in `16.reloader/values.yaml`. Every `${VAR}` must exist in the Secret before the first sync.
- Pod: `runAsNonRoot`, uid 65532, `readOnlyRootFilesystem`, drop all capabilities, `allowPrivilegeEscalation: false`, `seccompProfile: RuntimeDefault`, `automountServiceAccountToken: false`, `enableServiceLinks: false`. Probes `httpGet /`. `TZ` set to the cluster's zone.
- `app-overlook.yaml` in `2-k3s/11.argocd/apps`, listed in that folder's `kustomization.yaml`.
- `.github/renovate.json` gets a packageRule with `automerge: false` for `ghcr.io/bnlqn/overlook`.
- Go-live check: an authenticated `/snapshot` shows every source answering and populated checks, and "What's wrong" shows only Watchdog (and InfoInhibitor while an info alert fires) when nothing else fires. The `/` probe only proves the static page loads.

### Exposure

- IngressRoute on `internal`, `Host(overlook.epaflix.com) && !PathPrefix(/mcp)`, middlewares `security-headers` and `authentik-forwardauth`, priority 10.
- A second IngressRoute for `PathPrefix(/outpost.goauthentik.io/)` at priority 15 to `authentik-server` in `app-authentik`, as `traefik-dashboard-sso.yaml` does.
- An exact-path route for `/apple-touch-icon.png` without forward auth.
- Authentik: a proxy provider of mode `forward_single` and application `overlook`, bound to `authentik Admins`, added to the embedded outpost, in `authentik-iac-blueprint.enc.yaml`.
- DNS: the `address=` line and the `local-zone` for `overlook.epaflix.com`, then `push.sh`.

### Sources

| Adapter | Target | Key and least privilege |
| --- | --- | --- |
| `prometheus` | `kube-prometheus-stack-prometheus.observability:9090` and the Alertmanager Service | None. Main check engine. `areas:` maps rule groups to areas; the `general.rules` group, which holds Watchdog, maps to no area. |
| `grafana` | `kube-prometheus-stack-grafana` in `observability`, `link: https://grafana.epaflix.com` | Service account, role Viewer, only if Grafana manages rules of its own; otherwise link only. |
| `proxmox` | `https://<node>.epaflix.com:8006`, one host | Token of `overlook@pve`, `PVEAuditor` on `/`, `--privsep 0`. No `ca`. |
| `pbs` | `https://192.168.10.31:8007`, datastore `VMs-NFS` | Token of `overlook@pbs`, `DatastoreAudit` on `/datastore/VMs-NFS` for user and token. `ca: pbs.pem`, `server_name` from the certificate. |
| `traefik` | IngressRoute on the `traefik` entrypoint with `PathPrefix(/api)`, a `basicAuth` middleware and a ClusterIP Service on that port; `link: https://traefik.epaflix.com` | The basic-auth password in `overlook-keys` and as an htpasswd Secret beside the middleware, through a ksops generator. Not reachable from outside the cluster; any pod with the password can read it. |
| `jellyfin` | `jellyfin.servarr:8096` | A Jellyfin API key made for Overlook (full admin, R1). |
| `radarr`, `sonarr`, `prowlarr` | `radarr.servarr:7878`, `sonarr.servarr:8989`, `prowlarr.servarr:9696` | Each app's only API key (admin). |
| `qbittorrent` | `qbittorrent.servarr:8080` | The existing seeded API key, copied. Never generate a new one. |
| `tdarr` | `tdarr.servarr:8265` | None (full control from the pod, R1). |
| `seerr` | `seerr.servarr:5055`, link to its public name | Seerr's API key. |
| `homeassistant` | `home-assistant.home-assistant:8123`, `link: https://ha.epaflix.com` | Long-lived token of a non-admin user `overlook`. |
| `paperless` | `http://paperless.paperless:8000` | Token of user `overlook`: Admin on, Superuser off, only `view_paperlesstask` and `view_global_statistics`. Regular login is off, so the token is created inside the pod with Paperless's management command. |
| `immich` | Immich server Service | Key from an admin account with only `server.statistics`, `server.storage`, `server.about`, `server.versionCheck`, `queue.read`, `adminUser.read`. |
| `github` | `repos: [SpyrosPsarras/epaflix]` | None (public). `bots: ["epaflix-homelab-renovate[bot]"]`, checked against the API. |
| `pihole` ×4 | Change 3 | One app password per Pi-hole. |

Left out, as links only:

- **Forgejo**: Renovate does not run there and there are no runners, so the adapter would read nothing while holding an admin token.
- **Docker** on TrueNAS: the socket proxy the README suggests still exposes every container's environment, secrets included.
- **Syncthing**: it runs on the desktops only.
- **TrueNAS, Vaultwarden, Unbound, restic**: Overlook cannot read them.

### Apps, tools and dots

- `apps:` holds user-facing apps and `tools:` holds admin tools, limited to those with a web page, including ones Overlook cannot read (TrueNAS, Vaultwarden, Argo CD, Authentik, PDM, MinIO, Forgejo, Lidarr, Bazarr, Navidrome, homelable and similar). Overlook does not link to itself.
- Each link's `check:` names a rule that watches only that app.
- New rules in `custom-alerts.yaml` for every link without one: the deployment pattern for Deployments, a StatefulSet variant for StatefulSets, and a per-target blackbox rule for apps outside the cluster. `severity: warning` and a `component` label like the existing rules, with failure and missing-series tests in `custom-alerts-tests.yaml`.
- New blackbox targets probe the backend, not the Authentik-protected URL: PDM `https://192.168.10.22:8443`, PBS `https://192.168.10.31:8007`, MinIO `192.168.10.200:9000` (`tcp_connect`), and PegaProx's backend if it is still linked. Each gets its own `job` relabel, as `ntfy-probe` does, so none joins `tls-probe`.
- The four per-Pi-hole rules select by `instance`, turn the dot non-green when either of that node's probes fails or disappears, and use `severity: info`, so they do not repeat `PiholeDnsProbeFailed`'s notification. If `inhibit_rules` inhibits info alerts, a down Pi-hole reads failing rather than down; accepted.

### NetworkPolicies

- `overlook` ingress: Traefik pods on 8080. Change 4 adds the hub gateway pod. Each peer combines `namespaceSelector` and `podSelector`.
- `overlook` egress: DNS; each source pod on its target port; Prometheus, Alertmanager and Grafana; Traefik pods on the `traefik` entrypoint port; `192.168.10.0/24` on 8006 and 8007; and 443 to `0.0.0.0/0` minus private ranges for GitHub, as `40.homelable/homelab-sync-network-policy.yaml` does. Plain NetworkPolicy cannot name `api.github.com`, so internet-wide 443 is the real allowance.
- Each source namespace with a policy (`servarr` per app, `paperless`, `home-assistant`, `immich`) gets an ingress rule admitting only Overlook's pod on the target port. Update the three exact-content tests.

### Keys

`sops set` takes a JSON value, so the wizard and the copy step JSON-encode each one. Owner steps, through a hidden-input wizard that writes each value with `sops set --value-stdin`, so no key appears on screen, in chat, in shell history or in a process listing: Proxmox and PBS tokens, the Home Assistant token, the Paperless token, the Immich key, the Jellyfin key, the Grafana token if used, and the Traefik basic-auth password (the password in `overlook-keys`, its bcrypt hash in the htpasswd Secret). Paperless's token command prints the token, so its output is piped straight into `sops set`. Keys that already exist in other SOPS files (Radarr, Sonarr, Prowlarr, Seerr, qBittorrent) are copied by the agent through a private temp file and `sops set --value-file`, never printed.

### MCP through the hub (change 4)

1. **Code**: add `overlook` to `PATHS` in `hub_services.py` as a homelab-only name, run `sync-shared.sh`, update tests. Add a gateway Deployment in `mcp-hub-homelab` built like `instances/google/gateway.py`: it reads its bearer from its own Secret and forwards to `http://overlook.overlook.svc:8080/mcp`. Overlook's ingress policy admits that gateway pod. Set `mcp: true`. The shared `mcp-hub-app` ConfigMap changes, so on merge the homelab hub, the work hub and the T3 runtimes restart; merge when a short work-hub restart does not matter.
2. **Check** the gateway answers an MCP call with Overlook's whole, non-streamed reply, before any input changes.
3. **Owner staging, inside the stopped window** of `13.t3code/env/isolated-runtime.md#input-rotation`: pause automation and wait for the homelab runtime pod to go, then stage the gateway's bearer Secret, `upstreams.overlook` with the gateway URL and the same bearer in `mcp-hub-instance/credentials.json`, `overlook` in the hub's `services.json`, the runtime's `t3-runtime-inputs` `services.json` and its digest, and the desktop allowlists in `local-clients.md`.
4. **Revision bumps**, then a real tool call through the hub before resuming clients.

Overlook's snapshot, including hostnames and problems, reaches whatever model the agent uses.

## Risks

- **R1.** Radarr, Sonarr, Prowlarr, Seerr, qBittorrent and Jellyfin keys are admin keys, the Immich key belongs to an admin, the Home Assistant token can control devices, and Tdarr accepts full control from the pod. Overlook sends only GET, but a compromise of the pod can use them. Mitigation: read-only scratch image, no service account token, egress policy. The 443 internet egress is wider than GitHub alone.
- **R2.** The Proxmox entry points at one host. If it is down, Proxmox and its storage vanish from the page.
- **R3.** "What's wrong" always lists Watchdog, and InfoInhibitor whenever an info alert fires, so the homelab state never reads "up". Info alerts show as problems or as failing, depending on `inhibit_rules`. Loki log alerts do not show.
- **R4.** Overlook is v0.x. Renovate updates wait for review because a renamed key stops the pod.
- **R5.** Overlook is down whenever k3s is down.
- **R6.** A regenerated PBS certificate drops the PBS source until `pbs.pem` is updated.
- **R7.** New per-app rules add Discord alerts.
- **R8.** Check rows link to Prometheus's in-cluster address, which a browser cannot open.
- **R9.** The Prometheus Service balances two replicas, so the week view can differ slightly between reads.
- **R10.** If Prometheus or Alertmanager does not answer, the homelab reads down and every dot goes unknown.

## Left to the builder

- Exact Service names, target ports and pod labels for each source.
- Which Proxmox host the `proxmox` entry uses.
- The `areas:` mapping, with no area holding only a handful of rules, since one all-failing area makes the homelab down.
- Reading `inhibit_rules` and writing the result into Facts and R3.
- The list of apps and tools, and each new rule's expression.
- Whether Grafana manages any rules of its own.
- Where the Traefik API IngressRoute, middleware and htpasswd Secret live (`traefik-system` with a new ksops generator, or `overlook`).

## Next week: remove the services Overlook replaces

One week after Overlook is live, decide one service at a time whether to remove it:

1. **homelable.** Overlook covers its up/down view; its network canvas, pages and scanner go.
2. **Streamystats.** Overlook shows Jellyfin figures; detailed playback statistics go.
3. **PDM.** Overlook covers the read side; start, stop and migrate move to the Proxmox UI.

Grafana, Prometheus and Alertmanager stay: Overlook depends on them. The agent schedules a reminder for this when Overlook goes live.
