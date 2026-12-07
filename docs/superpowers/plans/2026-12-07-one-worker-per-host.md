# One k3s worker per Proxmox host implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the cluster to one worker VM per Proxmox host (61 takaros, 62 patroklos, 63 evanthoulaki, 64 shypowder) and stop using evanthoulaki's SSD RAID 5.

**Architecture:** Nine small repo PRs (A to I) carry the scripts, manifests and docs. Each merges at the phase step that needs it. Everything else is live work on Proxmox, TrueNAS and the cluster, run phase by phase with the spec's gates. Owner-only steps stay with the owner and are marked **Owner**.

**Tech stack:** bash with PATH stubs for script tests (the `1-proxmox/t3env/pin-vm-host.test.sh` style), Python `unittest` manifest tests, kustomize and Helm through Argo CD, Proxmox `qm`/`pct`/`pvesm`, TrueNAS `midclt`, `iscsiadm`, LVM.

**Spec:** `docs/superpowers/specs/2026-12-07-one-worker-per-host-design.md`. Read it with this plan. The plan names files, interfaces and order. The spec holds the reasons, the facts and the detailed sub-steps, which tasks cite by section and step number instead of repeating them.

## Global constraints

- Names and sizes from the spec's Target table: 61 and 63 get 16 cores, `memory 45056`, `balloon 45056`, 400G. New 1062 gets 16 cores, `memory 24576`, `balloon 24576`, 400G on a 420G thick zvol. 64 keeps its size and `balloon: 0`.
- New names fixed by this plan:
  - TrueNAS target `k3s-worker-62`, IQN `iqn.2005-10.org.freenas.ctl:k3s-worker-62`, own initiator group with only patroklos.
  - Volume group and Proxmox `lvm` storage id `truenas-w62`.
  - Media guard log tag `k3s-media-guard`, hook log tag `wait-truenas-lun`.
- Agent rules (spec, Target, "Rule for the agent"): no listing of `/var/lib/rancher/k3s/storage` or `/moved` on nodes that hold work volumes or the legacy home; namespaced queries only, skipping `t3code-work` and `mcp-hub-work`; no `kubectl describe node`, no node-filtered pod queries, no `k3s-agent` journal, `systemctl status k3s-agent` or `crictl` on any worker; no secret caching. The owner runs every node drain.
- Every gate in the spec's "Phase gates" section applies at every phase boundary.
- Time windows. No drain, reboot, disk move, copy or delete may overlap:
  - the PBS jobs from 21:00 Europe/Oslo until no `vzdump` runs,
  - kured, Saturday 07:00-10:00 UTC,
  - the volume backups, 02:00-03:40 UTC nightly and `backup-maintenance` Sundays 08:00 UTC (`2-k3s/_volume-backup`). This window landed after the spec; it is an addition, not a change.
- Every deletion needs the owner's yes at the time (spec, decision list item 11).
- Commits: conventional titles, no AI co-author lines, branch rebased on `origin/main` before each PR.

## Review focus

1. NFS media mount hung or slow at agent start. The guard must decide from `/proc/self/mountinfo` only and never stat the path. Pinned in Task 1 (`guard_never_touches_path`).
2. Something other than the TrueNAS export mounted at `/mnt/k3s-media`. The guard must fail without mounting over it. Pinned in Task 1 (`guard_refuses_foreign_mount`).
3. `post-stop` while a logical volume in `truenas-w62` is still active. The hook must keep the session and exit non-zero. Pinned in Task 3 (`post_stop_keeps_session_with_active_lv`).
4. `pre-start` when a session already exists (a manual login, or a failed earlier stop). It must not log in twice and must still succeed. Pinned in Task 3 (`pre_start_reuses_session`).
5. A volume copy that does not match, or a target directory that is not empty. The move script must stop with the writer at 0, the source PV on `Retain` and the old claim untouched. Pinned in Task 5 (`mismatch_leaves_source_alone`, `nonempty_target_aborts_before_copy`).

---

### Task 1: Media mount guard, pooler surge and phase 0 (PR A)

**Files:**
- Create: `2-k3s/_node-media-guard/k3s-media-guard.sh`
- Create: `2-k3s/_node-media-guard/media-guard.conf`
- Create: `2-k3s/_node-media-guard/apply.sh`
- Create: `2-k3s/_node-media-guard/k3s-media-guard.test.sh`
- Modify: `2-k3s/06.postgres/cluster/postgres-pooler.yaml` (add `spec.deploymentStrategy`)
- Modify: `.github/workflows/ci.yml` (add the test next to `bash .github/hooks/test-renovate-hold-state.sh`)

