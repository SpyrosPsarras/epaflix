# LVM on takaros and evanthoulaki

Both hosts keep their guests in the thin pool `pve-raid/data` (Proxmox storage `local-raid`) on the HDD RAID 5 logical drive. `lvmlocal.conf` here is `/etc/lvm/lvmlocal.conf` on both hosts.

## SSD read cache

Since 2026-12-12 each host has one 240 GB SATA SSD, a single-drive RAID 0 logical drive on the P440ar, used as a writethrough dm-cache for the pool's data. takaros has the Kingston A400, evanthoulaki the Kingston V300. Reads of hot blocks come from the SSD. Writes go to both, so the HDDs always hold every block and losing the SSD loses no data.

Set up, on a host whose SSD sits in bay `2I:3:8` and shows as `/dev/sdb`:

```sh
ssacli ctrl slot=0 create type=ld drives=2I:3:8 raid=0
wipefs -a /dev/sdb
pvcreate /dev/sdb
vgextend pve-raid /dev/sdb
lvcreate -y -n datacache -l 100%PVS pve-raid /dev/sdb
lvconvert -y --type cache --cachevol datacache --cachemode writethrough -c 256k pve-raid/data
```

The 256k chunk size keeps the cache under LVM's limit of 1,000,000 chunks. The attach takes under a second with the guests running. Check it with `lvs -a -o lv_name,segtype,cache_mode,cache_read_hits,cache_read_misses pve-raid`.

LVM does not extend a cached pool. Before growing `data`, run `lvconvert --splitcache pve-raid/data`, extend it, then attach the cache again with the `lvconvert` line above.

## Recovery when the SSD is lost

LVM activates an LV only when all its PVs are present, so a host that boots without its SSD leaves `local-raid` and every guest on it down. The host itself boots, because `root` is not cached. `ProxmoxSsdReadCacheMissing` fires after 10 minutes.

1. Check the drive: `ssacli ctrl slot=0 show config`.
2. Drop the cache: `lvconvert --uncache --force pve-raid/data`. Writethrough leaves no dirty blocks, so nothing is lost.
3. Remove the missing PV: `vgreduce --removemissing pve-raid`.
4. Activate the pool with `vgchange -ay pve-raid` and start the guests.

These steps follow the LVM documentation and have not been rehearsed on these hosts. With a replacement SSD, repeat the setup.
