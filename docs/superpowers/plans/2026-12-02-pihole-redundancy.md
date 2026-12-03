# Pi-hole redundancy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Four Pi-holes, one per Proxmox node, behind the shared DNS address `192.168.10.30`, kept identical by git files and nebula-sync.

**Architecture:** CT 1030 moves to `.32` and three new LXCs get `.33` to `.35`. keepalived in every CT holds `.30` on a healthy Pi-hole. `push.sh` copies git-tracked dnsmasq, Unbound and `pihole.toml` settings to all four. An hourly nebula-sync CronJob copies groups, lists and clients from `.32` to the replicas.

**Tech Stack:** Proxmox LXC, Pi-hole v6, Unbound, keepalived (unicast VRRP), nebula-sync v0.11.3, k3s CronJob with ksops, blackbox exporter, PrometheusRule with promtool tests, bash.

**Spec:** `docs/superpowers/specs/2026-12-02-pihole-redundancy-design.md`

## Global Constraints

- Addresses: `.30` shared, `.32` CT 1030 `pihole`, `.33` CT 1033 `pihole-takaros`, `.34` CT 1034 `pihole-shypowder`, `.35` CT 1035 `pihole-patroklos`. The CT ID matches the last octet. Hostnames are `<name>.epaflix.com`, and `.lan` records are `<name>.epaflix.lan`.
- New CTs match CT 1030: Debian 13, unprivileged, 1 core, 512 MB, 512 MB swap, 4 GB rootfs, `onboot: 1`, `features: nesting=1,keyctl=1`, on the node's local storage (`local-raid` on takaros, `local-zfs` on shypowder and patroklos). Use the same Pi-hole release as CT 1030 after Task 2.
- Settings outside groups, lists and clients change only through git and `push.sh`, never in the Pi-hole UI.
- UI changes happen only on the primary, `https://192.168.10.32/admin`.
- No secret in git, chat or logs. Pi-hole passwords come from vault item `pihole - web admin` inside the consuming command. SOPS uses `vault run --name sops-age-k3s-cluster`. All four Pi-holes use that same web password.
- Never copy CT 1030's `authorized_keys` content into the repo. Copy it host to host.
- Live steps (marked **LIVE**) need Spyros's go-ahead before each one. PR merges follow the repo's PR rules.
- Rebase onto `origin/main` before every commit.

## Review Focus

1. A replica that holds `.30` but has an old copy of `dnsmasq.d`: the tripwire must flag drift between Pi-holes, not just bad records (Task 5 test `drift`).
2. `push.sh` stopping halfway: it must stop on the first Pi-hole that fails its DNS check, so it never takes down the next one (Task 1 test `stops_on_failed_check`).
3. A nebula-sync run that fails to log in: the Job must fail so the alert fires, not exit 0 (Task 4 Step 1).
4. A Pi-hole whose FTL runs but whose Unbound is broken: the keepalived check must fail on a LAN-name lookup through FTL, so `.30` moves (Task 3 check script test).
5. The `appliances-offline` `.*` deny rule landing in the Default group on a replica after a sync (Task 7 Step 4 check).

---

### Task 1: Host-side files in git and `push.sh`

**Files:**
- Create: `1-proxmox/pihole/unbound.conf.d/{pi-hole,vm-epaflix,no-aaaa-leak,disable-ipv6,remote-control}.conf`, copied verbatim from CT 1030 `/etc/unbound/unbound.conf.d/`
- Delete: `1-proxmox/pihole/unbound-no-aaaa-leak.conf`. The live file has 44 `local-zone` lines and the repo copy has 43, so the live file wins.
- Create: `1-proxmox/pihole/pihole-config.txt`, one `<key> <value>` per line, applied as `pihole-FTL --config <key> <value>`
- Create: `1-proxmox/pihole/push.sh`, `1-proxmox/pihole/push.test.sh`
- Modify: `1-proxmox/pihole/dnsmasq.d/30-epaflix-lan.conf`: add three records, each with `# ssh-user=root`: `pihole-takaros.epaflix.lan/192.168.10.33`, `pihole-shypowder.epaflix.lan/192.168.10.34`, `pihole-patroklos.epaflix.lan/192.168.10.35`. Keep `pihole.epaflix.lan` on `.30` until Task 6.
- Modify: `1-proxmox/ssh/homelab.conf` (regenerate), `2-k3s/13.t3code/one/files/homelab-ssh.conf`, `2-k3s/13.t3code-homelab/files/homelab-ssh.conf` (sync)
- Modify: `1-proxmox/pihole/README.md`