**Interfaces:**
- Produces: `/usr/local/sbin/k3s-media-guard` on each worker, exit 0 only when `/mnt/k3s-media` is mounted as `nfs4` from `192.168.10.200:/mnt/mpara-tank-lan/media`. Env overrides for tests: `MEDIA_GUARD_MOUNTINFO`, `MEDIA_GUARD_PATH`, `MEDIA_GUARD_SOURCE`.
- Produces: drop-in `/etc/systemd/system/k3s-agent.service.d/media-guard.conf` with `[Unit] StartLimitIntervalSec=0` and `[Service] ExecStartPre=/usr/local/sbin/k3s-media-guard`.
- Produces: `apply.sh <node>...` installs both on the named nodes over the homelab SSH aliases, runs `systemctl daemon-reload` without a restart, prints `<node>: ok` or `<node>: FAILED`, exits 1 if any failed. It follows the shape of `2-k3s/28.kured/node-apt/apply.sh`.

- [ ] **Step 1: Write the failing test `k3s-media-guard.test.sh`.** It stubs `mount`, `logger`, `timeout` (runs its trailing command) and puts failing `findmnt` and `stat` stubs on PATH. A temp file stands in for mountinfo. Cases:
  - `guard_passes_on_export`: mountinfo has the export as `nfs4`. Exit 0, `mount` not called, logger got tag `k3s-media-guard`.
  - `guard_mounts_when_absent`: empty mountinfo, the `mount` stub appends the export line. Exit 0, `mount /mnt/k3s-media` called once.
  - `guard_fails_when_mount_fails`: empty mountinfo, `mount` exits 32. Exit 1.
  - `guard_fails_on_wrong_source_after_mount`: the `mount` stub appends `192.168.10.200:/mnt/other` as `nfs4`. Exit 1.
  - `guard_refuses_foreign_mount`: mountinfo has an `ext4` mount at `/mnt/k3s-media`. Exit 1, `mount` not called.
  - `guard_ignores_submounts`: only `/mnt/k3s-media/x` is mounted. Treated as absent, so `mount` is called.
  - `guard_never_touches_path`: in every case above, the `findmnt` and `stat` stubs were never called.
- [ ] **Step 2: Run it and see it fail.** `bash 2-k3s/_node-media-guard/k3s-media-guard.test.sh` fails because the script does not exist.
- [ ] **Step 3: Write `k3s-media-guard.sh`.** Read the top mount's fstype and source with the awk pattern from `pbs-datastore-hook.sh` (field 5 is the mount point; fstype and source follow the `-` separator). Run the mount as `timeout -k 5 60 mount "$path"`, then check again. Log every result with `logger -t k3s-media-guard`. Then write `media-guard.conf` and `apply.sh`.
- [ ] **Step 4: Run the test and see it pass.** Same command, expect `ok:` and exit 0. Run `bash -n` on `apply.sh`.
- [ ] **Step 5: Add the pooler surge.** Set `spec.deploymentStrategy: {type: RollingUpdate, rollingUpdate: {maxSurge: 0, maxUnavailable: 1}}` in `postgres-pooler.yaml`. Check it with `kubectl apply --dry-run=server -f 2-k3s/06.postgres/cluster/postgres-pooler.yaml`, which should say `configured (server dry run)`.
- [ ] **Step 6: Add the guard test to `ci.yml`, commit, open PR A, merge when green.** The Argo `postgres` app syncs the pooler. Check that `kubectl -n postgres-system get deploy postgres-pooler -o jsonpath='{.spec.strategy.rollingUpdate}'` shows `maxSurge":0`.
- [ ] **Step 7: Live phase 0 (spec, Phase 0).**
  1. Restore test of 1064, spec phase 0 step 1. Record the two `integrity_check` results, the row counts and the SHA-256 match. **Owner** says yes before the test VM is destroyed.
  2. **Owner:** spec phase 0 step 3, the work-namespace consumer check, reported as pass or fail.
  3. Run `bash 2-k3s/_node-media-guard/apply.sh k3s-worker-61 k3s-worker-62 k3s-worker-63 k3s-worker-64 k3s-worker-65`. Expect five `ok` lines.
  4. Prove the guard once. The **owner** runs `systemctl restart k3s-agent` on old 62. Check `systemctl is-active k3s-agent` and `journalctl -t k3s-media-guard -n 3` on 62; they should show `active` and a pass line.
  5. Record llama-server's model load time on the SSD (spec phase 0 step 6).

