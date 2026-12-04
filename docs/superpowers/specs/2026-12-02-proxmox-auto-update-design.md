# Proxmox node auto-update design

## Why

The four Proxmox nodes in cluster `e-pavli` (patroklos, shypowder, takaros, evanthoulaki) never install updates on their own. On 2026-12-02 each node had 100 to 115 pending packages, and pve-manager was at 9.2.24 or 9.2.25 while 9.3.1 was available. Spyros wants the nodes to stay current without manual work, including the reboots that kernel and QEMU updates need.

## Goals

- Every node installs all pending updates from its configured repositories, Debian and `pve-no-subscription`, with `apt-get dist-upgrade`, then reboots.
- Only one node is down at a time. A failed run stops the rotation until a human clears it.
- k3s pods move off a node's k3s VMs before the reboot and can return after it.
- Every run reports success or failure to Discord.

## Non-goals

- Moving guests between nodes. All guest disks are on node-local storage, TrueNAS uses raw disks and k3s-worker-64 has a PCI device, so guests shut down with the node and start again on boot (`onboot: 1` on all running guests).
- Updating guests. The k3s VMs already use unattended-upgrades and kured. Other guests are out of scope.
- PegaProx. It is being replaced by PDM, so nothing here depends on it.
- Prometheus metrics for this job.

## Anti-goals

- Taking two nodes down at once, which loses one more k3s master and two nodes' guests.
- Rebooting while a backup runs or while kured reboots a k3s VM.
- Rebooting a node after a failed or partial upgrade.
- Storing a new secret, such as a kubeconfig token or an SSH key, on the nodes or in Git.

## Constraints and facts

- Repositories in use are Debian trixie, trixie-updates, trixie-security and `pve-no-subscription`. The enterprise, ceph-squid enterprise and `pve-test` entries are disabled, as shown by `apt-cache policy`.
- Guests per node:
  - patroklos: TrueNAS (VM 1200, startup order 50), k3s-master-52, PBS (LXC 1031).
  - shypowder: k3s-worker-64, nick, vidar.
  - takaros: k3s-master-51, k3s-worker-61, k3s-worker-62, jump-box (LXC). Template 9000 is stopped.
  - evanthoulaki: k3s-master-53, k3s-worker-63, k3s-worker-65, pdm, pegaprox (LXC), Pi-hole (LXC).
- Rebooting patroklos takes TrueNAS down. 31 k3s volumes use `truenas-iscsi`, and the k3s nodes have `replacement_timeout = 600` s, so iSCSI I/O pauses rather than failing if TrueNAS returns within 10 minutes. patroklos took about 2 minutes to boot last time. How long TrueNAS takes to start is not measured.
- Rebooting evanthoulaki takes Pi-hole down. Whether LAN clients have a second DNS server is not checked. Spyros accepted these outages when he chose nightly reboots for every node, patroklos included.
- vzdump jobs started at 01:00 and 03:00 CET until 2026-12-03. The 03:00 job ran on evanthoulaki until 07:40-09:00 CET and on shypowder until about 06:50, so a 04:30 run would have been skipped most nights. Spyros chose to move the backups earlier: 21:00 and 22:00 CET. PBS (CT 1031) and its NFS datastore live on patroklos, so rebooting patroklos breaks any backup still running anywhere. PBS prune runs daily at 00:00 and verify at 06:00.
- kured reboots k3s VMs on Saturdays 07:00 to 10:00 UTC, one at a time, and holds off while the alerts `K3sNodeCordoned`, `KubeNodeNotReady` or `etcd*` fire.
- All k3s VMs run the QEMU guest agent (`agent: enabled=1`). k3s masters have `k3s kubectl` with the admin kubeconfig at the same version as the cluster.
- `/etc/pve` is the cluster filesystem and is the same on all nodes.
- The live `/etc/pve/notifications.cfg` has matcher `system-mail` (`match-field exact:type=system-mail`, target `discord-pve`), so root mail reaches Discord. `1-proxmox/pbs/notifications.cfg` is an older copy without it. `/usr/sbin/sendmail` exists and root has a `.forward`. The `discord-pve` body mentions a Discord role in every message.

## Approaches

- **A1 (chosen): a script and systemd timer on every node, coordinated through `/etc/pve`.** It runs on the nodes, needs no new secret, and works while k3s is unhealthy, in which case it skips.
- A2: a k3s CronJob that SSHes into the nodes. Rejected. It needs a root SSH key for all nodes stored in k3s, and it runs on the cluster it reboots.
- A3: PegaProx scheduled rolling updates. Rejected. They migrate guests, which local storage and passthrough prevent, PegaProx docs say they use `apt upgrade` rather than `dist-upgrade`, they do not drain k3s, and PegaProx is being removed.

