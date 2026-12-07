# One k3s worker per Proxmox host

Status: draft for owner approval. Revised after council rounds 1 to 19. Decisions 1-3 and the TrueNAS pending change were settled by the owner on 2026-12-07.

## Why

Spyros wants consistency:

- one k3s worker VM on each Proxmox host,
- named after the master on that host,
- with no worker depending on another host's disk.

Today two hosts run two workers each, patroklos runs none, and worker-64 boots from evanthoulaki's SSD RAID 5 over iSCSI.

Two workers on one host go down together whenever that host reboots. These workloads spread their copies by `kubernetes.io/hostname`:

- Prometheus (`podAntiAffinity: hard`)
- Alertmanager and the Postgres pooler (hard spread)
- CNPG (`podAntiAffinityType: preferred`)

So today two copies can sit on one physical host. With one worker per host, spreading by hostname means spreading by host.

This has already broken a run. On 2026-12-04, the takaros run (`pve-auto-update-catchup.service`):

1. Drained worker-61 and evicted `postgres-cluster-1`. That pod stayed Pending, because its volume is pinned to 61.
2. Tried to evict `postgres-cluster-2` on 62. That eviction violated PDB `postgres-cluster` for 15 minutes.
3. Aborted with `draining k3s-worker-62 failed`.

Two CNPG instances on one host block that host's drain. This design ends with one instance per host.

## Current state (checked 2026-12-07)

| Host | Master | Workers | Worker disk |
|---|---|---|---|
| takaros (16 threads, 62 GB, about 50 in use) | master-51 | 61, 62 (8 cores, 22 GiB, 200G each) | `local-raid`: LVM-thin on a P440ar RAID 5 of 3 × 1.2 TB SAS HDD with a battery-backed write cache |
| evanthoulaki (16 threads, 62 GB, about 51 in use) | master-53 | 63, 65 (same sizes) | `local-raid`: same layout |
| patroklos (40 threads, 125 GB, 83 in use) | master-52 | none | — |
| shypowder (4 threads, 31 GB, 19 in use) | none | 64 (2 cores, 11 GiB, `balloon: 0`, 200G, GPU passthrough, tainted) | `ssd-raid`: evanthoulaki 3 × 240 GB SATA SSD RAID 5 over iSCSI |

Facts the phases depend on:

- **Capacity.** Pods on 61, 62, 63 and 65 request about 17.6 cores and 46-50 GiB. Two workers offer about 40.4 GiB allocatable. Each worker runs 26-40 pods, so the kubelet limit of 110 stays.
- **Schedules.**
  - `pve-auto-update.timer` is disabled on all four hosts.
  - kured reboots on Saturdays from 07:00 to 10:00 UTC. Its drain cordons the node.
  - Renovate merges some updates automatically at any hour.
  - The system-upgrade Plan `k3s-agent` (`2-k3s/maintenance/system-upgrade/plans/system-upgrade-plans.yaml`) selects every worker, with `cordon: true` and `drain: {force: true}`. Workers already upgraded carry the label `plan.upgrade.cattle.io/k3s-agent=<hash>`. On a node without that label, the controller runs an upgrade Job, and it uncordons the node when the Job ends.
  - Backup jobs start at 21:00 and 22:00 Europe/Oslo, the hosts' time zone. They often run until 00:30-02:20.
- **Hookscripts.** VMs 1062 and 1065 use `local:snippets/pin-vm-host.sh` (`1-proxmox/t3env/`). VMs 1061 and 1063 sit on node-local storage and cannot start elsewhere anyway.
- **patroklos.**
  - About 83 GB of 125 GB is in use. The new worker-62 (24 GiB) brings it to about 107 GB.
  - `iscsid.conf` has `replacement_timeout = 120` and `node.startup = manual`.
  - `pvestatd` activates every enabled storage on each cycle. For iSCSI-based storage, that logs the host in again.
  - A VM start reads `storage.cfg` before the `pre-start` hook and uses that copy to activate volumes (`PVE/API2/Qemu.pm:3673`, `PVE/QemuServer.pm:5458,5503`). A hook cannot enable a disabled storage for the start it runs in.
  - `pve-guests` force-stops a guest after its `down` timeout, 180 s by default (`PVE/API2/Nodes.pm:2435`).
  - Proxmox calls a VM's `pre-start` hookscript before it activates the VM's volumes. It writes the cloud-init drive before the hook runs.
  - Start orders: VM 1200 (TrueNAS) 50 with no `down`, VM 1052 (master-52) 100 with `down=300`, CT 1031 (PBS) 150. CT 1035 (`pihole-patroklos`) has no order, so it starts after all ordered guests.
  - It has run since 2026-11-01, so phase 2 step 10 is its first boot since the PBS hook and the `ssd-raid` session were set up. `open-iscsi.service` is enabled but did not start at that boot, so it starts at the next one. Its stop (`--logoutall`) then runs after every guest has stopped, because `pve-guests` is ordered after `lxc.service`, which is after `remote-fs.target`, which `open-iscsi` precedes.
- **democratic-csi.**
  - Its volumes live on pool `pithari`.
  - Every target uses TrueNAS initiator group 12 (`2-k3s/30.democratic-csi/helm-values.yaml:21`), with one unlabeled IQN per worker.
  - `attachRequired: true`. Storage class `truenas-iscsi` uses `WaitForFirstConsumer` and `Retain`.
  - Its node DaemonSet tolerates only `nvidia.com/gpu`.
- **`mpara-tank-lan`.**
  - raidz2 of 6 disks, 26.3T usable free.
  - `zpool status` shows checksum errors on 4 disks (5, 11, 12, 2). The 2026-12-04 scrub repaired 928K, and there are no known data errors.
  - A recursive 7-day snapshot task excludes only `pbs`, `nick-torrents`, `.system` and `media`. There is no separate log device.
  - The pool also holds the PBS datastore (`mpara-tank-lan/pbs`, 672G free under its refquota) and the CNPG backup archive (`mpara-tank-lan/minio`).
- **Media.**
  - Workers mount `192.168.10.200:/mnt/mpara-tank-lan/media` on `/mnt/k3s-media` (`defaults,_netdev,nfsvers=4.2`). `k3s-agent` does not wait for that mount.
  - `servarr-media-pv` and `holyarrs-trial-media` are hostPath `type: Directory` with no node affinity. DaemonSet `servarr/tdarr-node` mounts `servarr-media` read-write on every worker, Jellyfin mounts it on 64, and `servarr/holyarrs` and `holyarrs-trial` use the media claims too. If the NFS mount is missing, these pods write into the empty local directory, and DaemonSets ignore a cordon.
  - `192.168.10.65` is listed on three TrueNAS NFS shares: media, `pithari/paperless/data` and `pithari/immich`.
- **`local-hdd` on shypowder** already holds VM 1041 (1T) and VM 1042.
- **PBS.**
  - VM 1064 is in the 22:00 job, with backups through 2026-12-06. No restore has been tested.
  - 1062 is in the 21:00 job and 1065 in the 22:00 job.
  - `1-proxmox/pbs/prune.cfg` prunes daily and keeps 3 daily, 1 weekly and 1 monthly.
- **CNPG 1.30.2.**
  - Instances: `-1` on 61, `-2` on 62, `-11` on 63 (the primary). `latestGeneratedNode` is 11.
  - Replication is asynchronous, with zero synchronous replicas.
  - When the primary's node becomes unschedulable (a cordon or a default drain taint), CNPG switches the primary to a Ready replica on a schedulable node. A custom taint does not trigger this. `failoverDelay` is 0, and CNPG has no setting that keeps one instance from becoming primary.
  - PDB `postgres-cluster-primary` allows no evictions. The `kubectl cnpg` plugin is not installed.
  - `postgres-pooler`: 3 replicas, `DoNotSchedule` spread on hostname, default rolling update (surge 1, unavailable 0).
  - The Argo Application is named `postgres`.