### Task 2: Phase 1, takaros (PR B)

**Files:**
- Modify: `1-proxmox/t3env/pin-vm-host.sh` (drop the `1062` case)
- Modify: `1-proxmox/t3env/pin-vm-host.test.sh` (drop the 1062 assertions, keep 1065)
- Modify: `1-proxmox/pbs/jobs.cfg` (drop 1062 from the 21:00 job)

**Interfaces:**
- Consumes: Task 1 merged (pooler surge 0) and the phase 0 gates passed.

- [ ] **Step 1: Live phase 1 steps 1-5 (spec, Phase 1).** Run them in order, with the placement method and the owner headroom check before every hold. Record after each step:
  - step 2: `-12` Running on 65,
  - step 3: `prometheus-0` PV bound to 61,
  - step 4: no PV of any status and no VolumeAttachment names `k3s-worker-62`; old 62's IQN removed from group 12,
  - step 5: 61 shows 16 cores and 45056 in `qm config 1061`, and the NFS check passes before uncordon.

  The **owner** runs both drains.
- [ ] **Step 2: Owner yes, then destroy 1062** (spec phase 1 step 6): `qm destroy 1062 --purge`.
- [ ] **Step 3: Change `pin-vm-host.sh` and its test.** `bash 1-proxmox/t3env/pin-vm-host.test.sh` should print `ok:`. Then drop 1062 from `jobs.cfg`, and check that it matches the live `/etc/pve/jobs.cfg` on any host (`diff`).
- [ ] **Step 4: Commit, open PR B, merge when green.**
- [ ] **Step 5: Phase gate.** All spec gates pass. The placement table row "phase 1" matches live state.

### Task 3: TrueNAS LUN hookscript (PR C)

**Files:**
- Create: `1-proxmox/patroklos/wait-truenas-lun.sh`
- Create: `1-proxmox/patroklos/wait-truenas-lun.test.sh`
- Modify: `.github/workflows/ci.yml` (add the test)

**Interfaces:**
- Produces: hookscript `local:snippets/wait-truenas-lun.sh <vmid> <phase>`, used by VM 1062 in Task 4. Constants: `PORTAL=192.168.10.200`, `TARGET_IQN=iqn.2005-10.org.freenas.ctl:k3s-worker-62`, `VG=truenas-w62`, `WAIT=600`. Each can be overridden by an env variable of the same name prefixed `WTL_`, for tests. Exit 0 means ready (`pre-start`) or clean (`post-stop`). Other phases exit 0.

- [ ] **Step 1: Write the failing test.** Stubs: `nc`, `iscsiadm` (a session-state file), `vgs`, `lvs`, `vgchange`, `logger`, `sleep`, and `timeout` (runs its trailing command). Cases:
  - `pre_start_logs_in_and_waits_for_vg`: ports open, no session, VG appears after one rescan. Exit 0, exactly one `--login`, at least one `-R` rescan.
  - `pre_start_reuses_session`: the session exists already. Exit 0, no `--login`.
  - `pre_start_times_out_and_cleans_up`: ports open, VG never appears, `WTL_WAIT=0`. Exit 1, and the post-stop block ran: `vgchange -an`, then a `--logout` of this target only.
  - `pre_start_waits_for_both_ports`: port 2049 closed. Exit 1, no `--login`.
  - `post_stop_logs_out_target_only`: no active LV. `vgchange -an truenas-w62` ran, then `iscsiadm -m node -T <iqn> -p 192.168.10.200 --logout`. No `--logoutall` anywhere. Exit 0.
  - `post_stop_keeps_session_with_active_lv`: `lvs` still reports an active LV after `vgchange`. No `--logout`, exit 1, logger got a failure line.
  - `other_phases_noop`: `post-start` and `pre-stop` exit 0 and touch no stub.
  - `logs_with_tag`: every run used `logger -t wait-truenas-lun`.