## Design (decided)

1. One node per night in a fixed order: shypowder, takaros, evanthoulaki, patroklos. Each node is updated every fourth night. The order puts the node with the widest impact last, so problems with a new package show up on the others first. *Builder's call: the exact way to pick today's node.*
2. Each node's timer fires daily at 04:30 node time. A node that is not today's node exits. A run that starts by the 06:00 cutoff ends well before kured's Saturday window at 08:00 node time.
3. Pre-checks, all required, else skip and report:
   - cluster quorate and all four nodes online;
   - no failure marker from an earlier run in `/etc/pve`;
   - no vzdump task running on any node; wait for it until 06:00, then skip;
   - all eight k3s nodes `Ready` and none cordoned;
   - `apt-get dist-upgrade --simulate` shows something to install. If nothing, exit quietly.
4. Cordon every k3s VM on this node first, then drain them one by one with `k3s kubectl drain` through the guest agent of a k3s master on another node (`pvesh create /nodes/<node>/qemu/<vmid>/agent/exec`). Drain settings follow kured, except the timeout: ignore DaemonSets, skip pods labelled `drain.epaflix.com/skip=true`, 60 s grace, 15 minute timeout per VM. Cordoning all VMs first makes CNPG switch the postgres primary off this node once, before any eviction; the run waits up to 10 minutes for every CNPG cluster to be healthy with its primary Ready elsewhere. The first catch-up on 2026-12-04 failed on takaros with kured's 5 minutes: that switchover left `authentik-server` unready while its disruption budget waited for a replacement. A failed cordon or drain uncordons, writes a failure marker, reports and stops.
5. `apt-get update`, then non-interactive `apt-get dist-upgrade` keeping existing config files. A failure writes a failure marker, uncordons, reports and does not reboot.
6. Reboot. Guests shut down and start again through `onboot` and their startup order.
7. After boot, a one-shot unit on the same node waits up to 30 minutes for its k3s nodes to be `Ready`, uncordons them, and checks that all `onboot` guests are running. It reports success, or writes a failure marker and reports.
8. Before draining, the run adds an Alertmanager silence for every alert except `Watchdog` (which feeds the dead-man receiver), for 5 hours, the service timeout (renewed for 75 minutes right before the reboot), through `amtool` in an Alertmanager pod reached with the same guest-agent `k3s kubectl`. Reboot alerts such as `ProxmoxHostDown` and `TLSProbeFailed` resolve unseen; anything still firing when the silence ends is sent then. A failed run expires the silence at once. *Spyros chose this.*
9. The hourly `nebula-sync` CronJob skips 04:00-07:59, so a Pi-hole rebooting in the rotation cannot fail a sync and fire `KubeJobFailedLastRun`, which keeps firing for 90 minutes. *My call.*
10. Only failures and skips are reported, through root mail to the existing `system-mail` route, so they reach Discord without a new secret. Successful runs are quiet, so the nightly role mention fires only when something needs attention. Every run logs to the journal. A timer that never fires shows as a growing `apt list --upgradable` count.
11. The first catch-up upgrade from 9.2 to 9.3 is done by hand, one node at a time, before the timers are enabled. A run that big should be watched once. The catch-up runs the real script by hand, one node at a time, watched. *My call: it tests the script and does the upgrade in one pass.* On patroklos, time how long TrueNAS takes until its iSCSI port 3260 answers after the reboot command. patroklos joins the rotation only if that is under 300 s, half the 600 s iSCSI timeout. *Builder's call, made in the design.*
12. Files live in `1-proxmox/auto-update/` with an install README, a check section, a roll-back section and an offline self-check script with stubbed `pvesh`, `apt-get` and `systemctl`, like other `1-proxmox/` folders. Installing on the nodes is a live change that Spyros approves separately. After install, one test failure message is sent from one node to prove the Discord path. *Spyros approved.*
13. On patroklos nights, the after-boot unit also waits for TrueNAS port 3260 to answer and records the seconds since the reboot. Over 600 s is a failure, because pods on the other nodes may have hit I/O errors.

## Left to the builder

- Script language (bash, as in `1-proxmox/pegaprox`), file names, how to pick today's node and the marker layout in `/etc/pve`.
- How to wait for and read guest-agent exec results.
- How to tell which k3s nodes run on this node. VM names match k3s node names.
- Whether to skip the reboot when the upgrade changed nothing that needs one. Rebooting after any change is acceptable.