- **Prometheus.** No session affinity and no Thanos, so queries alternate between the two replicas.
- **Loki** collects pod logs from every namespace, including the work namespaces.
- **PPTP CronJob.** `camping-megatv-download` selects `k3s-worker-62` as "the one node approved for the PPTP helper". It is `suspend: true`. It loads `nf_conntrack_pptp` on the host.

Node-pinned volumes the merge touches. All are `local` PVs with `storageClassName: local-path` and reclaim policy `Delete`. A PV's node affinity cannot be changed.

| Old node | Volume | Size | Copies elsewhere | Handling |
|---|---|---|---|---|
| 62 | `postgres-system/postgres-cluster-2` | 20Gi | CNPG `-1`, `-11` | CNPG rebuild |
| 62 | `observability/prometheus-...-prometheus-0` | 25Gi | `prometheus-1` on 63 | rebuild |
| 65 | `observability/storage-loki-0` | 15Gi | none | rebuild empty (decision 3), owner runs it |
| 65 | `t3code-homelab/t3code-home`, `t3code-vault`, `t3code-tailscale` | 40Gi, 1Gi, 1Gi | none | owner moves to 63, all three in one stop |
| 65 | `t3code/home-spyros` | 40Gi | none | owner moves to 63 |

worker-61's volumes (`t3code-work/*`, `postgres-cluster-1`) stay where they are.

## Target

| Host | Master | Worker | VMID | Size | Disk |
|---|---|---|---|---|---|
| takaros | master-51 | k3s-worker-61 | 1061 (kept) | 16 cores, 44 GiB, 400G | `local-raid` |
| patroklos | master-52 | k3s-worker-62 | 1062 (new VM) | 16 cores, 24 GiB, 400G | thick zvol on `mpara-tank-lan`, served by TrueNAS over iSCSI |
| evanthoulaki | master-53 | k3s-worker-63 | 1063 (kept) | 16 cores, 44 GiB, 400G | `local-raid` |
| shypowder | none | k3s-worker-64 | 1064 (kept) | unchanged, `balloon: 0` | `local-hdd` (10 TB HDD, pool `hdd`) |

- **worker-65** (VM 1065) goes away.
- **Memory.** Workers 61, 62 and 63 get `balloon` equal to `memory`.
- **Zone labels** stay `topology.kubernetes.io/zone=<host>`. The new worker-62 gets `topology.kubernetes.io/zone=patroklos`.
- **Placement.**
  - CNPG: one instance each on 61, 62 and 63.
  - Prometheus: `prometheus-0` on 61, `prometheus-1` on 63.
  - General-workload volumes with a single copy: on 61 or 63. The GPU apps' volumes stay on 64.
- **Capacity.** With one HP down, the other HP worker plus worker-62 offer about 62 GiB against about 50 GiB of requests.
- **Pooler.** With three general workers, the pooler rolls out with `maxSurge: 0, maxUnavailable: 1`. One pod per worker leaves no room for a surge pod.
- **Rule for worker-62.** It holds only volumes that have a copy on another host. In practice that means only `postgres-cluster-*`.
  - Losing `mpara-tank-lan` loses worker-62's disk, the PBS datastore and the CNPG archive together. The database then recovers from the live instances on 61 and 63, minus any transactions that had not yet replicated.
  - It is checked after phase 2, before 65 retires, and at handback. `1-proxmox/patroklos/README.md` records it: future single-copy `local-path` workloads exclude `k3s-worker-62`.
- **The CNPG primary runs on 62 at times.** Any cordon of the primary's node (kured, auto-update) or any failover can promote the instance on 62. `README.md` records how to move it back: cordon 62, run the primary check for 62, uncordon. If 62 holds the primary and TrueNAS stalls, commits stall or fail on 62, because stuck storage does not trigger a failover.
- **No backup job for the new 1062.** It holds no unique data, a backup would sit on the same pool, and phase 2 can rebuild it.
- **Media mount guard on every worker.** `k3s-agent` gets a drop-in with `StartLimitIntervalSec=0` under `[Unit]`, and under `[Service]` an `ExecStartPre` that:
  - reads `/proc/self/mountinfo`, so a hung hard mount cannot block it,
  - passes if `/mnt/k3s-media` is mounted as `nfs4` from `192.168.10.200:/mnt/mpara-tank-lan/media`,
  - fails without mounting if anything else is mounted there,
  - otherwise runs `timeout -k 5 60 mount /mnt/k3s-media`, then repeats the same check and fails unless it passes,
  - logs each result with `logger -t k3s-media-guard`.

  With the existing `Restart=always`, the agent retries every 5 s and starts no pod before the NFS mount. After a site power cut, the workers wait for TrueNAS on their own. If the pool is down for longer than the owner accepts, workers that reboot stay out of the cluster. Owner-only fallback: stop the media consumers and pause their automation, then remove the drop-in on a recovery worker.

  "The NFS check" below means this same check.
- **Rule for the agent.**
  - It does not list `/var/lib/rancher/k3s/storage` or `/var/lib/rancher/k3s/moved` on the nodes that hold `t3code-work` volumes or the legacy t3code home: 61 and 65 now, also 63 from phase 3 step 3 until VM 1065 is destroyed, then 61 and 63.
  - It does not open any directory of a `t3code-work`, `t3code` or `t3code-homelab` claim, or of `observability/storage-loki-0`.
  - It does not copy Loki data, and it does not back up VM 1065.
  - Its pod queries go namespace by namespace and skip `t3code-work` and `mcp-hub-work`. It never runs `kubectl describe node` or a pod query filtered only by node. Its PV and VolumeAttachment checks drop entries whose claim is in one of the two work namespaces before printing. For a VolumeAttachment, the claim comes from its PV's `claimRef`. The owner checks those two and reports only pass or fail.
  - On workers it does not read the `k3s-agent` journal or `systemctl status k3s-agent`, and does not run `crictl`, because they name pods of every namespace. This includes 62. It uses `systemctl is-active`, `journalctl -t k3s-media-guard` and namespaced queries. The owner reads any unfiltered output and reports pass or fail.
  - The owner runs every node drain, because `kubectl drain` lists the pods of all namespaces on the node.
  - The agent never runs commands from the repo with `-A` as written (`primaries_moved` in `pve-auto-update.sh`, the PVC listing in `README.md#storage-maintenance`). It uses the namespaced versions in this doc instead.

## Approaches

Decided with the owner:

- **One worker per host** instead of two per HP. This makes hostname spreading mean host spreading, and it removes the cause of the 2026-12-04 drain failure.
- **A worker on patroklos.** Without it, one HP carries every workload while the other reboots. Its disk options:
  - `rpool`: rejected. master-52's etcd stalled there (`1-proxmox/patroklos/README.md`).
  - `ssd-raid` from evanthoulaki: rejected. It keeps the cross-host dependency.
  - New local disks: not possible now.
  - **Chosen:** a zvol on the TrueNAS media pool `mpara-tank-lan`, shared over iSCSI. The owner ruled on 2026-12-07 that the checksum errors do not block this, so the `pithari` fallback is rejected. The zvol must sit outside any encrypted dataset, so 62's boot does not depend on loading keys; the `mpara-tank-lan` root is not encrypted.
- **worker-64's disk:** the 10 TB HDD (`local-hdd`), because its data can be rebuilt from backup. The Intenso boot SSD was the other single-disk option.
- **Names** follow the host's master: 51→61, 52→62, 53→63. shypowder has no master and keeps 64.
- **The SSDs** stop being used. The array itself stays in place.