- [ ] **Step 2: Run it and see it fail** (the script is missing).
- [ ] **Step 3: Write `wait-truenas-lun.sh`.**
  - Base it on `pbs-datastore-hook.sh` on patroklos: a `set -u` header, constants with env overrides, a deadline loop on `SECONDS`.
  - Port check: `nc -z -w 2 "$PORTAL" <port>`.
  - Wrap every `iscsiadm` and LVM call in `timeout -k 5 60`.
  - Do the session check with `iscsiadm -m session`, matching the IQN.
  - Check active LVs with `lvs --noheadings -o lv_active "$VG"`.
  - Document the install commands in the header, as the PBS hook does.
- [ ] **Step 4: Run the test and see it pass.**
- [ ] **Step 5: Add it to `ci.yml`, commit, open PR C, merge when green.**

### Task 4: Phase 2, new worker-62 on patroklos

**Files:**
- Modify: `2-k3s/40.homelable/homelab-known-hosts.yaml:24` (the new key)

**Interfaces:**
- Consumes: Task 3's hookscript, installed with `install -m 0755 1-proxmox/patroklos/wait-truenas-lun.sh /var/lib/vz/snippets/` on patroklos.
- Produces: node `k3s-worker-62` with `topology.kubernetes.io/zone=patroklos`, cordoned until Task 4 step 6 passes.

- [ ] **Step 1: Spec phase 2 steps 1-3.**
  - On TrueNAS, the target is named `k3s-worker-62`.
  - Create the node record with `iscsiadm -m node -o new -T iqn.2005-10.org.freenas.ctl:k3s-worker-62 -p 192.168.10.200`. Check with `-o show` that it has `node.session.initial_login_retry_max = 8` and `node.conn[0].timeo.login_timeout = 15`: the hook's 150 s login wait assumes that 120 s window.
  - After the one-time login, confirm the LUN by its ID and size (420G) before `pvcreate`, then `vgcreate truenas-w62`.
  - `pvesm add lvm truenas-w62 --vgname truenas-w62 --nodes patroklos --content images`.
  - Read back the live startup values for 1200 (`order=50,down=600`) and CT 1035 (`order=60`).
- [ ] **Step 2: Spec phase 2 steps 4-5.**
  - Install the hook.
  - Create VM 1062 with the spec's settings: `scsi0` on `truenas-w62` with `virtio-scsi-pci`, cloud-init on `local-zfs`, `startup order=200,down=300`, `hookscript local:snippets/wait-truenas-lun.sh`, `onboot 1`.
  - Allocate the disk while the one-time session is up, then deactivate the VG and log out.
- [ ] **Step 3: Spec phase 2 steps 6-7.**
  - **Owner:** replace the `known_hosts` key. Commit the key change to `homelab-known-hosts.yaml:24` on a branch for PR D.
  - Node setup from 63, following spec step 7, with these points:
    - Install the media guard with `apply.sh k3s-worker-62`.
    - Install the udev timeout rule.
    - Add the drop-in by hand.
    - The **owner** copies `k3s-agent.service.env`.
    - Add the IQN to group 12.
  - Hook test, with TrueNAS up: `qm shutdown 1062` and the checks (VG inactive, no session), then `qm start 1062`, then `qm reboot 1062` with the logout line read from `journalctl -t wait-truenas-lun`. Both must pass on the first try.
- [ ] **Step 4: Spec phase 2 step 8, fio.** Record the p99 fsync latency on 62 (idle and during the 21:00 job) and on 61. These numbers are for the record only; they do not gate anything.
- [ ] **Step 5: Spec phase 2 step 9, join.**
  - Check the k3s version and `latestHash`.
  - Start with the zone label, the plan label and the bootstrap taint. Cordon, then drop the taint.
  - Remove the plan label and the taint from the start config, restart, and check the result.
  - Run the test pods: DNS, image pull, a fresh `truenas-iscsi` claim, and a read-only `nfs:` mount.
  - Clean up in the step 9.6 order.
- [ ] **Step 6: Spec phase 2 step 10, acceptance reboot of patroklos.** Follow 10.1-10.10 as written, with these additions:
  - In 10.1, list every `backup-*` and `backup-maintenance` CronJob in the consumer namespaces (`2-k3s/_volume-backup`) as consumers.
  - In 10.3, wait for their Jobs too. A stop-mode backup Job left running would record 0 replicas in 10.4.

  Record:
  - the shutdown time and which units waited,
  - the TrueNAS boot-to-export time,
  - every gate result.

  If the worker gate fails, 62 stays cordoned. Fix the cause and repeat step 10 with the first recorded values.
