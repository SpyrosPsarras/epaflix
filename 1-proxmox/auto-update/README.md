# Proxmox node auto-update

Every night at 05:00 UTC one Proxmox node installs all updates and reboots. The timer and the cutoff use UTC, so summer time does not move the run into the night jobs, which are scheduled in UTC. 05:00 UTC is after the latest end of the k3s volume backups (starts up to 03:55 UTC, a 15-minute starting deadline and a 30-minute run deadline: 04:44 UTC), `aaaa-tripwire` (03:40 UTC, 30-minute deadline) and `cliproxy-heartbeat` (05:00 Oslo, 15-minute deadline). A backup pod still running on the node is waited for (step 5), so a late backup is not evicted. The order is shypowder, takaros, evanthoulaki, patroklos, so each node updates every fourth night. Design: `docs/superpowers/specs/2026-12-02-proxmox-auto-update-design.md`.

`pve-auto-update.timer` starts `pve-auto-update run` on every node. Only today's node does anything:

1. It skips, and mails root, when an earlier run failed, the cluster is not quorate or a node is offline, no k3s master runs on another node, or a k3s node is not Ready or is cordoned.
2. It reads each node's active vzdump tasks, waits while a backup runs, and skips if one still runs at 06:00 UTC or a node's task list cannot be read. Backups run at 21:00 and 22:00 Oslo time, so this should not happen.
3. With nothing to upgrade it stops quietly. Packages left unconfigured by an earlier failed upgrade (`Conf` lines in `apt-get -s dist-upgrade`) count as work, so the next run finishes them and reboots. It skips when any ESP in `/etc/kernel/proxmox-boot-uuids` has less than 150 MB free, before it touches k3s: a kernel does not fit there, and on 2026-12-10 a full ESP on takaros failed the upgrade after the drain. Remove stale kernel files from the ESP, then run `dpkg --configure -a`.
4. It adds a 5-hour Alertmanager silence, the length of the service timeout, for every alert except `Watchdog`, covering the drains, the upgrade and any backup wait, so the maintenance does not ping Discord.
5. It cordons all of this node's k3s VMs and waits up to 10 minutes until every CNPG cluster is healthy with its primary Ready on another node; CNPG moves a primary off a cordoned node by itself. It then waits until no unfinished pod labelled `app.kubernetes.io/component=volume-backup` runs on those VMs, up to 35 minutes after cordoning (backup Jobs end within 30 minutes); the query lists pods in all namespaces and the script keeps only a count. Then it drains the VMs one by one with kured's settings and a 15-minute timeout per VM. kubectl runs inside a k3s master VM on another node through the QEMU guest agent, so the node needs no kubeconfig.
6. It runs `apt-get dist-upgrade`, keeping existing config files. It waits up to 90 minutes for any backup that started meanwhile, renews the silence and reboots.

At the reboot Proxmox shuts the guests down in reverse start order and hard-stops any guest still running after its `down` value (default 180 s). A drained k3s worker takes about 100 s, and on 2026-12-12 worker-63 took over 180 s and was hard-stopped, so worker-61 (`order=200,down=600`), worker-63 (`order=110,down=600`) and worker-64 (`down=600`, two shutdowns of 180 and 183 s) have `down=600`. The masters (94 to 97 s) and worker-62 (96 to 119 s) keep `down=300`.

After the reboot `pve-auto-update-boot.service` runs `pve-auto-update after-boot`. On patroklos it first waits for TrueNAS iSCSI (`192.168.10.200:3260`) and fails if that takes more than 600 s, the k3s iSCSI timeout. It then waits up to 30 minutes for the node's k3s nodes to be Ready, uncordons them, and checks that every `onboot` guest is running.

A failure uncordons the k3s nodes, ends the silence, writes `/etc/pve/auto-update/failed` and mails root. The rotation stops until that file is removed. Successful runs only log to the journal. Root mail reaches Discord through the PVE `system-mail` notification matcher.

patroklos stays out of the rotation (its timer is disabled): rebooting it takes TrueNAS, and with it worker-62's root disk and every `truenas-iscsi` volume, down, and this script does not stop those consumers. Reboot patroklos by hand with [Storage maintenance](../../README.md#storage-maintenance).

The `nebula-sync` CronJob skips 04:00 to 07:59 Oslo time (03:00 to 06:59 UTC in winter, 02:00 to 05:59 UTC in summer), so a Pi-hole rebooting with its node cannot fail a sync. A run longer than about an hour can still reach the 06:17 UTC summer sync.

## Install

On each node, from this directory, as root:

```sh
install -m 0755 pve-auto-update.sh /usr/local/sbin/pve-auto-update
install -m 0644 pve-auto-update.service pve-auto-update.timer pve-auto-update-boot.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable pve-auto-update-boot.service
systemctl enable --now pve-auto-update.timer
```

## Check

```sh
systemctl list-timers pve-auto-update.timer
journalctl -u pve-auto-update -u pve-auto-update-boot --since -2d
ls /etc/pve/auto-update/
```

`lock` is the cluster-wide update slot. A run takes it with `mkdir` before any change and gives it back when it skips, finds nothing to do, or the boot check ends. `pending-<node>` holds the reboot time and the node's k3s VMs. `silence-<node>` holds the silence ID; the run replaces the silence right before the reboot so it covers the whole outage.

## After a failure

Read the mail or the journal and fix the cause. If the mail lists nodes that are still cordoned, or says it could not write `failed`, uncordon those nodes with `kubectl uncordon <node>` and remove `/etc/pve/auto-update/pending-<node>` and `rmdir /etc/pve/auto-update/lock`. Then `rm /etc/pve/auto-update/failed`.

## Run by hand

`pve-auto-update run --now` runs on this node now. It ignores whose night it is and the 06:00 UTC cutoff, and skips at once if a backup is running.

## Roll back

`systemctl disable --now pve-auto-update.timer` on every node stops the rotation. A broken package is rolled back with apt like any manual upgrade.

## Tests

`bash 1-proxmox/auto-update/pve-auto-update.test.sh` runs offline with every external call stubbed.