## Placement method

**Tools:**

- **Hold taint** `epaflix.com/hold=true:NoSchedule`. It keeps new pods off a node without moving the CNPG primary. DaemonSet pods already running stay where they are.
- **Cordon.** Use it only on a node that is about to be drained, or that has no CNPG primary.

**Rules:**

- Never cordon the primary's node unless the primary should move.
- Pause Renovate before the first hold taint of a step and before phase 3 step 4.1. Restore it after the last hold of that step is removed, or after phase 3 step 4.5. In between, merge nothing apart from the two-pin PR in phase 3 step 4.3. Phase 2 step 10 has its own Renovate pause; its hold on 62 (step 10.9) is exempt, because 62 is out of service then. A DaemonSet pod replaced during a hold cannot return to the held node, and Renovate rewrites both t3code `statefulset.yaml` files.
- **Pausing Renovate** means:
  1. Pause `app-of-apps`, then `renovate`, with the read-backs from method step 1. Both self-heal.
  2. Record Deployment `renovate`'s replica count, scale it to 0 and read back that no pod is left. This record is the one restored; later replica captures skip Renovate.
  3. Record which open PRs have auto-merge on, disable it on all of them (GitHub merges armed PRs on its own), and read back that none has it on.

  Restore in reverse: auto-merge on the recorded PRs only, then the replica count, then the policies. If the pause overlaps the t3code window or phase 2 step 10, restore `app-of-apps` only after both are done. The `renovate-kick` workflow fails on merges while Renovate is stopped; that is expected.
- One-node placements (phase 1 steps 2-3, phase 3 step 2) need room on the target node for the new pod (about 500m and 2Gi). The owner checks this before the cordon and holds are applied, counting the work-namespace pods the agent cannot see, and reports pass or fail. If room is short, the owner moves stateless pods while other workers can still take them, then checks again. Do not delete the replica's claim until it passes.
- When pauses nest (the Renovate pause with the t3code window or with phase 2 step 10), the first recorded policy is the one restored.
- Right before deleting a CNPG instance, confirm it is a replica. If it is the primary, stop.

**To delete an instance or a Prometheus replica:**

1. Request deletion of the PVC with `--wait=false`.
2. Delete the pod.
3. Wait until the replacement pod and PVC exist on the intended node.

Never remove the `pvc-protection` finalizer.

## Method: move a `local-path` volume

Only the owner runs moves. The plan turns this method into one script. The script refuses PVs in `t3code-work`, and it runs every pipeline with `set -euo pipefail`, in the remote shells too.

The unit is one workload: every claim its pods mount moves in the same stop. Apply steps 2, 4 and 5 to each claim, and steps 1, 3 and 6 once.

1. **Pause Argo.**
   - Record the live sync policies of `app-of-apps` and the owning Application.
   - Pause `app-of-apps`, wait until its running operation (if any) has finished, and read its policy back as paused. A running parent sync can re-enable a child.
   - Then pause the owning Application, wait for its operation to finish, and read back both policies as paused before anything is scaled down.
   - For t3code, record the `suspend` value of each idle-rollout CronJob, suspend it and wait for any active Job to finish, as M4 in `2-k3s/13.t3code/env/isolated-runtime.md` describes.
2. **Retain the source.** Patch the source PV to `persistentVolumeReclaimPolicy: Retain` and read it back. Do this before any scale-down.
3. **Stop the writer.** Record its replica count, scale it to 0 and wait for the pod to exit.
4. **Copy.** Copy the exact source directory, taken from the PV's `local.path`, into a new, empty `/var/lib/rancher/k3s/moved/<ns>_<pvc>` on the target:

   ```sh
   ssh <src> 'sudo tar -C <dir> --sparse --numeric-owner --xattrs --xattrs-include="*" --acls -cf - .' | ssh <dst> 'sudo tar -C <target> --numeric-owner --xattrs --xattrs-include="*" --acls -xpf -'
   ```

   Then compare two manifests, run with `sudo` inside the directory on both nodes:
   - `find . ! -type s -printf '%y %m %U:%G %l %p\n' | LC_ALL=C sort | sha256sum` (types, modes, owners, links, empty directories; tar skips sockets)
   - `find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum` (contents)

   Any failure or mismatch stops the move. The writer stays at 0 and the source stays retained.
5. **Bind.**
   1. Create a static PV: `local` at the target directory, node affinity to the target node, `storageClassName: local-path`, `Retain`, size and access mode equal to the claim's, and `claimRef` to the claim's namespace and name, so no other claim can take it.
   2. Delete the old claim if it still exists.
   3. Create the claim with `kubectl create`, not `apply`, from its Git manifest or the StatefulSet's claim template, with `spec.volumeName` set to the new PV. `apply` would record `volumeName` in its annotation, and the later Argo sync would then try to remove it from a bound claim.
   4. Wait until it is `Bound` to that PV.
6. **Restart.** Merge the node pin change if there is one.
   - For the t3code StatefulSets (`OnDelete`), keep `app-of-apps` paused. The owner syncs only the child Application at the merged revision, so the pin and the replica count arrive together. Do not use the input-rotation step that syncs `app-of-apps`, because it reapplies the parent's Git policy.
   - Otherwise, if the pod has a node pin, sync the owning Application at the merged revision and check that the live pin names the target node before scaling up.
   - Without a pin, scale back to the recorded replica count. The PV's node affinity places the pod.

   Check the new pin, the bound claims and a Ready pod on the target. Then restore the recorded idle-rollout `suspend` values and the recorded policies, the owning Application first and `app-of-apps` last, and check that the app reads its data.
7. **Clean up.** Delete the old `Released` PV object. Its directory stays on the old VM until the owner approves destroying that VM.

## Phase gates

**At every phase boundary:**

- Renovate is not paused, unless a hold or the t3code window is in progress.
- `/etc/pve/auto-update/` on every host holds no `pending-*` file and no `lock`. `pve-auto-update-boot.service` is enabled and would uncordon a host's nodes after a reboot if one existed.
- Root of worker-65 has at least 30G free during phases 1 and 2. It takes old 62's pods, 61's pods during its reboot, and `-12`.
- `pve-auto-update.timer` is disabled on all four hosts. After phase 5 the owner may re-enable it on takaros, evanthoulaki and shypowder. It stays off on patroklos until the updater follows `README.md#storage-maintenance`, because a patroklos reboot takes TrueNAS down. The `failed` marker from 2026-12-04 in `/etc/pve/auto-update/` blocks every rotation until it is removed, so re-enabling includes removing it.
- All nodes are Ready. Kept workers have no cordon and no hold taint, unless a step says otherwise.
- The only Pending pods are those that were Pending before the phase. The owner checks the two work namespaces and reports pass or fail.
- CNPG reports 3 of 3 instances healthy and streaming, and both Prometheus replicas are Ready.
- No PV of any status and no VolumeAttachment names a deleted node.

**Before each drain, reboot, disk move, copy or delete:**

- It can finish, or reach a safe stop, before 21:00 Europe/Oslo and before the kured window. If it cannot, for example a long disk move or backup, the owner pauses the overlapping schedule first. The one exception is the loaded fio run in phase 2 step 8.
- No `vzdump` task is running on any host. This is the same check as `backups()` in `1-proxmox/auto-update/pve-auto-update.sh`.

**Primary check for node X:** `kubectl -n postgres-system get pods -l cnpg.io/instanceRole=primary -o wide` shows one Ready primary that is not on X, and `kubectl -n postgres-system get clusters.postgresql.cnpg.io` reports a healthy cluster.

**Before any drain:** cordon the node, and wait until the primary check for that node passes.

**After any reboot of a worker:** run the NFS check before uncordoning.

