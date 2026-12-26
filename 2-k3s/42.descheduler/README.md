# Descheduler

Drains push a worker's pods onto the other workers, and nothing moves them back. The descheduler's `LowNodeUtilization` plugin evicts a few pods from a worker whose requested CPU or memory is more than 7 points above the average of workers 61 to 63. It only does so when another worker is more than 3 points below the average on both. The scheduler then places those pods again. The reasons and the numbers are in [the compute-layout design](../../docs/superpowers/specs/2026-12-12-compute-layout-design.md).

It runs in dry run (`--dry-run=true`), so it only logs what it would evict. Real evictions need Spyros's yes.

In dry run it is a Deployment in `kube-system` that runs one cycle per hour. Dry run works on a copy of the cluster, and in releases 0.36 and 0.37 the first cycle after a pod start runs before that copy holds all pods, so it reports nodes as nearly empty. Ignore that first cycle; every later cycle sees all pods. Real evictions don't use the copy. When they are turned on, switch back to `kind: CronJob` at 11:00 UTC, after the Proxmox auto-update's 5-hour limit from 05:00 and the Saturday kured window (07:00 to 10:00).

It only evicts pods labeled `rebalance.epaflix.com/movable: "true"`. Without the label, it would start with pods that request nothing (argocd, cert-manager, the ARC runners), because it evicts BestEffort pods first, and moving those changes no balance. The label sits on the pod template of these apps, the ones the manual post-drain passes moved: both openclaws (`discord-windmill`, `discord-media`), `paperless`, `paperless-embed`, `paperless-converters`, `immich-server`, `slskd`, `qbittorrent`, `tdarr`, `holyarrs`, `open-webui`, `searxng`, `esphome`, `authentik-worker`, `windmill-workers-default` and `renovate`. Evicting one is a short outage of that app (seconds to about 5 minutes). `movable.test.py` fails if the label appears anywhere else, on a workload in an infra, database, agent or work namespace, on a workload with a host-spread rule, or on one with a `local-path` or `gpu-local` volume. To add an app, add it there and to this list.

What it never evicts:

- pods without the label above;
- renovate and HolyArrs, although they carry the label. The descheduler can't see that an app is busy, so it could cut off a Renovate run (a push to `main` can start one at any time) or an import. The policy skips them, because removing the label would restart both; remove it with their next change;
- pods younger than 1 hour (`minPodAge`);
- pods outside workers 61 to 63;
- pods in `kube-system`, `postgres-system`, `t3code-homelab`, `t3code-work`, `t3-build-homelab`, `mcp-hub-homelab` and `mcp-hub-work`;
- volume-backup Job pods (`app.kubernetes.io/component=volume-backup`);
- pods with a `local-path` or `gpu-local` volume, which can only run on their node;
- DaemonSet pods, system-critical pods and pods without an owner;
- pods that fit on no other of the three workers.

It evicts at most 12 pods per worker per run, all at once: it has no pause between evictions.

The thresholds and the limit are set so that one run usually finishes the rebalance. On 2026-12-23 they were replayed against the placements after the seven drains since 2026-12-14, one run a day. The simulation used the algorithm of descheduler 0.37.0 and the CPU and memory scoring of the Kubernetes 1.37 scheduler:

- With the earlier limit of 5, a run stopped halfway, and the next one often did nothing. A worker only counts as under-used while both its CPU and its memory are low.
- With 12, one run evicts 4 to 15 pods in total. On average the CPU spread ends at 14 to 17 points and the memory spread at 17 to 25. After the 2026-12-16 drains, when worker-62 was the empty one, it was 24 on CPU and 14 on memory.
- Most of the remaining gap sits in pods without the label. Worker-62 has a third of the others' memory, so it fills up on memory while its CPU share stays low.
- The replays showed no lasting back and forth. In 0.4% of 8000 replays the second run evicted up to 5 more pods, and later runs evicted none. From random placements, a second run was needed in at most 4 of 3000.
- Separate CPU and memory profiles don't fit. On CPU alone worker-62 always looks under-used, and on memory alone it always looks overloaded.

Read the cycles since the pod started:

```sh
kubectl -n kube-system logs deploy/descheduler | grep -E 'Node has been classified|Node is appropriately utilized|Evicted pod in dry run mode|Total number of evictions'
```
