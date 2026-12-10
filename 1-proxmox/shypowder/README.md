# Shypowder

Reinstall notes for `shypowder.epaflix.com`, `192.168.10.13`.

## Hardware

- Gigabyte Z170 board, Intel i5-6600K with 4 cores, 32 GB RAM.
- NVIDIA RTX 2070 SUPER with 8 GB VRAM, PCI functions `01:00.0` through `01:00.3`.
- Mellanox ConnectX MT26448, one 10G port `enp8s0` with `mlx4_en`. The Realtek 1G port is unused.
- Intenso 512 GB SATA SSD for Proxmox, single-disk ZFS `rpool`.
- Seagate 10 TB disk with single-disk ZFS pool `hdd`. It holds `hdd/data` and the Proxmox storage `local-hdd`, which holds the k3s-worker-64 disk (VM 1064 `scsi0`, 200G) since 2026-12-08. The disk has no redundancy; the nightly 22:00 PBS backup is the way back (restore-tested 2026-12-08). llama-server needs about 80 s to load its model from it after a restart, against 20 s on the old SSDs.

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

- VM 1064 k3s-worker-64: 4 vCPU, 24 GiB with `balloon 0`, the GPU, and its disk on `local-hdd`.
- CT 1034 Pi-hole `pihole-shypowder`.

In December 2026, VM 1041 nick moved to takaros with a 21G disk and 8 GiB, and VM 1042 vidar moved to evanthoulaki.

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

```text
options zfs zfs_arc_max=1073741824
options zfs zfs_dirty_data_max=536870912
```

After restoring these files, run `update-initramfs -u -k all` and `proxmox-boot-tool refresh`, then reboot before starting the GPU guest.
