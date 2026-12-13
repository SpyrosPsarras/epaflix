# Shypowder

Reinstall notes for `shypowder.epaflix.com`, `192.168.10.13`.

## Hardware

- Gigabyte Z170 board, Intel i5-6600K with 4 cores, 32 GB RAM.
- NVIDIA RTX 2070 SUPER with 8 GB VRAM, PCI functions `01:00.0` through `01:00.3`.
- Mellanox ConnectX MT26448, one 10G port `enp8s0` with `mlx4_en`. The Realtek 1G port is unused.
- Intenso 512 GB SATA SSD for Proxmox, single-disk ZFS `rpool`.
- Seagate 10 TB disk with single-disk ZFS pool `hdd`. It holds `hdd/data` and the Proxmox storage `local-hdd`, which holds the k3s-worker-64 disk (VM 1064 `scsi0`, 200G) since 2026-12-08. The disk has no redundancy; the nightly 22:00 PBS backup is the way back (restore-tested 2026-12-08). llama-server needs about 80 s to load its model from it after a restart, against 20 s on the old SSDs.
- Kingston HyperX Savage 240 GB SATA SSD (serial `50026B7265034244`), LVM volume group `ssd` and Proxmox storage `local-ssd`, since 2026-12-13. See [SSD for models and Jellyfin](#ssd-for-models-and-jellyfin).

## Unattended install and boot

Installed Proxmox VE 9.2 from `proxmox-ve_9.2-1.iso`, with kernel `7.0.14-26-pve`. Use UEFI boot, disable CSM and enable VT-d in the BIOS.

Prepare the installer with:

```sh
proxmox-auto-install-assistant prepare-iso proxmox-ve_9.2-1.iso --fetch-from iso --answer-file answer.toml
```

The non-secret answer fields are:

```toml
[global]
keyboard = "en-us"
country = "no"
fqdn = "shypowder.epaflix.com"
timezone = "Europe/Oslo"

[network]
source = "from-answer"
cidr = "192.168.10.13/24"
gateway = "192.168.10.1"
dns = "192.168.10.30"
filter.ID_NET_NAME_MAC = "<MELLANOX_ID_NET_NAME_MAC>"

[disk-setup]
filesystem = "zfs"
zfs.raid = "raid0"
filter.ID_MODEL = "INTENSO*"
```

Replace the network filter with the Mellanox value from `udevadm info /sys/class/net/enp8s0`. At ISO build time, fetch the password hash and SSH public keys from the vault into the private answer file as `global.root-password-hashed` and `global.root-ssh-keys`. Never commit the completed answer file or installer ISO. The example above is incomplete without those build-time fields.

Do not use an Intenso-brand USB stick for the installer. The disk filter would also match that stick. Installation overwrites the selected disk, so check that only the SATA SSD matches before starting.

## Network and cluster

This is the fourth host in the `e-pavli` cluster. It has only one 10G port, so both networks share `vmbr0` instead of using a separate `vmbr1`.

| Port | Bridge | Address | Use |
| --- | --- | --- | --- |
| 10G `enp8s0` | `vmbr0` | `192.168.10.13/24`, gateway `192.168.10.1` | LAN, corosync link 1 |
| Same port | `vmbr0` | `10.0.0.13/24` | Corosync link 0, migration |

`/etc/network/interfaces` assigns both addresses to `vmbr0`, with `bridge-ports enp8s0`, `bridge-stp off` and `bridge-fd 0`. Both corosync links share the same physical port and do not provide link redundancy.

Storage `local-zfs`, backed by `rpool/data`, allows `patroklos,shypowder`. The boot pool has no disk redundancy. ACME uses the cluster plugin `cloudflare-dns`.

## Guests

shypowder runs only two guests:

- VM 1064 k3s-worker-64: 4 vCPU, 25,600 MiB with `balloon 0`, the GPU, its root disk `scsi0` on `local-hdd`, and `scsi1` on `local-ssd`.
- CT 1034 Pi-hole `pihole-shypowder`.

In December 2026, VM 1041 nick moved to takaros with a 21G disk and 8 GiB, and VM 1042 vidar moved to evanthoulaki.

## SSD for models and Jellyfin

The Savage is one 223G disk of VM 1064, `scsi1` on `local-ssd`, with `backup=0` because its contents can be rebuilt. The guest mounts it at `/srv/llama-models` by filesystem UUID with `nofail`. Strata's model files (`2-k3s/32.ai/README.md`) and Jellyfin's `/cache` and transcodes (PV `jellyfin-fast-pv`, folder `jellyfin`) share it.

The volume group is plain LVM, not ZFS or LVM-thin: it uses no ARC on a host with little free memory, the volume cannot overfill the disk, and discards from the guest reach the SSD.

Set up, with VM 1064 stopped. Check the serial first, because these commands erase the disk:

```sh
d=/dev/disk/by-id/ata-KINGSTON_SHSS37A240G_50026B7265034244
smartctl -i "$d" | grep -i serial
blkdiscard -f "$d"
wipefs -a "$d"
sgdisk --zap-all "$d"
pvcreate "$d"
vgcreate ssd "$d"
pvesm add lvm local-ssd --vgname ssd --content images --nodes shypowder
qm disk move 1064 scsi1 local-ssd --delete 0
qm disk resize 1064 scsi1 223G
```

`qm disk move` keeps the old `local-zfs` copy as `unused0` until it is removed by hand. On 2026-12-13 the move of the 128G disk took 7 minutes. In the guest, as root, grow the filesystem and create Jellyfin's folders:

```sh
growpart /dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1 1
resize2fs /dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1-part1
install -d -o 568 -g 568 /srv/llama-models/jellyfin /srv/llama-models/jellyfin/cache /srv/llama-models/jellyfin/transcodes
```

The PV points at `/srv/llama-models/jellyfin`, which exists only on the SSD. Without the disk, Jellyfin does not start rather than write to the HDD root. Strata mounts only the `qwen4`, `strata-data` and `strata-marks` folders, so it does not see Jellyfin's. A full Jellyfin cache can fill the disk for both apps.

`ShypowderFastSsdMissing` and `ShypowderFastSsdUnhealthy` watch the drive through the smartmon collector. The collector does not export the Savage's wear attribute (231 `SSD_Life_Left`, 88 on 2026-12-12), so check wear with `smartctl -A`.

### Recovery when the SSD fails

Proxmox does not start VM 1064 while `scsi1` is missing, so detach it first:

1. `qm set 1064 --delete scsi1`, then `qm start 1064`. The guest boots because the mount is `nofail`. Jellyfin and llama-server stay pending; the other GPU apps run.
2. `pvesm remove local-ssd`.
3. If the old disk is still visible, clear it before pulling it: `vgchange -an ssd`, `vgremove -f ssd`, then `pvremove` on its by-id path. If it is gone, the volume group went with it and there is nothing to remove.
4. On a replacement disk, repeat the setup with a new empty 223G `scsi1` instead of `qm disk move`: create a partition and ext4 filesystem, add its UUID to `/etc/fstab` at `/srv/llama-models` with `nofail`, and mount it. As root, create Strata's folders with `install -d -o 1000 -g 1000 /srv/llama-models/qwen4 /srv/llama-models/strata-data /srv/llama-models/strata-marks` and Jellyfin's as in the setup above. Do not chown `/srv/llama-models` recursively, because Jellyfin's folder is owned by 568. Then download the model files as UID 1000 (`2-k3s/32.ai/README.md`).

## Paperless storage

Until 2026-11-23, dataset `hdd/paperless` held Paperless's files and was exported over NFS to the k3s workers. Paperless now mounts `pithari/paperless/data` on TrueNAS (see `2-k3s/33.paperless/README.md`). The export in `/etc/exports.d/paperless.exports`, the `[hdd/paperless]` entry in `/etc/sanoid/sanoid.conf` and the dataset were removed. `nfs-kernel-server` and `sanoid` stay installed with nothing to serve or snapshot.

The node exporter listens on port 9100 on all addresses and reports pool health as `node_zfs_zpool_state`. The PVE firewall is disabled, so there are no firewall rules for NFS or the exporter.


## GPU passthrough

The host binds all four GPU functions to `vfio-pci`. The NVIDIA driver runs in the guest, not on Proxmox.

`/etc/kernel/cmdline`:

```text
root=ZFS=rpool/ROOT/pve-1 boot=zfs iommu=pt initcall_blacklist=sysfb_init
```

`/etc/modprobe.d/vfio.conf`:

```text
options vfio-pci ids=10de:1e84,10de:10f8,10de:1ad8,10de:1ad9 disable_vga=1
softdep nouveau pre: vfio-pci
softdep nvidia pre: vfio-pci
softdep xhci_pci pre: vfio-pci
softdep snd_hda_intel pre: vfio-pci
softdep i2c_nvidia_gpu pre: vfio-pci
```

`/etc/modprobe.d/blacklist-gpu.conf`:

```text
blacklist nouveau
blacklist nvidiafb
```

`/etc/modules-load.d/vfio.conf`:

```text
vfio
vfio_iommu_type1
vfio_pci
```

`/etc/modprobe.d/zfs.conf` caps ARC at 1 GiB. VM 1064 locks all of its memory for the GPU, so every GiB the host does not cache is a GiB the VM can have. The llama-server model is far larger than either cap, so the smaller cache costs little. The cap was 2 GiB until 2026-12-10.

The same file limits the memory a scrub may use to sort its reads: `zfs_scan_mem_lim_fact=80` allows 1/80 of RAM, about 400 MiB per pool, instead of 1/20, and `zfs_scan_strict_mem_lim=1` makes that a hard limit. See [The 2026-12-13 OOM crashes](#the-2026-12-13-oom-crashes).

```text
options zfs zfs_arc_max=1073741824
options zfs zfs_dirty_data_max=536870912
options zfs zfs_scan_mem_lim_fact=80
options zfs zfs_scan_strict_mem_lim=1
```

After restoring these files, run `update-initramfs -u -k all` and `proxmox-boot-tool refresh`, then reboot before starting the GPU guest.

## The 2026-12-13 OOM crashes

The cause was a kernel setting. Proxmox kernel 7.0.14-31 was built with `CONFIG_KEXEC_HANDOVER_ENABLE_DEFAULT=y`. The kernel marked its kexec handover scratch memory as `MIGRATE_CMA`, so `/proc/meminfo` showed a phantom `CmaFree` of about 2.8 GiB with `CmaTotal` 0. Only movable allocations can use that memory, so kernel allocations failed while it still counted as free. In the OOM reports, `free_cma` was 1.46 GiB of 1.81 GiB free at 00:24 and 2.52 GiB of 2.68 GiB free at 09:36 (Oslo time). Proxmox bugs [7813](https://bugzilla.proxmox.com/show_bug.cgi?id=7813), [7816](https://bugzilla.proxmox.com/show_bug.cgi?id=7816) and [8310](https://bugzilla.proxmox.com/show_bug.cgi?id=8310) describe it.

OOM kills happened twice:

- At 00:24 Oslo time, Debian's monthly cron (`/etc/cron.d/zfsutils-linux`, second Sunday) started a scrub of `rpool` and `hdd` at the same time. Nine seconds later the kernel killed VM 1064, with 25,600 MiB locked for the GPU and no swap on the host. The VM's locked memory was not freed in time, so the kernel went on to kill corosync, pveproxy and keepalived. The host stopped answering, even ARP, until a hard reset about 9 hours later. The crash boot's journal (`journalctl -b f258a4b2fa6e401d88125b9698a2d128 -k`) holds the OOM report, with no kernel panic and no machine check.
- At 09:36 Oslo time, VM 1064 was OOM-killed again during a disk grow (growpart).

Kernel 7.0.14-33 does not set `CONFIG_KEXEC_HANDOVER_ENABLE_DEFAULT` (check with `grep KEXEC_HANDOVER /boot/config-$(uname -r)`). shypowder has run it since 2026-12-13 08:53 UTC. A 30-minute watch with VM 1064 running showed `CmaFree` 0 and 2.6 GiB really available. If the phantom `CmaFree` comes back on a later kernel, add `kho=off` to `/etc/kernel/cmdline`, run `proxmox-boot-tool refresh` and reboot.

The scrub changes stay as defence in depth:

- Scrubs use at most about 400 MiB of sort memory per pool (the `zfs.conf` lines above).
- `hdd` is out of the Debian cron: `zfs set org.debian:periodic-scrub=disable hdd`. The Debian cron scrubs only `rpool`, on the second Sunday. [`zfs-scrub-hdd`](zfs-scrub-hdd), installed as `/etc/cron.d/zfs-scrub-hdd` (mode 644), scrubs `hdd` on the third Sunday at 00:24. It skips the run while either pool is scrubbing or when their status cannot be read, so it never starts `hdd` next to an active `rpool` scrub. With VM 1064 stopped, a full scrub takes about 5 minutes for `rpool` (60 GiB used) and about 15 minutes for `hdd` (160 GiB used), estimated from the measured rates of about 220 and 185 MB/s. The interrupted 2026-12-13 scrubs finished that morning with 0 errors.

The same morning the board would not POST until the DRAM voltage was raised in the BIOS, to at most 1.30 V. The memory is a mix of 4 x 8 GB: Kingston HyperX `KHX2400C15/8G` in A0 and B0, G.Skill `F4-3600C16-8GTZR` in A1 and B1, all running at 2133 MT/s. EDAC reports no ECC support (`ie31200: No ECC support`), so the kernel cannot report memory errors. No memory test has been run.

The host stands in an unheated garage. On 2026-12-13 the Seagate disk read 2 °C, and its lifetime UDMA CRC error count was 178, with no ATA errors in the boots since 2026-12-06. A rising CRC count points at the SATA cable.
