# epaflix

A homelab as code. Four Proxmox hosts run the VMs: TrueNAS for storage and seven k3s nodes: three masters and one worker per host. Argo CD deploys everything under `2-k3s` from branch `deployed`, which CI moves to each commit of `main` that passed. Secrets are SOPS files named `*.enc.yaml` that one age key decrypts.

Host provisioning (TrueNAS apps and scripts, Proxmox host notes, Proxmox Backup Server config, Pi-hole DNS, the SSH inventory, ESPHome firmware) lives in the private repository [`homelab/homelab-infra`](https://git.epaflix.com/homelab/homelab-infra), with the same `0-truenas/`, `1-proxmox/` and `3-devices/` folders. Paths below under those folders are in that repository.

A PR runs only the CI jobs its files need (`.github/scripts/needed-jobs.py`); `main` always runs them all. When CI on `main` fails, nothing new deploys, and `KubeJobFailedLastRun` reports CronJob `deployed-branch-check`. Rerun a flaky job, or fix `main` with a PR. In an emergency the owner can deploy `main` untested with `git push origin origin/main:deployed`.

| Folder | Holds |
| --- | --- |
| `2-k3s` | One folder per cluster app, numbered in install order |
| `inputs/infra` | The approved host inputs this repo tests against, promoted from homelab-infra |
| `images` | Container images built by CI |

All commands run from the repo root and need `kubectl`, `helm`, `kustomize`, `sops`, `ksops`, `openssl` and the age key. sops reads only `keys.txt` by default, so run `export SOPS_AGE_KEY_FILE=~/.config/sops/age/k3s-cluster.txt` first.

## Rebuild from zero

1. Proxmox hosts. Notes exist for [patroklos](https://git.epaflix.com/homelab/homelab-infra/src/branch/main/1-proxmox/patroklos/README.md) and [shypowder](https://git.epaflix.com/homelab/homelab-infra/src/branch/main/1-proxmox/shypowder/README.md). takaros and evanthoulaki have none, and no VM definitions are in git.
2. Guests. The k3s nodes are Ubuntu 24.04 VMs with `eth0` on `192.168.10.0/24` and `eth1` on `10.0.0.0/24`. Pi-hole comes first because the nodes resolve through `192.168.10.30`. Each host runs one worker, named after its master. takaros runs k3s-master-51, k3s-worker-61, the nick VM, the template VM `ubuntu-24.04-cloudinit` and the LXC containers pihole-takaros and jump-box. evanthoulaki runs k3s-master-53, k3s-worker-63, the pdm VM (Proxmox Datacenter Manager), the vidar VM, the nick-2 VM (a standby for the nick VM, on another host, with the same TrueNAS share) and the LXC container pihole. patroklos runs k3s-master-52, k3s-worker-62 (its disk is a TrueNAS zvol, see `1-proxmox/patroklos/README.md`), the truenas VM and the LXC containers for the backup server and pihole-patroklos. shypowder runs k3s-worker-64 with the GPU, on its 10 TB HDD, and the LXC container pihole-shypowder. Every node has the label `topology.kubernetes.io/zone=<host>`.
3. k3s `v1.36.5+k3s1`, the version in `2-k3s/maintenance/system-upgrade/plans`. Install with the upstream script. `/etc/rancher/k3s/config.yaml` on the first server:

   ```yaml
   cluster-init: true            # servers 52 and 53 use `server: https://192.168.10.100:6443` and a token instead
   node-ip: 10.0.0.51
   advertise-address: 10.0.0.51
   flannel-iface: eth1
   embedded-registry: true
   node-taint: ["node-role.kubernetes.io/control-plane:NoSchedule"]
   tls-san: ["192.168.10.100", "192.168.10.51", "192.168.10.52", "192.168.10.53", "10.0.0.51", "10.0.0.52", "10.0.0.53"]
   disable: [servicelb, traefik]
   etcd-arg: ["auto-compaction-mode=periodic", "auto-compaction-retention=1h", "quota-backend-bytes=8589934592"]
   etcd-expose-metrics: true
   kubelet-arg: ["image-gc-high-threshold=60", "image-gc-low-threshold=50", "resolv-conf=/etc/k3s-resolv.conf"]
   kube-controller-manager-arg: ["bind-address=0.0.0.0"]
   kube-scheduler-arg: ["bind-address=0.0.0.0"]
   ```
   `192.168.10.100` is the kube-vip address, so apply `2-k3s/01.kube-vip` before the other servers join. Agents run `k3s agent --node-ip 10.0.0.6x --flannel-iface eth1` with `K3S_URL=https://192.168.10.100:6443` and `K3S_TOKEN` in `/etc/systemd/system/k3s-agent.service.env`. Their `config.yaml` holds only a `kubelet-arg` list, and it differs from the servers: `image-gc-high-threshold=85`, `image-gc-low-threshold=80`, `system-reserved=cpu=250m,memory=512Mi`, `kube-reserved=cpu=250m,memory=512Mi`, `eviction-hard=memory.available<300Mi,nodefs.available<5%,imagefs.available<5%`, `resolv-conf=/etc/k3s-resolv.conf`. `/etc/k3s-resolv.conf` is `nameserver 192.168.10.30`. Every server and agent also has `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/50-image-gc.conf` (mode 600, then restart `k3s` or `k3s-agent`), so the kubelet deletes images that no container has used for that long. This is the workers' file; the servers still have `168h`:
   ```yaml
   apiVersion: kubelet.config.k8s.io/v1beta1
   kind: KubeletConfiguration
   imageMaximumGCAge: 72h
   ```
   Keep the value shorter than the time between reboots. The kubelet [forgets image ages when it restarts](https://kubernetes.io/docs/concepts/architecture/garbage-collection/#image-maximum-age-gc) and then waits the full value before it deletes anything by age. `pve-auto-update` reboots k3s-worker-61, 63 and 64 with their hosts every fourth night when there are updates, so those kubelets usually restart before `168h` is up.
   Workers need `open-iscsi` and `nfs-common`, a `registries.yaml` whose `mirrors` has an empty `"*"` entry, and k3s-worker-64 needs the label `gpu=nvidia`. Workers mount `192.168.10.200:/mnt/mpara-tank-lan/media` on `/mnt/k3s-media` (fstab, `nfsvers=4.2`), and `bash 2-k3s/_node-media-guard/apply.sh <node>` installs a guard that keeps `k3s-agent` from starting until that mount is in place. If the share stays away, `journalctl -t k3s-media-guard` says why; fix NFS and the agent retries every 5 s and starts on its own.
4. Apply `2-k3s/06.postgres/namespace.yaml` and create the two `postgres-system` Secrets from [Not in git](#not-in-git). Then install the Traefik CRDs and apply the add-ons in folder order. Kinds defined by a later folder fail on the first pass, so repeat the loop until it is clean. To recover the databases, switch `06.postgres` to recovery first, see [Postgres restore](#postgres-restore). Without a recovery, CNPG creates the servarr roles in `06.postgres/databases/servarr.yaml` with no password, so the servarr apps cannot log in until you set each one from `servarr-postgres` after the loop.
   ```sh
   v=$(sed -n 's/^ *version: "\(.*\)"$/\1/p' 2-k3s/05.traefik-deployment/kustomization.yaml)
   helm show crds traefik --repo https://traefik.github.io/charts --version "$v" | kubectl --context epaflix apply --server-side -f -
   for d in 01.kube-vip 02.cert-manager 03.kube-vip-cloud-provider 04.coredns 05.traefik-deployment \
            06.postgres/operator-kustomization 06.postgres 07.authentik-deployment 08.servarr 10.observability; do
     kustomize build --enable-helm --enable-alpha-plugins --enable-exec 2-k3s/$d |
       kubectl --context epaflix apply --server-side -f -
   done
   ```
5. Argo CD, next section. It then owns every folder that has an Application in `2-k3s/11.argocd/apps`.

## Argo CD bootstrap

```sh
2-k3s/11.argocd/install.sh
```

The script creates Secret `argocd/sops-age` with the key `keys.txt` from the age key file, or from `KEY_FILE`, and a random `argocd/argocd-redis`. It installs the CRDs from the chart version pinned in `kustomization.yaml`, applies that kustomization and then `apps/`. The repo server mounts `sops-age` to decrypt the `*.enc.yaml` files. Copies of the age key are listed in `.github/hooks/print-age-key-backup.sh`. Login is Authentik only. Patch `oidc.authentik.clientId` and `oidc.authentik.clientSecret` into Secret `argocd-secret` by hand, then restart `deploy/argocd-server`.

## Not in git

- Secrets created by hand, as of 2026-11-22, written as namespace/name:
  - Needed by step 4 and Argo CD: `argocd/sops-age`, `argocd/argocd-redis`, the two OIDC keys in `argocd/argocd-secret`, `postgres-system/postgres-superuser`, `postgres-system/postgres-app-user`.
  - Apps: `kube-system/aaaa-tripwire-ssh`, `tailscale/subnet-router-state`.
  - MCP hub: `mcp-hub/mcp-hub-notion-grant`, and in `mcp-hub-homelab` the Secrets `mcp-hub-instance`, `mcp-hub-gmail`, `mcp-hub-google-upstream`, `mcp-hub-searxng`.
  - Agent runtime: in `t3code-homelab` the Secrets `t3-runtime-inputs`, `t3-runtime-grants`, `vaultwarden-agent`, `t3-build-kubeconfig`, `homelab-agent-kubeconfig`. Also `t3-build-homelab/builder-token`.
- The Traefik CRDs. `05.traefik-deployment` sets `includeCRDs: false` and no Application renders them, so they stay at the version step 4 installed.
- Three `Endpoints` in `traefik-system`: `minio-external`, `pdm-ui`, `truenas-ui`. They are in `2-k3s/05.traefik-deployment/ingress/{minio,pdm,truenas}-proxy.yaml`, but Argo CD excludes the kind. Step 4 creates them. Apply later changes by hand.
- Jellyfin subtitle downloads are off: Download Languages is empty in the Shows, Anime and Movies libraries. HolyArrs fetches and translates subtitles. Jellyfin's OpenSubtitles task re-downloaded the same Greek subtitle on every run, because it does not count existing subtitle files ([jellyfin#12434](https://github.com/jellyfin/jellyfin/issues/12434)).
- Tailscale enrollment and its admin console settings. Follow [the Tailscale README](2-k3s/21.tailscale/README.md).

## Postgres restore

`postgres-cluster` archives WAL and a daily base backup to the ObjectStore `postgres-minio-store` through the barman cloud plugin. The store is `s3://postgres-backups/` on MinIO and keeps 10 days. Test a restore in its own namespace:

```sh
k() { kubectl --context epaflix "$@"; }
move() { sed 's/namespace: postgres-system/namespace: pg-restore-test/' | k apply -f -; }
k -n postgres-system get objectstore postgres-minio-store -o jsonpath='{.status.serverRecoveryWindow}'
k create ns pg-restore-test
sops -d 2-k3s/06.postgres/minio-backup-credentials.enc.yaml | move
move < 2-k3s/06.postgres/cluster/postgres-object-store.yaml
k apply -f - <<'EOF'
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata: {name: pg-restore-test, namespace: pg-restore-test}
spec:
  instances: 1
  imageName: ghcr.io/cloudnative-pg/postgresql:18.7-standard-trixie
  storage: {size: 20Gi, storageClass: local-path}
  bootstrap: {recovery: {source: live}}
  externalClusters:
    - name: live
      plugin:
        name: barman-cloud.cloudnative-pg.io
        parameters: {barmanObjectName: postgres-minio-store, serverName: postgres-cluster-pg18}
EOF
k -n pg-restore-test wait --for=condition=Ready cluster/pg-restore-test --timeout=15m
k -n pg-restore-test exec pg-restore-test-1 -c postgres -- psql -U postgres -Atc 'select datname from pg_database'
k delete ns pg-restore-test
```

The first command must show the server `postgres-cluster-pg18` with a recent `lastSuccessfulBackupTime`. `postgres-cluster` holds the PostgreSQL 16 backups from before the upgrade until they are deleted. Run it again after the teardown. Any other server name means the test cluster archived into the live backups. That is why the test cluster has no `plugins:` block, so do not add one. Compare the database list and `count(*)` on real tables with live. `n_live_tup` reads 0 on a fresh restore.

After a real loss, edit `cluster/postgres-cluster.yaml` before it is applied. Replace `bootstrap.initdb` with the `bootstrap.recovery` and `externalClusters` blocks above, and change `serverName` in the `plugins` parameters to `postgres-cluster-pg18-2` so new WAL goes to an empty path.

## Postgres primary

CNPG places the primary, and any cordon of its node (kured, auto-update, a drain) or a failover moves it to another Ready instance. That is expected; leave it where CNPG puts it. `postgres-cluster` uses quorum synchronous replication (`method: any`, `number: 1`, `dataDurability: preferred`), so a commit returns only after one standby on another host has it. Losing the primary's node therefore loses no committed data, even on k3s-worker-62, whose root is a TrueNAS zvol with `sync=disabled`. With no healthy standby, writes go on without that protection, and `PostgresNoSyncStandby` fires after 15 minutes.

Primary check for node X: `kubectl -n postgres-system get pods -l cnpg.io/instanceRole=primary -o wide` shows one Ready primary that is not on X, and `kubectl -n postgres-system get clusters.postgresql.cnpg.io` reports a healthy cluster.

## Storage maintenance

Every `truenas-iscsi` volume is a zvol under `pithari/k8s/iscsi/vols` on the TrueNAS pool `pithari`, a raidz2 of four 12 TB disks in patroklos. Paperless and Immich mount NFS from `pithari/paperless/data` and `pithari/immich`. All workers mount the media share from `mpara-tank-lan`, and k3s-worker-62 boots from a zvol on `mpara-tank-lan` ([patroklos README](https://git.epaflix.com/homelab/homelab-infra/src/branch/main/1-proxmox/patroklos/README.md#worker-62-disk)). The `pithari` datasets are encrypted with HEX keys that TrueNAS keeps in its database and loads at boot (tested 2026-12-08), with a copy of each key in the vault. iSCSI sessions use a 600 s recovery timeout, but nothing guarantees how long writes survive an outage, so stop the consumers before planned downtime. Vaultwarden is one of them: the owner keeps SSH or console access that does not need it, and does any credential-dependent recovery that way.

Before TrueNAS stops (a TrueNAS-only restart or a patroklos reboot):

1. Pause Renovate: pause `app-of-apps`, then `renovate`, scale Deployment `renovate` to 0, record which open PRs have auto-merge on and disable it.
2. List the consumers from live specs, namespace by namespace, skipping `t3code-work` and `mcp-hub-work` (the owner checks those two): every Deployment, StatefulSet, DaemonSet and CronJob whose pod template mounts a `truenas-iscsi` claim, an NFS volume or `/mnt/k3s-media`. Record each one's replicas, CronJob `suspend`, `tdarr-node`'s node selector, and its owning Application (the `argocd.argoproj.io/tracking-id` annotation) with that Application's sync policy. On 2026-12-08 that was 69 workloads in 14 namespaces; `holyarrs-trial` has no Application, so its recorded replicas are the only way back.
3. Pause `app-of-apps`, wait until its running operation has finished and read its policy back. Then pause each owning Application the same way, suspend the CronJobs, and list the consumers again; a new one goes through the same stop.
4. Wait until no Job in those namespaces is unfinished, manual runs included: `vaultwarden-backup` and stop-mode volume backups scale their app back up when they exit.
5. Scale the consumers to 0 and give `tdarr-node` a node selector no node has. Wait until their pods are gone and `kubectl get volumeattachment` is empty.
6. Run the CNPG primary check for k3s-worker-62, cordon and drain it (and k3s-master-52 for a patroklos reboot), then `qm shutdown 1062`. Check on patroklos that `dmsetup info -c --noheadings -o name` shows no `truenas--w62-` device and `iscsiadm -m session` no `k3s-worker-62` session; if one remains, clean it up while TrueNAS is still up. Wait for PBS tasks to end, `pct shutdown 1031`, and check that `/mnt/pbs-datastore` is gone from `/proc/self/mountinfo`.
7. Check that no `vzdump` runs and `/etc/pve/auto-update/` has no `pending-*` file or `lock`. Then stop TrueNAS or reboot patroklos. After a `qemu-server` upgrade (`/run/qemu-server/force-legacy-cleanup` exists) this manual path is the only safe way to reboot patroklos. Never stop or restart `open-iscsi` on patroklos while 1062 runs: its stop logs out every session.

When TrueNAS is back (after a patroklos reboot, `onboot` starts 1200, 1031 and 1062 in order; after a TrueNAS-only restart, `pct start 1031` and `qm start 1062`):

1. Check that `pithari` and `mpara-tank-lan` are ONLINE, `zfs get keystatus pithari/k8s pithari/paperless pithari/immich` shows `available` three times, and the NFS shares are enabled. Run `2-k3s/30.democratic-csi/test/iscsi-smoke.yaml` once and clean it up (delete the pod, wait for detach, then the claim). On every worker, `/mnt/k3s-media` must be the export in `/proc/self/mountinfo` and a file must read; hold-taint (`epaflix.com/hold=true:NoSchedule`) any worker that fails.
2. Restore in three layers: each workload once its own storage passes (replicas, CronJob values, and remove the temporary `tdarr-node` node selector), each child Application once all its workloads are back, then Renovate (auto-merge on the recorded PRs, replicas, policy) and `app-of-apps` last. Uncordon k3s-master-52 once it is Ready and k3s-worker-62 once its root is read-write and its media read passes.
3. Before replacing a CNPG replica, the primary's `pg_stat_archiver.last_archived_time` (`cnpg_pg_stat_archiver_last_archived_time`) must be later than the time TrueNAS came back.

Measured on 2026-12-08: the patroklos shutdown took 3 min 5 s, and TrueNAS took about 100 s from start to export.

## HPE hosts in the cold

takaros and evanthoulaki are HPE ProLiant DL380 Gen9 servers with iLO 4 (`192.168.10.2` and `192.168.10.3`). They stand in an unheated garage. On 2026-12-13 both read an inlet of -3 °C, and evanthoulaki's sensor `44-Fuse`, in the power supply zone, read 127 °C or 0 °C with health Critical. The neighbouring sensors read 0 to 40 °C, so the value is bogus, most likely the sensor going below its range. The iLO logs "System Overheating (Temperature Sensor 44)" in the IML and raises the fans. The same entries appeared on both hosts on 2026-02-05.

- Thermal shutdown currently reports Disabled in the BIOS on both hosts (`ThermalShutdown`, read through Redfish). takaros logged automatic overheat shutdown starts on 2026-02-05; the setting at that time is unknown.
- Reseating the power cords and an iLO reset did not clear it. After the iLO reset the fans ran at 100% instead of 49%. The host and its guests keep running through an iLO reset.
- No Prometheus alert watches iLO sensors. The iLO has SNMP traps enabled with a destination configured, but nothing in this repo receives them.
- Decision (2026-12-13): live with the noise until it is warmer.
