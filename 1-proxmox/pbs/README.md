# Proxmox backups

The k3s VMs (1051-1053, 1061-1064) run with `agent: enabled=1,freeze-fs=0`, so vzdump skips the guest filesystem freeze. With freeze on, the guest stays frozen until the QMP `backup` call returns, which can take up to 125 s. On 2026-11-21 that stalled the CNPG primary on k3s-worker-63 for about 2 minutes. A new value only applies after a full Proxmox restart (`qm reboot`, after draining the node). A reboot from inside the guest, such as a kured reboot, leaves it pending.

## Offsite copy in Google Drive

PBS datastore `offsite` holds every backup group of `VMs-NFS` except the k3s workers `vm/1061`, `vm/1063` and `vm/1064`. A worker can be rebuilt from the template, and its data is copied elsewhere: CNPG through barman to MinIO bucket `postgres-backups`, the app volumes through restic to MinIO. Leaving the workers out shrinks the copy from about 770 GiB (410k chunks) to about 83 GiB (74k chunks). Google Drive accepts about 2 files a second, so the size of the copy decides how long the upload takes.

| Piece | Where | Value |
| --- | --- | --- |
| Dataset | TrueNAS | `mpara-tank-lan/pbs-offsite`, refquota 300G, NFS share to `192.168.10.12` only, maproot root, like `mpara-tank-lan/pbs` |
| Host mount | patroklos | fstab `192.168.10.200:/mnt/mpara-tank-lan/pbs-offsite /mnt/pbs-offsite nfs vers=4.2,hard,noauto,_netdev 0 0`, mounted by `pbs-datastore-hook.sh` |
| CT mount | CT 1031 | `mp1: /mnt/pbs-offsite,mp=/mnt/offsite` |
| Datastore | PBS | `datastore.cfg`: `offsite` at `/mnt/offsite`, GC 14:00 |
| Sync job | PBS | `sync.cfg`: local pull `VMs-NFS` to `offsite` at 23:30, after the 21:00 and 22:00 backups, with `remove-vanished`, so the copy follows `VMs-NFS` prune |
| Cloud sync task 4 | TrueNAS | PUSH, SYNC, `/mnt/mpara-tank-lan/pbs-offsite` to Drive `/epaflix-offsite/pbs`, the task 1 Drive credential, encryption and filename encryption with the task 1 password and salt (so the recovery kit decrypts it), take snapshot, 8 transfers, extra args `--drive-use-trash=false`, 01:00 daily, no bandwidth limit (Drive's file rate keeps it far below the uplink) |
| Check | TrueNAS | `0-truenas/scripts/offsite-check.sh` alerts when tasks 1, 2 or 4 have no success in 30 hours (96 hours while a first upload runs) |

The snapshot matters. PBS writes chunks, then the index, then the manifest, and GC deletes chunks that no index uses. A copy of the live tree can hold an index whose chunks were never copied, or miss chunks GC removed mid-copy. Cloud sync reads from a ZFS snapshot instead, so the copy is one point in time, and a backup caught half-written has no manifest and counts as incomplete.

Apply in this order, so the CT never waits for a store that does not exist yet:

1. Create the dataset and NFS share. Add the fstab line on patroklos, `mkdir /mnt/pbs-offsite && chattr +i /mnt/pbs-offsite`, then `mount /mnt/pbs-offsite`.
2. `pct set 1031 -mp1 /mnt/pbs-offsite,mp=/mnt/offsite`. If Proxmox can only apply it at the next start, restart CT 1031 outside the backup window (21:00-00:00) and GC (13:00, 14:00). The installed hook still checks only `VMs-NFS` at that point.
3. In the CT: `proxmox-backup-manager datastore create offsite /mnt/offsite --gc-schedule 14:00 --comment '…'`, then the sync job from `sync.cfg`. Copy both files back from `/etc/proxmox-backup` if PBS writes them differently.
4. Install the new `pbs-datastore-hook.sh` on patroklos (`install -m 0755 1-proxmox/pbs/pbs-datastore-hook.sh /var/lib/vz/snippets/`). From now on the CT waits for both exports at start.
5. Run the sync job once and verify `offsite` once.
6. Create cloud sync task 4 disabled, copying task 1's credential, password and salt inside the TrueNAS middleware client so no secret reaches argv or output, run it once by hand (about 10-12 hours), then enable its schedule. Install the new `offsite-check.sh`.

### Restore drill

Pull one snapshot back from Drive and compare it with the source, byte for byte:

1. In the CT, list the chunks of the newest snapshot of VM 1041 with `proxmox-backup-debug inspect file /mnt/offsite/vm/1041/<time>/drive-scsi0.img.fidx --output-format json` (`chunk-digests`), and turn them into paths `.chunks/<first 4 hex>/<digest>` plus `vm/1041/<time>/*`.
2. On TrueNAS, create `mpara-tank-lan/pbs-drill` and run a one-time cloud sync PULL of those paths from `/epaflix-offsite/pbs` with task 4's credential and encryption.
3. `sha256sum` every pulled file and the same files under `/mnt/mpara-tank-lan/pbs-offsite`; the lists must be equal. The `offsite` verify job checks the source chunks' digests, so equal files mean the Drive copy restores.
4. Delete `mpara-tank-lan/pbs-drill`.

### Restore from Drive alone

Get the Drive encryption password and salt from the recovery kit. Copy `/epaflix-offsite/pbs` with rclone (Drive remote, wrapped in a crypt remote with that password and salt) into an empty dataset. Mount it into a PBS as a datastore with `proxmox-backup-manager datastore create <name> <path> --reuse-datastore true`, add that PBS to a Proxmox node, and restore the VMs from it.