**Worker-62 rule check** after phase 2, before phase 3 step 5, and at handback: the only PVs with node affinity to `k3s-worker-62` are `postgres-cluster-*`. Claims in the two work namespaces are filtered out before printing, and the owner checks those. If the check fails, move or rebuild the offending volume before going on.

**kured.** It blocks reboots while `K3sNodeCordoned` fires, so the long cordons of old 62, 65 and the new 62 pause kured across the cluster. That is expected.

**Pinned pods under a hold.**

- The agent's pod and the legacy `t3code` pod are pinned to 65 until phase 3 step 4. The work runtime is pinned to 61.
- If one of these pods restarts while its node has a hold taint or a cordon, it stays Pending. That can happen in phase 1 steps 2-3 and phase 3 steps 2-4.
- A media hold from phase 2 step 10.9 is different: it comes off only when that worker's NFS check and media read pass, after any fix the owner chooses, also when a pinned pod is Pending there.
- For a placement hold, the owner first finishes the current placement from an independent session, and checks the replacement PV's node affinity. Only then does the owner remove the hold or the cordon.
- If the placement cannot finish, stop rather than reopening the node.
- If a retirement cordon (old 62 in phase 1, 65 in phase 3) was lifted this way, cordon the node again and run the primary check before the next step. In phase 3 the owner may go straight to step 4 instead.
- The idle-rollout Jobs copy the StatefulSet affinity. While 65 is cordoned or held, their pods sit Pending for up to 240 s and then fail. This is expected and does not trip the Pending gate.

**Expected placement:**

| After | CNPG | `prometheus-0` | Notes |
|---|---|---|---|
| start | 61, 62 (old), 63 primary | 62 (old) | two instances on takaros |
| phase 1 | 61, 63 primary, 65 | 61 | two on evanthoulaki, so do not reboot it until phase 3 |
| phase 2 | same | 61 | from here, only `postgres-cluster-*` PVs may sit on `k3s-worker-62` |
| phase 3 | 61, 62, 63; primary on 61 | 61 | one instance per host |

During one `qm reboot` of 61 or 63, pods that don't fit on the remaining workers stay Pending until it is back. This is accepted.

## Phases

### Phase 0: preconditions

1. **Restore test of 1064:**
   1. Restore the latest backup with `qmrestore --unique` to a spare VMID on `local-hdd`.
   2. Before the first boot, use `qm set` to:
      - delete `hostpci0`,
      - set `onboot 0`,
      - rename it `restore-test-1064`,
      - set `link_down=1` on `net0` and `net1`,
      - set memory to 4096.
   3. Boot it and check, through `qm guest exec` (both NICs are down):
      - The Jellyfin and Open WebUI databases open read-only with `python3` (`sqlite3.connect('file:...?mode=ro', uri=True)`), `PRAGMA integrity_check` returns `ok`, and a users table has rows. The check prints only the row count.
      - The llama-server model file matches the SHA-256 in `2-k3s/32.ai/README.md`.
   4. Destroying the test VM needs the owner's yes.
2. **Decided:** `mpara-tank-lan`'s checksum errors do not block phase 2.
3. **Owner:** confirm that no workload in `t3code-work` or `mcp-hub-work`, CronJobs included, uses `truenas-iscsi`, NFS or the media hostPath. If one does, the owner stops it and restores it around phase 2 step 10.
4. **Repo:** merge the pooler `deploymentStrategy` change.
5. **Media mount guard:** install the drop-in on 61, old 62, 63, 64 and 65, then `systemctl daemon-reload`, without a restart. It takes effect at each worker's next agent start. Prove it once with `systemctl restart k3s-agent` on old 62 (pods keep running) and check the guard's log.
6. **Timing:** record llama-server's model load time on the SSD, from container start to the first passing startup probe.

### Phase 1: takaros, merge old 62 into 61

1. **Grow the 1061 and 1063 disks** to 400G online (`qm resize`, `growpart`, `resize2fs`). 63 is at 80% and takes old 62's pods. Memory and cores stay unchanged for now.
2. **CNPG `-2` → 65:**
   1. Cordon 62. It holds a replica.
   2. Hold-taint 61 and 63.
   3. Delete `-2` with the placement method. CNPG builds `-12`, and 65 is the only node it can use. 65 has about 51G free, and the CNPG data is about 3.8G.
   4. Wait for 3 of 3 healthy, then remove the hold taints.
3. **`prometheus-0` → 61:**
   1. Hold-taint 65. 62 is still cordoned from step 2, and anti-affinity excludes 63.
   2. Delete `prometheus-0` with the placement method while old 62 is still Ready, so local-path removes its directory.
   3. Wait until it is Ready with its PV bound to 61, then remove the hold taint.

   For the next 15 days, `prometheus-0` starts empty, and queries alternate between a full replica and an empty one. This is accepted.
4. **Retire old 62:**
   1. Confirm that no PV of any status has node affinity to it, and, after the drain below, that no VolumeAttachment names it.
   2. Record:
      - its IQN from `/etc/iscsi/initiatorname.iscsi`,
      - its `modules-load.d` and extra packages compared with 63, for the PPTP helper.
   3. Drain 62. Once no VolumeAttachment names it, `qm shutdown 1062` and `qm set 1062 --onboot 0`.
   4. Confirm again that no VolumeAttachment names it.
   5. Delete node `k3s-worker-62` and Secret `kube-system/k3s-worker-62.node-password.k3s`.
   6. Remove its IQN from initiator group 12.

   Old 62 holds no unique data at this point, so no backup of it is kept.
5. **Grow 61:**
   1. Set 16 cores, `memory 45056`, `balloon 45056`.
   2. Drain 61, `qm reboot 1061`, then uncordon after the NFS check.

   The `t3code-work` runtime on 61 restarts, so the owner picks the time and runs this drain.
6. **Destroy VM 1062** with `qm destroy 1062 --purge`, which also removes it from the 21:00 job. This needs the owner's yes, and phase 2 cannot start without it. Afterwards, drop the `1062` case from `pin-vm-host.sh` and its test. Pruning keeps the old `vm/1062` backups indefinitely, because days without backups do not count. They are never restored. Removing the group is on the owner's deletion list.

The PPTP CronJob keeps selecting `k3s-worker-62` and stays suspended. Before it runs on the new 62, the owner approves the new host, and the recorded module and package differences are applied.

### Phase 2: patroklos, new worker-62

1. **patroklos:**
   - Set `node.session.timeo.replacement_timeout = 600` in `/etc/iscsi/iscsid.conf`. It applies only to target records created later, so this comes before step 3.
   - Give CT 1035 `startup order=60`, so Pi-hole does not wait behind 1062's hook.
   - Give VM 1200 `startup order=50,down=600`. Its shutdown has never been timed, and the default 180 s would force-stop it with its pools imported.
   - Read back that the live configs of 1200 and CT 1035 show the new `startup` values, not a pending entry.
2. **TrueNAS:**
   - Create a thick 420G zvol on `mpara-tank-lan`, and exclude it from the recursive snapshot task.
   - Create an iSCSI target with extent block size 512, with its own new initiator group holding only patroklos's IQN. Do not reuse group 3 (`proxmox-servers`).
   - Confirm that the media NFS share allows `192.168.10.62`.
3. **iSCSI and Proxmox storage.** The hook owns the iSCSI session, not Proxmox.
   - Create one node record for the new target only (`iscsiadm -m node -o new -T <iqn> -p 192.168.10.200`), instead of `sendtargets` discovery, which may add a record for every democratic-csi target. `node.startup = manual` stays, so nothing logs in at boot.
   - One-time setup, by hand: log in to the target, confirm the new LUN by its stable ID and its 420G size, then create the PV and the dedicated volume group on it. Proxmox creates a volume group only when `base` is set (`LVMPlugin.pm:936-963`), so it will not do this.
   - Add only an `lvm` storage (`vgname`, `nodes patroklos`, no `base`, not shared), and no `iscsi` storage. `pvestatd` then has no target to log in to.
   - Check that the volume group has at least 400G free. Keep this session for step 5, which logs it out before the first start.