**Interfaces:**
- Produces: `push.sh [ssh-alias ...]`. The default order is `pihole-patroklos pihole-shypowder pihole-takaros pihole`, replicas first. It exits 0 only if every target passed its check.

- [ ] **Step 1: Write `push.test.sh`** with stub `ssh` and `scp` on `PATH`, recording calls to a file. Tests:
  - `default_order`: with no arguments, the calls go in the order above.
  - `copies_and_applies`: each target receives every `dnsmasq.d/*.conf` file except `README.md`, every `unbound.conf.d/*.conf`, and one `pihole-FTL --config` call per line of `pihole-config.txt`.
  - `stops_on_failed_check`: when the stub makes the DNS check on `pihole-shypowder` fail, `push.sh` exits non-zero, and `pihole-takaros` and `pihole` get no calls.
- [ ] **Step 2: Run** `bash 1-proxmox/pihole/push.test.sh`. Expected: FAIL, because `push.sh` doesn't exist yet.
- [ ] **Step 3: Implement `push.sh`.** For each target:
  1. copy the files;
  2. apply the config lines;
  3. run `unbound-checkconf`;
  4. `systemctl restart unbound pihole-FTL`;
  5. check with `dig +short +time=2 +tries=3 @127.0.0.1 takaros.epaflix.lan`, which must print `192.168.10.10`;
  6. stop with a named failure if any step fails.

  It doesn't delete extra files on the target. It prints them as a warning.
- [ ] **Step 4: Fill in `pihole-config.txt`** with the known keys: `dns.upstreams ["127.0.0.1#5335"]`, `dns.domain` as CT 1030 reports it, `dns.listeningMode LOCAL`, `dns.rateLimit.count 1000`. Read the exact key names and values from CT 1030 with `pihole-FTL --config <key>`. Task 2 adds any other differing keys.
- [ ] **Step 5: Regenerate the SSH config.** Run `python3 1-proxmox/ssh/gen-homelab-ssh.py`, then `bash 2-k3s/13.t3code/one/tools/sync-shared.sh`, then `python3 1-proxmox/ssh/gen-homelab-ssh.py --check`. Expected: exit 0.
- [ ] **Step 6: Update the README.**
  - Replace the copy-by-hand section with `push.sh`.
  - State the rules: change settings only through git, change the UI only on `.32`.
  - Pi-hole upgrades are manual and cover all four the same day, replicas first.
  - Point the Unbound section at `unbound.conf.d/`.
- [ ] **Step 7: Run** `bash 1-proxmox/pihole/push.test.sh`. Expected: PASS.
- [ ] **Step 8: Commit** with the message `feat(pihole): track all Pi-hole host files and push them to every Pi-hole`.

### Task 2: LIVE. Upgrade CT 1030 and build the three new CTs

**Files:**
- Modify: `1-proxmox/pihole/pihole-config.txt`, to add any keys found in Step 4
- Modify: `1-proxmox/pihole/README.md`, to add a "Build a Pi-hole CT" section with the exact `pct create` command and install steps used here

- [ ] **Step 1: LIVE. Upgrade CT 1030.** Snapshot it (`pct snapshot 1030 pre-upgrade`), then run `pihole -up` in it. Expected: `pihole -v` shows the latest Core, Web and FTL with no "Latest" mismatch, and `dig @192.168.10.30 takaros.epaflix.lan` returns `192.168.10.10`.
- [ ] **Step 2: LIVE. Create CTs 1033, 1034 and 1035** on takaros, shypowder and patroklos with the Global Constraints settings and `net0: name=eth0,bridge=vmbr0,gw=192.168.10.1,ip=192.168.10.3X/24`. Install Pi-hole (same release), Unbound and keepalived.
  - Copy `/root/.ssh/authorized_keys` from CT 1030 to each new CT, host to host.
  - Install `/usr/local/sbin/homelab-scan` following `1-proxmox/homelab-scan/README.md`.
  - Set the web password from vault item `pihole - web admin` inside the consuming command.
- [ ] **Step 3: LIVE. Push the files.** Run `bash 1-proxmox/pihole/push.sh pihole-patroklos pihole-shypowder pihole-takaros`. Expected: exit 0.
- [ ] **Step 4: Find differing config keys.** Diff `pihole-FTL --config` output between CT 1030 and CT 1033. Ignore these per-host keys: `webserver.api.pwhash`, `webserver.api.app_pwhash`, `webserver.api.password`, `dns.reply.host.*`, `dns.interface`, `files.*`, and anything holding the CT's own IP or hostname. Add every other differing key to `pihole-config.txt` and push again. Expected: the diff is now only the ignored keys.
- [ ] **Step 5: LIVE. Add CTs 1033 to 1035 to vzdump job `backup-9b5ad67c-76dd-4bb5-a693-d9fe63b85dbc`**, keeping its existing VMIDs. Expected: `pvesh get /cluster/backup/backup-9b5ad67c-76dd-4bb5-a693-d9fe63b85dbc` lists all of them.
- [ ] **Step 6: Commit** the README and config changes with the message `docs(pihole): how the Pi-hole CTs are built`.