- [ ] **Step 7: Open PR D with the known-hosts line and the docs from the spec's Repo changes rows that are due "after phase 2":**
  - `README.md#storage-maintenance` (replace the shell block, the secret sentence and the timeout sentence; add the `open-iscsi` warning),
  - `1-proxmox/patroklos/README.md`,
  - `1-proxmox/auto-update/README.md`.

  Merge when green.
- [ ] **Step 8: Phase gate,** plus the worker-62 rule check.

### Task 5: Volume move script (PR E)

**Files:**
- Create: `2-k3s/_move-local-pv/move-local-pv.sh`
- Create: `2-k3s/_move-local-pv/move-local-pv.test.sh`
- Modify: `.github/workflows/ci.yml` (add the test)

**Interfaces:**
- Produces: `move-local-pv.sh --ns <ns> --kind <deployment|statefulset> --name <workload> --target-node <node> --claims <c1,c2,...>`. It runs spec method steps 2-5 for every claim of one workload, then prints `replicas=<n>` for step 6. Steps 1, 6 and 7 stay in the runbook (Task 6). Exit 0 means every claim is Bound to `moved-<ns>-<claim>` on the target. Requires bash, kubectl, ssh aliases and python3 (stdlib).

- [ ] **Step 1: Write the failing test.** Stub `kubectl` and `ssh`; each records its arguments to a call log and answers from fixture files. Cases:
  - `refuses_work_namespaces`: `--ns t3code-work` or `--ns mcp-hub-work` exits 2 before any call.
  - `retain_before_scale`: the call log shows each PV patched to `Retain` and read back before the first `scale`.
  - `nonempty_target_aborts_before_copy`: the ssh stub reports a non-empty `/var/lib/rancher/k3s/moved/<ns>_<claim>`. Exit 1, no `tar` call.
  - `mismatch_leaves_source_alone`: the two manifest hashes differ. Exit 1, no `delete pvc`, no `create`, no `scale` back up.
  - `binds_with_create_not_apply`: on success, each claim was created with `kubectl create -f -` and had `spec.volumeName: moved-<ns>-<claim>`. The static PV carries `claimRef`, `storageClassName: local-path`, `Retain`, and node affinity to the target. The script waited for `Bound`.
  - `sparse_and_locale`: the source tar runs with `--sparse`, and both manifest pipelines use `LC_ALL=C sort` and `set -o pipefail` in the remote shell.
- [ ] **Step 2: Run it and see it fail.**
- [ ] **Step 3: Write `move-local-pv.sh`.**
  - Take the source node and path from each PV's `spec.nodeAffinity` and `spec.local.path`.
  - Copy with the spec's tar pipeline, then compare the two `find` manifests from the spec's method step 4.
  - Build each replacement claim from the live Bound claim (binding annotations, uid and managedFields dropped, `spec.volumeName` set), after checking that the source PV's `claimRef` names the claim and its UID. Build all of them before any claim is deleted. A Git manifest is not used: `t3code-tailscale` comes from a shared component.
  - Run with `set -euo pipefail` throughout.
- [ ] **Step 4: Run the test and see it pass.**
- [ ] **Step 5: Add it to `ci.yml`, commit, open PR E, merge when green.**

### Task 6: Phase 3, evanthoulaki (PRs F, G, H)

**Files:**
- PR F, merged inside the owner's window at step 3:
  - Modify: `2-k3s/13.t3code-homelab/statefulset.yaml` (pin `k3s-worker-63`)
  - Modify: `2-k3s/13.t3code/one/statefulset.yaml` (pin `k3s-worker-63`)
- PR G, merged after Loki is Ready on its new node:
  - Modify: `2-k3s/10.observability/loki-values.yaml`. Set `singleBinary.affinity` to the live `podAntiAffinity` plus `nodeAffinity` `kubernetes.io/hostname NotIn [k3s-worker-62]`, because setting the value replaces the chart default.
- PR H, merged after step 6:
  - Modify: `2-k3s/08.servarr/tdarr/tdarr.yaml:28` and `:201` (drop 65)
  - Modify: `2-k3s/08.servarr/tools/manifests.test.py:114` (`range(61, 65)`)
  - Modify: `1-proxmox/pbs/jobs.cfg` (drop 1065)
  - Modify: every worker-65 reference in the spec's "Drop worker-65" row, including `2-k3s/04.coredns/configure-dns.sh:28`, the homelab-scan `from=` lists, and the regenerated SSH config with its copies via `2-k3s/13.t3code/one/tools/sync-shared.sh`
  - **Owner:** `.github/instructions/secrets.enc.yaml` entries