4. **Hookscript `local:snippets/wait-truenas-lun.sh`,** based on `pbs-datastore-hook.sh` on patroklos. It logs every action with a timestamp under its own `logger` tag.
   - **pre-start,** for up to 600 s:
     1. Wait for `192.168.10.200` ports 3260 and 2049.
     2. Log in to the target with `iscsiadm`. An existing session counts as success.
     3. Wait for the expected volume group, rescanning the session in the loop.

     On timeout or any failure after a login, run the post-stop block, then exit non-zero and log the reason.
   - **post-stop,** which runs while TrueNAS is still up, because 1062 stops first. Each command runs under `timeout -k`:
     1. `vgchange -an` the volume group.
     2. Only if no logical volume in that group is active: log out of this target only (`-T <iqn> -p 192.168.10.200`, never `--logoutall`), then check that no session remains. Otherwise keep the session, because logging out would pull the device from under an active volume. Log the failure. The owner resolves it with TrueNAS still up before any outage.
     3. Log every result.

     This keeps the host from holding a session to a stopped target, which could hang its shutdown. The PBS hook does the same for its NFS mount. Ordering rests on code: `post-stop` runs inside the stop task (`QemuServer.pm:6073`), and `stopall` waits for each order group (`Nodes.pm:2419,2463-2470`). This holds only while `/run/qemu-server/force-legacy-cleanup` is absent; with it, `post-stop` runs from `qm cleanup` outside the stop task.
   - **The ordering is a fallback, not the procedure.** `post-stop` runs without `stop_on_error` and a hook failure only warns (`GuestHelpers.pm:117`), so `stopall` can stop TrueNAS after a failed logout. Some failure paths also skip `post-stop` (`QemuServer.pm:5571,5702`), and host shutdown skips a stopped VM (`Nodes.pm:2331`).
   - **Manual checks, before every planned patroklos reboot and every TrueNAS-only stop.** After phase 2, start with the README order for 62: cordon it, run the primary check for 62, drain it. Then:
     1. Shut down 1062 while TrueNAS is up. The owner checks that 1062 is stopped, its volume group is inactive and no session to the target remains. If one does, clean up while TrueNAS is still up.
     2. Let running PBS jobs finish, stop CT 1031 while TrueNAS is up, and check that its host NFS mount (`/mnt/pbs-datastore`) is gone. Its own hook can exit with the mount still in place. Start CT 1031 again only after its export is back.
     3. Only then stop TrueNAS or reboot. After a `qemu-server` upgrade this is the only safe path. Nothing reboots patroklos unattended: auto-update stays off there, kured reboots only VMs, and a power cut skips shutdown.
5. **VM 1062 `k3s-worker-62`:**
   - 16 cores, `memory 24576`, `balloon 24576`.
   - 400G disk as `scsi0` on `virtio-scsi-pci`, like 1063, on the new storage, `discard=on`. Cloud-init drive on `local-zfs`.
   - Addresses `192.168.10.62` and `10.0.0.62`. `agent: enabled=1,freeze-fs=0`.
   - `onboot 1`, `startup order=200,down=300`, the new hookscript, no `pin-vm-host`. Without `down`, `pve-guests` force-stops it after 180 s.
   - Cloud-init `ciuser` and `sshkeys` copied from 1063, so the SSH work below can log in.
   - Allocate the disk while the one-time session from step 3 is logged in. Then deactivate the volume group and log out before the first start, so the first start tests the hook's login.
   - The builder picks how to get the Ubuntu 24.04 cloud image onto patroklos, because template 9000 is on takaros `local-raid`.
6. **Host key,** before any SSH work:
   1. Read the SSH fingerprint from the VM console.
   2. The owner replaces the old `k3s-worker-62` key in the agent's `known_hosts`.
   3. Update `2-k3s/40.homelable/homelab-known-hosts.yaml:24`.
7. **Node setup,** copied from worker-63:
   - The agent setup in `README.md:36`: the k3s version from the `k3s-agent` Plan's `spec.version` (today `v1.36.5+k3s1`), `--node-ip 10.0.0.62 --flannel-iface eth1`, the kubelet args, `registries.yaml` and `/etc/k3s-resolv.conf`. The `k3s-agent` Plan freeze starts here: record `spec.version` and `latestHash`. From then until 62's final uncordon, the owner merges no change to the Plan. Run the installer with `INSTALL_K3S_EXEC='agent --node-ip 10.0.0.62 --flannel-iface eth1'`, `INSTALL_K3S_SKIP_START=true` and `INSTALL_K3S_SKIP_ENABLE=true`. It creates `k3s-agent.service` and rewrites its env file, so copy the env file only after the installer has run.
   - `open-iscsi` with `replacement_timeout = 600`.
   - `nfs-common` and the `/mnt/k3s-media` fstab line. Run the NFS check, then read a known media file.
   - The media mount guard drop-in.
   - A udev rule that sets the root disk's SCSI `device/timeout` to 600 s, so a TrueNAS stall up to the host's recovery timeout waits instead of turning into I/O errors.
   - `/etc/sysctl.d/99-k3s.conf`, `99-inotify.conf`, journald `SystemMaxUse=500M`, `qemu-guest-agent`.
   - The `52unattended-upgrades-homelab` drop-in from `2-k3s/28.kured/node-apt/`, installed on the new 62 by hand. Do not rerun `apply.sh`, which installs on every node.
   - The homelab scanner, as `1-proxmox/homelab-scan/README.md` describes.

   Compare files with `diff`, except `k3s-agent.service.env`, which holds `K3S_TOKEN`. The owner copies that file host to host with `sudo install -m 600 /dev/stdin <path>`, compares it by `sha256sum` only, confirms that it sets only `K3S_URL` and `K3S_TOKEN` (variable names only), and reports only success or failure.

   Once `iscsid` has started, read the guest IQN and add it to initiator group 12.

   **Hook test,** after this setup, with TrueNAS running. Record whether `/run/qemu-server/force-legacy-cleanup` exists. If it does, run the test anyway: the step 10 reboot clears the flag. Repeat the `qm reboot 1062` part in step 10.9, and treat the worker gate as failed until that repeat passes. Do not reboot patroklos for this outside step 10. The test is one `qm shutdown 1062` plus `qm start 1062`, and one `qm reboot 1062`. Both must succeed on the first attempt with nobody stepping in. After the shutdown, the volume group is inactive and no session remains; if the flag exists, wait for the hook's logout log line before judging, and stop with TrueNAS still up if it times out. Only then `qm start`. For the reboot, the hook log must show the logout before the next login. This is the test of the shutdown side.
8. **Disk test.**
   - Run `fio` (`--fsync=1`, `--time_based --runtime=300`) against a 2 GiB test file at `/var/tmp/fio` on 62 and on 61, with the same settings, never on a raw device. Delete the file afterwards. The owner picks the time of the run on 61, which holds a CNPG instance and the work runtime.
   - Run it once idle, outside the backup windows. Run it once more on 62 during the real 21:00 job, and check that the job is still running when fio ends. 62 has not joined yet, so this is the one step allowed inside the window.
   - Report the p99 fsync latency.

   The numbers are recorded for reference. Decision 2 is already accepted, so they do not gate phase 3.