### Task 3: keepalived configs and a VRRP test in LXC

**Files:**
- Create: `1-proxmox/pihole/keepalived/{pihole,pihole-takaros,pihole-shypowder,pihole-patroklos}.conf`
- Create: `1-proxmox/pihole/keepalived/check-dns.sh`, `1-proxmox/pihole/keepalived/check-dns.test.sh`
- Modify: `1-proxmox/pihole/push.sh` and `push.test.sh`, to also install `/etc/keepalived/keepalived.conf` (that host's file) and `/usr/local/sbin/pihole-check-dns`, then `systemctl reload keepalived` if it is active

**Interfaces:**
- Produces: `check-dns.sh`. It exits 0 only if `dig +short +time=1 +tries=1 @127.0.0.1 takaros.epaflix.lan` prints exactly `192.168.10.10`.

- [ ] **Step 1: Write `check-dns.test.sh`** with a stub `dig`. Tests:
  - `ok`: `192.168.10.10` gives exit 0.
  - `servfail`: empty output gives non-zero.
  - `wrong_answer`: `1.2.3.4` gives non-zero.
  - `timeout`: the stub exits 9, which gives non-zero.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Implement `check-dns.sh`.**
- [ ] **Step 4: Write the four keepalived configs.**
  - `vrrp_instance PIHOLE`, `interface eth0`, `virtual_router_id 30`, `advert_int 1`.
  - `unicast_src_ip` is the CT's own IP, and `unicast_peer` lists the other three.
  - `virtual_ipaddress { 192.168.10.30/24 }`.
  - `track_script` runs `/usr/local/sbin/pihole-check-dns` every 2 s, with `fall 2` and `rise 2`.
  - Priorities: `pihole` 150, `pihole-takaros` 140, `pihole-shypowder` 130, `pihole-patroklos` 120.
  - No VRRP password, because it would be a secret in git and unicast peers already limit who takes part.
- [ ] **Step 5: LIVE spike.** On CTs 1033 and 1034, run keepalived with `.39` in place of `.30` and the peer list cut down to the two of them. Then stop `pihole-FTL` on whichever CT holds `.39`.
  - Expected: `.39` moves within 6 s, and `dig @192.168.10.39 takaros.epaflix.lan` answers again.
  - If VRRP fails in the unprivileged LXC, stop and report to Spyros before trying anything else.
  - Afterwards, stop keepalived on both and remove `.39`.
- [ ] **Step 6: Run** `bash 1-proxmox/pihole/keepalived/check-dns.test.sh && bash 1-proxmox/pihole/push.test.sh`. Expected: PASS.
- [ ] **Step 7: Commit** with the message `feat(pihole): keepalived keeps 192.168.10.30 on a healthy Pi-hole`. Open PR 1 with Tasks 1 to 3 and merge it before Task 6.

### Task 4: nebula-sync CronJob and its alert

**Files:**
- Create: `2-k3s/maintenance/nebula-sync-cronjob.yaml`, `2-k3s/maintenance/ksops-generator.yaml`, `2-k3s/maintenance/nebula-sync-secrets.enc.yaml`
- Modify: `2-k3s/maintenance/kustomization.yaml` (resource plus `generators:`)
- Modify: `2-k3s/10.observability/alertmanager-config/custom-alerts.yaml` and `custom-alerts-tests.yaml`

**Interfaces:**
- Produces: Secret `nebula-sync` in `kube-system` with keys `PRIMARY` (`https://192.168.10.32|<pw>`) and `REPLICAS` (`.33`, `.34` and `.35` in the same form).

- [ ] **Step 1: Check the exit code.** Run nebula-sync v0.11.3 once with `/scripts/t3-run ghcr.io/lovelaze/nebula-sync:v0.11.3`, using a wrong password against a test target. Expected: a non-zero exit. If it exits 0 on failure, stop and report to Spyros, because the alert design depends on it.
- [ ] **Step 2: Write the CronJob.**
  - Schedule `17 * * * *`, `concurrencyPolicy: Forbid`, `backoffLimit: 0`.
  - Image pinned the way other maintenance jobs pin theirs.
  - `envFrom` the Secret.
  - Env: `FULL_SYNC=false`, `RUN_GRAVITY=false`, `CLIENT_SKIP_TLS_VERIFICATION=true`, and `true` for each of `SYNC_GRAVITY_GROUP`, `SYNC_GRAVITY_AD_LIST`, `SYNC_GRAVITY_AD_LIST_BY_GROUP`, `SYNC_GRAVITY_DOMAIN_LIST`, `SYNC_GRAVITY_DOMAIN_LIST_BY_GROUP`, `SYNC_GRAVITY_CLIENT` and `SYNC_GRAVITY_CLIENT_BY_GROUP`.
  - No `SYNC_CONFIG_*` and no `CRON`.
- [ ] **Step 3: Create the Secret** with `vault run --name 'pihole - web admin' ...` and `vault run --name sops-age-k3s-cluster ...` together. Write `nebula-sync-secrets.enc.yaml` with `sops -e -i`, and never write the plain file outside a private temp directory.
- [ ] **Step 4: Write the alert test first.** In `custom-alerts-tests.yaml`, test that `NebulaSyncFailed` fires 5 m after the latest `nebula-sync` Job fails, and stays silent when an older Job failed but the latest one succeeded. Model it on the aaaa-tripwire alert test.
- [ ] **Step 5: Run it.** Generate the rules file per the header in `custom-alerts-tests.yaml`, then run `promtool test rules`. Expected: FAIL.
- [ ] **Step 6: Add `NebulaSyncFailed`.** Model it on the aaaa-tripwire alert: `kube_job_failed{namespace="kube-system", job_name=~"nebula-sync.*"}`, `for: 5m`, severity `warning`, component `dns`. The description points to `kubectl -n kube-system logs job/<name>` and the README.
- [ ] **Step 7: Run promtool and `kubectl kustomize --enable-alpha-plugins --enable-exec 2-k3s/maintenance`.** Expected: PASS, and the CronJob renders.
- [ ] **Step 8: Commit** with the message `feat(pihole): nebula-sync copies Pi-hole lists to the replicas every hour`.

### Task 5: Tripwires check all four Pi-holes

**Files:**
- Modify: `1-proxmox/pihole/aaaa-tripwire.sh`, and its mirror `2-k3s/maintenance/files/aaaa-tripwire.sh` (identical copy)
- Create: `1-proxmox/pihole/aaaa-tripwire.test.sh`
- Modify: `2-k3s/maintenance/aaaa-tripwire-cronjob.yaml` (keyscan `.32` to `.35`), `.github/workflows/dns-tripwire.yml`

**Interfaces:**
- Produces: `PIHOLES` env, a space-separated list. Its default is `192.168.10.32 192.168.10.33 192.168.10.34 192.168.10.35`. It replaces `PIHOLE`.

- [ ] **Step 1: Write `aaaa-tripwire.test.sh`** with stub `ssh` and `dig`. Tests:
  - `drift`: when `.33` returns one fewer `address=` line than `.32`, the output has a `FAIL drift/192.168.10.33` line and the exit is 1.
  - `guard_drift`: the same for a missing `local-zone`.
  - `all_equal`: four identical Pi-holes give `TRIPWIRE PASS`.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Change the script.** Run the IPv6, `do-ip6` and AAAA checks once per Pi-hole in `PIHOLES`. Compare each Pi-hole's sorted `address=` lines and `local-zone` names with the first one's, and report `FAIL drift/<ip>` on any difference. Copy the result over the mirror.
- [ ] **Step 4: Update `dns-tripwire.yml`.** Use `PIHOLES`, and flush the FTL cache on each Pi-hole before the tripwire runs.
- [ ] **Step 5: Run the tests.** Run `bash 1-proxmox/pihole/aaaa-tripwire.test.sh && bash 2-k3s/maintenance/aaaa-tripwire-cronjob.test.sh`. Expected: PASS.
- [ ] **Step 6: Commit** with the message `feat(pihole): tripwires check every Pi-hole and catch drift between them`.

### Task 6: Inventory and health probes follow the new addresses

**Files:**
- Modify: `1-proxmox/pihole/dnsmasq.d/30-epaflix-lan.conf` (`pihole.epaflix.lan` to `.32`), then regenerate and sync the SSH config as in Task 1 Step 5
- Modify: `2-k3s/22.gh-runner/deployment.yaml` (keyscan `.32` to `.35` in place of `.30`)
- Modify: `2-k3s/40.homelable/homelab-known-hosts.yaml` (replace the `.30` line with keys for `.32` to `.35`, read with `ssh-keyscan -t ed25519` from a Proxmox node), `homelab-sync-network-policy.yaml` (`.32/32` to `.35/32` in place of `.30/32`), and `homelab-sync-cronjob.yaml` (`pihole=root@192.168.10.32 pihole-takaros=root@192.168.10.33 pihole-shypowder=root@192.168.10.34 pihole-patroklos=root@192.168.10.35`)
- Modify: `images/homelab-sync/test_homelable.py` (fixture `pihole` `.30` to `.32`)
- Modify: `2-k3s/10.observability/blackbox-values.yaml`, `custom-alerts.yaml`, `custom-alerts-tests.yaml`

- [ ] **Step 1: Write the alert tests.** `PiholeDnsProbeFailed` fires when `probe_success{job="pihole-dns-probe"}` is 0 for one instance for 15 m, and stays silent at 14 m.
- [ ] **Step 2: Run promtool.** Expected: FAIL.
- [ ] **Step 3: Add the blackbox DNS modules and probes.**
  - Module `dns_lan`: `prober: dns`, `query_name: takaros.epaflix.lan`, `query_type: A`, `valid_rcodes: [NOERROR]`, and the answer must match `192\.168\.10\.10`.
  - Module `dns_public`: `query_name: cloudflare.com`, `query_type: A`, `valid_rcodes: [NOERROR]`, and the answer must not be empty.
  - Ten targets, `pihole-<last octet>-lan` and `pihole-<last octet>-public`, for `.30` and `.32` to `.35`.
  - A relabel sets `job` to `pihole-dns-probe` for them.
  - If an observability NetworkPolicy limits blackbox egress, allow UDP and TCP 53 to `.30` and `.32` to `.35`.
- [ ] **Step 4: Add `PiholeDnsProbeFailed`.** Use `probe_success{job="pihole-dns-probe"} == 0`, `for: 15m`, severity `warning` (`critical` when the instance is `192.168.10.30`), component `dns`. Run promtool. Expected: PASS.
- [ ] **Step 5: Run** `python3 1-proxmox/ssh/gen-homelab-ssh.py --check`, `bash images/homelab-sync/test.sh` and `bash 2-k3s/maintenance/aaaa-tripwire-cronjob.test.sh`. Expected: PASS.
- [ ] **Step 6: Commit** with the message `feat(pihole): inventory, homelable and probes follow the four Pi-holes`. Tasks 4 to 6 form PR 2. Merge it only in Task 7.

### Task 7: LIVE cutover

- [ ] **Step 1: Compare answers.** For every `address=` name in `dnsmasq.d/` and one blocked ad domain, `dig` against `.30`, `.33`, `.34` and `.35`. Expected: identical answers.
- [ ] **Step 2: Run the first sync by hand.** `t3-run` has no LAN access, so run nebula-sync v0.11.3 once as a one-off pod in `kube-system` built from the CronJob's pod template, changing only the Secret reference to a temporary Secret whose primary is CT 1030's current address `.30`, then delete that Secret. Run `pihole -g` on each replica. Expected: the pod exits 0, and on every replica the `appliances-offline` `.*` rule links only to `appliances-offline`.
- [ ] **Step 3: LIVE, in one window.** Reach CT 1030 with `pct exec` on evanthoulaki, because SSH to `.30` has no target while it is unassigned.
  1. Create Secret `kube-system/nebula-sync` from vault, primary `.32`.
  2. Push the host files to CT 1030.
  3. Move CT 1030 to `.32` (`pct set 1030 -net0 ...ip=192.168.10.32/24...`, keeping the hwaddr), then enable keepalived on all four, CT 1030 first.

  Expected: `.30` answers `takaros.epaflix.lan` within 30 s and sits on CT 1030.
- [ ] **Step 4: Check failover.** Stop `pihole-FTL` on CT 1030. Expected: `.30` moves to CT 1033 and DNS keeps answering. Start it again; `.30` returns to CT 1030.
- [ ] **Step 5: Merge PR 2.** Request the Argo sync for `maintenance` and `observability` at the merged SHA, dry run first, as the homelab rules describe.
- [ ] **Step 6: Verify.** The first `nebula-sync` Job succeeds, all ten probes show `probe_success 1`, and a manual `dns-tripwire` run passes.
- [ ] **Step 7: Stop each CT in turn.** Run `pct shutdown` on each of the four, one at a time, and `pct start` it again before the next. Expected: `.30` keeps answering throughout. A whole-node outage gets tested by the first auto-update rotation.
- [ ] **Step 8: Rollback, if any step fails.** Stop keepalived on all four. Move CT 1030 back to `.30`. Revert PR 2 if it is merged.
