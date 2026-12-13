# Descheduler

Drains push a worker's pods onto the other workers, and nothing moves them back. The descheduler's `LowNodeUtilization` plugin evicts a few pods from a worker whose requested CPU or memory is more than 10 points above the average of workers 61 to 63. It only does so when another worker is more than 10 points below the average on both. The scheduler then places those pods again. The reasons and the numbers are in [the compute-layout design](../../docs/superpowers/specs/2026-12-12-compute-layout-design.md).

It runs in dry run (`--dry-run=true`), so it only logs what it would evict. Real evictions need Spyros's yes.

In dry run it is a Deployment in `kube-system` that runs one cycle per hour. Dry run works on a copy of the cluster, and in releases 0.36 and 0.37 the first cycle after a pod start runs before that copy holds all pods, so it reports nodes as nearly empty. Ignore that first cycle; every later cycle sees all pods. Real evictions don't use the copy. When they are turned on, switch back to `kind: CronJob` at 11:00 UTC, after the Proxmox auto-update's 5-hour limit from 05:00 and the Saturday kured window (07:00 to 10:00).

What it never evicts:

- pods outside workers 61 to 63;
- pods in `kube-system`, `postgres-system`, `t3code-homelab`, `t3code-work`, `t3-build-homelab`, `mcp-hub-homelab` and `mcp-hub-work`;
- volume-backup Job pods (`app.kubernetes.io/component=volume-backup`);
- pods with a `local-path` or `gpu-local` volume, which can only run on their node;
- DaemonSet pods, system-critical pods and pods without an owner;
- pods that fit on no other of the three workers.

It evicts at most 2 pods per worker per run.

Read the cycles since the pod started:

```sh
kubectl -n kube-system logs deploy/descheduler | grep -E 'Node has been classified|Node is appropriately utilized|Evicted pod in dry run mode|Total number of evictions'
```