9. **Join:**
   1. Check that the installed k3s version equals the Plan's `spec.version` and that `latestHash` has not changed since step 7. Then put these in the agent's start config and run `systemctl enable --now k3s-agent`:
      - `--node-label topology.kubernetes.io/zone=patroklos`,
      - `--node-label plan.upgrade.cattle.io/k3s-agent=<hash>`, with the hash from `kubectl -n system-upgrade get plan k3s-agent -o jsonpath='{.status.latestHash}'`, so the upgrade controller skips the node,
      - `--node-taint epaflix.com/bootstrap=true:NoSchedule`.
   2. Once it registers, confirm no Job for `k3s-worker-62` exists in `system-upgrade`. Cordon 62, then remove the bootstrap taint, so DaemonSets start.
   3. Remove `--node-taint` and the `plan.upgrade.cattle.io/k3s-agent` label from the agent's start config, and keep the zone label. k3s rewrites start-config labels at every agent start, so a stale hash would trigger a new upgrade Job after the next Plan change. Restart `k3s-agent` once. Then confirm the label still equals `latestHash`, no Job exists, and `systemctl is-enabled k3s-agent` says `enabled`.
   4. Wait for the democratic-csi node pod on 62.
   5. Run test pods with `nodeSelector: kubernetes.io/hostname: k3s-worker-62` and a toleration for `node.kubernetes.io/unschedulable:NoSchedule`. Check:
      - DNS and an image pull.
      - A fresh `truenas-iscsi` claim.
      - An inline `nfs:` volume of `192.168.10.200:/mnt/mpara-tank-lan/media`, `readOnly: true`.
   6. Patch the test iSCSI PV to `Delete`. Delete the test pods and wait until the volume is detached, then delete the test claim.

   62 stays cordoned until step 10 passes.