**Interfaces:**
- Consumes: Task 4 step 6 passed (worker gate, host gate, WAL archive gate), and Task 5 merged.

- [ ] **Step 1: Spec phase 3 steps 1-2.** Move `-12` to 62 by placement, with the owner headroom check first. Record CNPG at one instance per host.
- [ ] **Step 2: Spec phase 3 step 3.**
  1. **Owner** disk check on 63.
  2. **Owner** Loki rebuild, empty, under a hold on 62.
  3. Agent: check that Loki is Ready on 61 or 63.
  4. Then PR G. Render it with `kubectl kustomize --enable-helm 2-k3s/10.observability`, check that the Loki StatefulSet shows both the `podAntiAffinity` term and `NotIn k3s-worker-62`, and merge.
- [ ] **Step 3: Spec phase 3 step 4, owner window.**
  1. Method step 1 for both t3code apps, with the read-backs, and Renovate paused.
  2. `move-local-pv.sh --ns t3code-homelab --kind statefulset --name homelab --target-node k3s-worker-63 --claims t3code-home,t3code-vault,t3code-tailscale`.
  3. The same for the legacy home: `--ns t3code --kind statefulset --name t3code --claims home-spyros`.
  4. Merge PR F, sync each child, and restore in the order the spec gives.
  5. Method step 7 for the four old PVs, with the owner's yes.
  6. Worker-62 rule check.
- [ ] **Step 4: Spec phase 3 steps 5-7.**
  - Retire 65: the **owner** takes the stopped-VM vzdump and protects it, then the agent handles IQN and NFS share cleanup.
  - Grow 63, with cordon 62 first, then 63, so the primary lands on 61. The **owner** runs the drain.
  - Destroy 1065 after the owner's yes.
- [ ] **Step 5: PR H.** Run `python3 2-k3s/08.servarr/tools/manifests.test.py -v` (expect OK) and `rg -n 'worker-65|192\.168\.10\.65' --glob '!docs/**'` (expect no matches outside fixtures). Merge when green.
- [ ] **Step 6: Phase gate.** The placement table row "phase 3" matches live state.

### Task 7: Phases 4 and 5, shypowder and the SSDs

**Files:**
- Modify: `1-proxmox/shypowder/README.md` (add the 1064 disk)
- Modify: `1-proxmox/patroklos/README.md` (drop the "ssd-raid storage" section)
- Modify: `1-proxmox/pbs/README.md:3`, `README.md:3`, `:18`, `:36`, `2-k3s/21.tailscale/README.md:50`, `2-k3s/13.t3code/env/network-isolation.md:53`, `2-k3s/17.remote-pi/cliproxy/deployment.yaml:37`

- [ ] **Step 1: Spec phase 4.**
  - Run `qm disk move 1064 scsi0 local-hdd`, drop `ssd=1`, and have the **owner** drain before `qm reboot 1064`.
  - Run the NFS check and the app checks.
  - Record the model load time and compare it with Task 1 step 7.5. If it misses the pass mark, the **owner** chooses whether to keep it or copy back.
  - Wait for the next successful 1064 backup. The owner says yes before `unused0` is removed.
- [ ] **Step 2: Spec phase 5, with the owner's yes.**
  - `grep -l ssd-raid /etc/pve/nodes/*/qemu-server/*.conf` must print nothing.
  - Remove storages `ssd-raid` and `ssd-iscsi`.
  - Run `vgchange -an ssdraid` and log out on patroklos and shypowder. The **owner** deletes the `ssd-raid5` node records.
  - Remove the LIO target on evanthoulaki.
- [ ] **Step 3: Final docs PR (PR I).** Make the doc changes listed above. Check with `rg -n 'k3s-worker-65|worker-65' README.md 1-proxmox 2-k3s --glob '*.md'`, which should print nothing that describes the current state. Merge when green.
- [ ] **Step 4: Handback.**
  - Run every spec gate.
  - Run the worker-62 rule check.
  - Confirm `pve-auto-update.timer` is still disabled on all four hosts. Re-enabling it is the owner's call, and includes removing the `failed` marker.