10. **Acceptance: one supervised reboot of patroklos.** TrueNAS goes down with the host. These steps replace the shell block in `README.md#storage-maintenance` for this reboot. That block hardcodes `scale 1` and a final `app-of-apps` policy, which may differ from the live state.

    This tests the planned-reboot procedure and the unattended start of 1062 after the host boots. Three gates are separate:
    - **Storage gate** (step 10.9, storage items): each consumer comes back once the storage it uses passes.
    - **Host gate** (step 10.8 criteria and step 10.9 host items): must pass before phase 3. If it fails, fix the cause and repeat step 10.
    - **Worker gate:** 62 is uncordoned only if:
      - neither 1062's shutdown in 10.6 nor the host shutdown in 10.8 needed corrective action,
      - the worker items pass,
      - and, if `force-legacy-cleanup` existed at step 7, the repeated `qm reboot 1062` in step 10.9 passed.

      Otherwise 62 stays cordoned and phase 3 does not start. Fix the cause, then repeat step 10.

    Repeats: on a repeat of step 10, keep the values recorded the first time for everything still paused, and record fresh values only for resources already restored. Everything is restored before phase 3.

    Access: before the outage, the owner confirms SSH or console access that does not depend on Vaultwarden or the agent's pod, and runs any recovery that needs credentials. Vaultwarden stops with the consumers, so `vault run` fails, and an agent pod that restarts has no SSH keys. The agent does not cache or export secrets.
    1. Pause Renovate fully, as defined in the placement rules. Then build the list of `truenas-iscsi`, NFS and media hostPath consumers from workload specs, CronJobs included, namespace by namespace, skipping the two work namespaces. For each, record its owning Application (or none, as for `holyarrs-trial`, whose recorded replica count is then the only way back) and CronJobs.
       - Include at least Jellyfin, `tdarr-node`, `qbt-temp-residue-check`, `paperless-backup`, `paperless-share-lists`, `vaultwarden-backup`, and the suspended `gntm-star-download`, `first-dates-star-download` and `camping-megatv-download` (owned by `maintenance`). The spec scan finds the rest.
       - The README list misses `immich`, `renovate`, `holyarrs-trial`, `servarr/holyarrs`, `immich-machine-learning` and `paperless-embed`.
       - The owner confirms that the keys of `pithari/k8s`, `pithari/paperless` and `pithari/immich` can be loaded without Vaultwarden, because Vaultwarden is one of the consumers.
    2. Record the running host kernel against the next-boot kernel. Record `qm pending` for every patroklos VM and `pct pending` for every container, and decide each pending change on purpose, so the reboot changes nothing by accident. A change that needs a restart is applied by this reboot, never by an earlier restart of TrueNAS (VM 1200 has `agent: enabled=1,freeze-fs=0` pending; it is applied by this reboot, matching the other VMs' `freeze-fs=0` from `1-proxmox/pbs/README.md:3`). Record the live sync policies of `app-of-apps` and of those Applications, the CronJobs' `suspend` values, and `tdarr-node`'s node selector. Pause `app-of-apps` first, wait for its operation to finish and read its policy back, then pause the Applications the same way. Suspend their CronJobs. Then build the consumer list again from live specs; a new consumer goes through the same stop before the shutdown.
    3. Wait until no Job of theirs is unfinished, manual runs included. `vaultwarden-backup` scales Vaultwarden back up when it exits.
    4. Record each consumer's replica count (Renovate's comes from its pause record). Scale the consumers to 0, and give `tdarr-node` a non-matching node selector.
    5. For any work-namespace match, the owner pauses its child Application and CronJobs, waits out running syncs and Jobs, stops it, keeps it paused until the storage it uses passes the step 10.9 storage gate, and reports pass or fail. Then wait until every listed consumer pod has exited, and confirm that no VolumeAttachment remains.
    6. Cordon and drain master-52's node and 62. Run the manual checks from step 4: shut down 1062, stop CT 1031, check both. If `force-legacy-cleanup` exists, `post-stop` runs after the stop task returns, so wait for the hook's logout log line before judging the 1062 check.
    7. Confirm that no `vzdump` is running and no `pending-*` file or `lock` exists in `/etc/pve/auto-update/`. Record whether `/run/qemu-server/force-legacy-cleanup` exists; the manual checks cover this reboot either way. The owner checks workload specs and unfinished Jobs in the two work namespaces once more. A new match sends the procedure back to step 5.
    8. Reboot. Record the total shutdown time and which units waited. At the first step 10 shutdown, `open-iscsi` is inactive, so the `ssd-raid` session may hold the shutdown up to about 120 s after the units stop; that is not a hang. On a repeat, record the actual state. Shutdown has a 30-minute deadline (`reboot.target` `JobTimeoutSec`, then `reboot-force`). It must finish without manual action and without any unit hitting its stop timeout. The task log must show that 1200 shut down cleanly. A forced stop of any guest at its `down` timeout (300 s for 1052, 600 s for 1200) is a failure, even if the guests boot afterwards.
    9. After boot, check:
       - **Storage items:** `pithari` and `mpara-tank-lan` are ONLINE, and `keystatus` is `available` for `pithari/k8s`, `pithari/paperless` and `pithari/immich`. The Immich and Paperless NFS exports are reachable. On the primary, `pg_stat_archiver.last_archived_time` (Prometheus: `cnpg_pg_stat_archiver_last_archived_time`) is later than the time TrueNAS came back, and `last_failed_time` is `NULL` (exporter: `-1`, no failure recorded) or earlier than `last_archived_time`. On an idle primary the owner may write a small WAL record, then force a WAL switch and wait for a fresh archive. The `ContinuousArchiving` condition alone does not prove this, because it only changes on a flip. Phase 3 does not replace a replica before this passes. Before iSCSI consumers come back, `2-k3s/30.democratic-csi/test/iscsi-smoke.yaml` attaches, writes and reads once, cleaned up as in step 9.6. Before media writers come back:
         - Put the hold taint on 62. It stays until 62's worker items pass, because those include 62's media read on its final boot. `tdarr-node` tolerates only `nvidia.com/gpu`, so the hold keeps it and the `tdarr` server off 62 even after `servarr` self-heals.
         - On 61, 63, 64 and 65, the NFS check passes and a known media file reads. A worker that fails gets the hold too, released as in "Pinned pods under a hold". A hold on any worker other than 62 keeps Renovate paused.
         - Media writers resume only on workers without a hold. A consumer whose storage fails stays paused.
       - **Host items:** CT 1031 is started again and runs with its datastore mounted, and master-52 is Ready. Record how long TrueNAS took from boot to exporting the new LUN, against the hook's 600 s budget. Record whether `ssd-raid` is active and `systemctl is-active open-iscsi`.
       - **Worker items:** 1062 starts on its own on the first attempt. If `force-legacy-cleanup` existed at step 7, run the repeated `qm reboot 1062` hook test first. Then, on the current boot of 62: on patroklos, `iscsiadm -m session -P 2` shows Recovery Timeout 600 for the new TrueNAS target (record the `ssd-raid` session's value; rediscovery may have set it to 600 too), `k3s-worker-62` is Ready with a read-write root, the NFS check passes and a known media file reads. When these pass, remove 62's hold.
    10. Restore in three layers:
        - **Workloads,** each as its own storage passes: replicas, CronJob values, and for `tdarr-node` removal of the temporary `nodeSelector` field (there is none in Git, and Argo will not remove a field `kubectl` added). The owner restores any paused work-namespace match and reports pass or fail.
        - **Child Applications,** each only once every affected workload it owns has passed. `immich`, for example, owns both an NFS and an iSCSI consumer.
        - **`app-of-apps`** last, only once every child is restored, because restoring it re-enables every child.

        Renovate comes back in the last layer, together with `app-of-apps`: once its own iSCSI claim passes, no worker other than 62 has a media hold, and every other affected child is restored, restore its auto-merges, replica count and `renovate` policy, then `app-of-apps`. 62's hold does not block it. Uncordon master-52's node once it is Ready. Uncordon 62 only when the worker gate passes.

### Phase 3: evanthoulaki, merge 65 into 63

1. Confirm that phase 2 step 10 passed. The 1063 disk already grew in phase 1.
2. **CNPG `-12` → 62:**
   1. Cordon 65. It holds a replica, so the primary on 63 stays put.
   2. Hold-taint 61 and 63.
   3. Delete `-12` with the placement method. 62 is the only node it can use.
   4. Wait for 3 of 3 healthy, one instance per host, then remove the hold taints.
3. **Disk check on 63, then rebuild Loki empty (decision 3).** It runs before step 4, so 65 still holds the legacy home.
   - First, the owner measures the exact source directories (never their parents) of the four t3code claims and checks the total against 63's free root space, with room for its running workloads and for a fresh Loki volume (up to 15Gi) in case Loki lands on 63. The agent gets pass or fail.
   - **Owner-only,** because the volume holds logs from the work namespaces: hold-taint 62, delete `storage-loki-0` with the placement method, and wait until Loki is Ready on 61 or 63. Remove the hold taint. 65 is still cordoned. The agent gets only the result and the placement. Log history from before the rebuild is lost.

   Then add a `NotIn k3s-worker-62` node affinity to the Loki values beside the chart's existing `podAntiAffinity`, so a later rebuild never lands on 62. Merge it only after Loki is Ready on its new node; merged earlier, the rollout would leave `loki-0` Pending on cordoned 65.
4. **Owner: move to 63** with the method, in one maintenance window while the agent's pod is down. First check that 63 has room:
   - CPU and memory: the moved pods request about 1.7 cores and 4.4 GiB and can run nowhere else. The owner checks this, counting work-namespace pods, and if 63 lacks room moves movable pods to 61 or 62.
   - Disk: recheck 63's free space against the bytes still to copy, with room for its running workloads.
   1. Run method step 1 for both apps before anything is merged: record the policies of `app-of-apps`, `t3code-homelab` and `t3code` and both CronJobs' `suspend` values, pause the parent and then both children with the read-backs, suspend both CronJobs and wait for any active rollout Job to finish.
   2. Run method steps 2-5 for both workloads: all three `t3code-homelab` claims, and `t3code/home-spyros`.
   3. Merge the one PR with both pins (`2-k3s/13.t3code-homelab/statefulset.yaml`, `2-k3s/13.t3code/one/statefulset.yaml`).
   4. Sync each child Application only after its own claims are bound on 63, and check its pod is Ready there.
   5. Restore the recorded CronJob and child policies, and `app-of-apps` last, only after both apps pass their data checks.
   6. Run method step 7 for the four old `Released` PV objects. Their directories stay on 1065 for the stopped-VM backup.
   7. Run the worker-62 rule check.
5. **Retire 65:**
   1. Confirm that no PV of any status has node affinity to it.
   2. Record its IQN.
   3. Drain 65. Once no VolumeAttachment names it, `qm shutdown 1065` and `qm set 1065 --onboot 0`.
   4. **Owner:** run one `vzdump` of the stopped 1065 to PBS, protect it with a note giving the cutover time, and report only its status. Writes made on 63 after the copy are not in it.
   5. Confirm that no VolumeAttachment names 65.
   6. Delete node `k3s-worker-65` and its node-password Secret.
   7. Remove its IQN from group 12. Remove `192.168.10.65` from the media, `pithari/paperless/data` and `pithari/immich` shares.
6. **Grow 63.** The owner runs this step, because it includes a drain and the agent's pod runs on 63 by now.
   1. Cordon 62 first, then 63, so the planned switchover lands on 61, which has the faster disk.
   2. Wait until the primary is Ready on 61, then uncordon 62.
   3. Set 16 cores, `memory 45056`, `balloon 45056`.
   4. Drain 63, `qm reboot 1063`, then uncordon after the NFS check.
7. **Destroy VM 1065** with `qm destroy 1065 --purge`, with the owner's yes.

### Phase 4: shypowder, worker-64 off the SSDs

Requires the phase 0 restore test to have passed.

1. Run `qm disk move 1064 scsi0 local-hdd` without `--delete`. The source stays as `unused0`. Then drop `ssd=1` from `scsi0`.
2. Drain 64 and run `qm reboot 1064`. This applies the change. Uncordon after the NFS check.
3. Check Jellyfin, Open WebUI and Immich ML.
4. Record llama-server's model load time again, from container start to the first passing startup probe, and compare it with phase 0. This is a restart timing: the host ZFS cache may still hold part of the model. Pass mark: at most 2× the phase 0 time and at most 150 s. The startup probe allows about 300 s in total (`periodSeconds: 10`, `failureThreshold: 30`).

   If it fails, the owner chooses: accept the slower load, or check free space on `ssd-raid` and copy the live disk back with `qm disk move 1064 scsi0 ssd-raid`. Do not reattach `unused0`: it is stale since step 1. Use it only if the HDD disk cannot be read, and only with the owner's acceptance of losing the writes made since the move.

   Check that Open WebUI, paperless-gpt and CLIProxy do not time out.
5. Wait for the next successful PBS backup of 1064. Removing `unused0` needs the owner's yes.

### Phase 5: retire `ssd-raid`

With the owner's yes:

1. Confirm that no VM config references `ssd-raid`, including `unused` disks.
2. Remove the `ssd-raid` and `ssd-iscsi` storages. On patroklos and shypowder, deactivate volume group `ssdraid`, log out of the target, and the owner deletes their `ssd-raid5` node records.
3. Remove the LIO target `iqn.2026-11.com.epaflix:evanthoulaki.ssd-raid5`. The SSD array stays intact.

## Repo changes

Merge each change when its phase step runs. Never merge one ahead of its step.

| Change | Merge with |
|---|---|
| `2-k3s/06.postgres/cluster/postgres-pooler.yaml`: `deploymentStrategy` with `maxSurge: 0`, `maxUnavailable: 1` | phase 0 step 4 |
| `1-proxmox/patroklos/wait-truenas-lun.sh` (new) | phase 2 step 4 |
| The media mount guard script and its `k3s-agent` drop-in (new) | phase 0 step 5 |
| `1-proxmox/t3env/pin-vm-host.sh` and its test: drop the `1062` case. The script stays for the protected 1065 backup. | phase 1 step 6 |
| `1-proxmox/pbs/jobs.cfg`: drop 1062 and 1065 | phase 1 step 6 and phase 3 step 7 |
| `2-k3s/40.homelable/homelab-known-hosts.yaml:24`: new worker-62 key | phase 2 step 6 |
| `2-k3s/13.t3code-homelab/statefulset.yaml` and `2-k3s/13.t3code/one/statefulset.yaml`: pin 63. Own PR. | phase 3 step 4, inside the owner's move window |
| `2-k3s/08.servarr/tdarr/tdarr.yaml:28` and `:201`: drop 65. `2-k3s/08.servarr/tools/manifests.test.py:114`: `range(61, 66)` → `range(61, 65)`. | after phase 3 step 5 |
| `.github/instructions/secrets.enc.yaml`: the owner drops the `k3s-worker-65` entries and replaces the old `k3s-worker-62` entries with the new worker's values (SOPS-encrypted) | after phase 3 step 7 |
| Drop worker-65 from the homelab-scan key's `from=` lists on the hosts, `2-k3s/04.coredns/configure-dns.sh:28`, `1-proxmox/pihole/dnsmasq.d/30-epaflix-lan.conf`, `1-proxmox/ssh/homelab.conf` (regenerated with `gen-homelab-ssh.py`, copies through `2-k3s/13.t3code/one/tools/sync-shared.sh`), `2-k3s/40.homelable/homelab-sync-cronjob.yaml`, `homelab-sync-network-policy.yaml:50`, `homelab-known-hosts.yaml:27` and `2-k3s/01.kube-vip/enable-embedded-registry.sh:19` | after phase 3 step 7 |
| The volume-move script | before its first use |
| `2-k3s/10.observability/loki-values.yaml`: `NotIn k3s-worker-62` node affinity | phase 3 step 3, after Loki is Ready on its new node |
| Docs: `1-proxmox/patroklos/README.md` (worker-62 disk, TrueNAS dependency, worker-62 rule; drop the "ssd-raid storage" section after phase 5), `1-proxmox/shypowder/README.md` (add the 1064 disk), `1-proxmox/pbs/README.md:3`, `1-proxmox/auto-update/README.md` (rotation without a patroklos reboot), `README.md:3`, `:18` and `:36` (zone label, node settings, the media mount guard and its fallback, moving the primary back off 62, auto-update staying off on patroklos), `2-k3s/21.tailscale/README.md:50`, `2-k3s/13.t3code/env/network-isolation.md:53`, `2-k3s/17.remote-pi/cliproxy/deployment.yaml:37` | at the end of the phase each one describes |
| `README.md#storage-maintenance`: before TrueNAS stops, cordon 62, run the primary check for 62, drain and shut down 1062, stop CT 1031, and run the manual checks (1062 stopped, VG inactive, no session; PBS host mount gone) before TrueNAS stops. After a `qemu-server` upgrade, this is the only safe way to reboot patroklos. After TrueNAS returns: `qm start 1062`, the NFS check, uncordon. After a failed start of 1062, start it again or confirm no session is left before rebooting patroklos. Add the consumer inventory with its namespace allowlist and the stop and restore order from phase 2 step 10. Replace "fetch any secret you need beforehand" with the owner-only independent-access rule from phase 2 step 10. Never stop or restart `open-iscsi` on patroklos while 1062 runs: its stop logs out every session. Replace "read-only after 2 minutes" with: iSCSI sessions use a 600 s recovery timeout, but nothing guarantees how long writes survive an outage, so consumers are still stopped before planned downtime. | after phase 2 |

Argo CD syncs manifest changes after merge. Proxmox and TrueNAS changes are live steps, recorded in the READMEs above.

## Risks

- **R1. TrueNAS dependency.**
  - worker-62's root disk stops whenever TrueNAS stops. Planned downtime shuts 1062 down first. 600 s is the iSCSI recovery timeout, not a promise of how long a stall is survived. During a stall, `pvestatd`'s LVM scan can block, so patroklos shows grey in the Proxmox GUI. The guest's SCSI timeout is raised to match, but this is untested. It affects the primary's commits when 62 holds it.
  - The media mount guard makes every worker wait for TrueNAS NFS at boot.
  - In an unplanned outage, the root may go read-only after I/O errors, and the VM then needs a reboot.
  - 62 holds the CNPG primary at times. If its pool fails then, transactions not yet replicated are lost (decision 2).
- **R2. Disk speed.** The zvol sits on raidz2 HDDs with no log device and shares them with PBS. Phase 2 step 8 measures it before CNPG moves there. The monthly scrub (last one took 33 hours) is not part of that measurement.
- **R3. worker-64 on one HDD.**
  - The disk is shared with VMs 1041 and 1042 and has no redundancy.
  - The rollback is the nightly PBS backup, which can lose up to a day of Jellyfin and Open WebUI changes.
  - Model loads get slower. Phase 0 step 6 and phase 4 step 4 measure by how much.
- **R4. Name reuse.** The new worker-62 cannot join while the old one's node object, Secret, PVs, VolumeAttachments or IQN remain. Phase 1 step 4 clears all of them, and `onboot 0` keeps the old VM down.
- **R5. Pool health and shared failure.** `mpara-tank-lan` shows checksum errors, and it also holds PBS and the CNPG archive.

## Not in scope

- Local disks for patroklos.
- Master changes.
- New uses for the SSDs.
- Kubernetes upgrades.
- kubelet `max-pods`.
- A backup job for the new 1062.
- An alert for the worker-62 rule.
- A way to pin the CNPG primary.
- Re-enabling auto-update. That is the owner's choice after this work, within the limit in the phase gates.

## Owner steps and decisions

Decided on 2026-12-07:

1. `mpara-tank-lan`'s checksum errors do not block phase 2; worker-62 goes there.
2. Accepted: worker-62 holds the CNPG primary at times. While it does, a short TrueNAS stall hangs commits, and a pool failure loses transactions that have not yet replicated.
3. Loki is rebuilt empty, not copied. It needs no copy of work-namespace logs and no room for an old log copy; the cost is the log history. The fresh volume still needs room on 61 or 63. The owner runs it.

The pending `agent: enabled=1,freeze-fs=0` change on VM 1200 is applied at the step 10 reboot.

Still open:

4. Timing, and running every node drain.
5. Confirm that no work-namespace pod uses `truenas-iscsi`, NFS or the media hostPath (phase 0 step 3).
6. The `t3code-homelab` and legacy t3code moves, and the vzdump of 1065.
7. Replacing the worker-62 key in the agent's `known_hosts`.
8. Approving the new host before the PPTP CronJob runs.
9. The media mount guard: it makes TrueNAS NFS a start dependency for every worker (see Target).
10. The other owner steps named in the phases: the `K3S_TOKEN` env file copy, the `k3s-agent` Plan freeze, the `pithari` key-load confirmation, the disk measurement on 63, the pending-change decisions on patroklos guests, and the phase 5 node-record deletion.
11. Every deletion: the restore-test VM, VMs 1062 and 1065, `unused0` on 1064, `ssd-raid`, the PBS backup group `vm/1062`, the unprotected `vm/1065` backups, and the protected 1065 backup.
