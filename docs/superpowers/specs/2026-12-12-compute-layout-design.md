# Compute layout after the RAM upgrade

Status: decided on 2026-12-12, see [Decision](#decision). Measured 2026-12-12, read-only, revised after council rounds 1 and 2 (Sol 6.1, Astra 6.2, Opus 5.5).

## Decision

Spyros chose O2 on 2026-12-12, with these changes:

- D1. Workers 61 and 63 go to 64 GiB today instead of waiting for the next auto-update reboot. The migration work resizes both. Worker-63 restarts from a script on evanthoulaki, because this agent's pod runs on 63.
- D2. The descheduler ships in dry run only, limited to workers 61 to 63. Its pod filter also skips the volume-backup Job pods (label `app.kubernetes.io/component=volume-backup`). Real evictions need Spyros's yes after the first dry-run report. Ended on 2026-12-30, see D6.
- D3. Nick gets one more VM, not two: nick-2 on evanthoulaki, with 8 GiB (balloon equal to memory) and a 100 GiB disk. It mounts the same TrueNAS share as nick 1041. The migration work builds it. Section 5 and the host table below planned for two VMs; the table now shows one.
- D3 update (2026-12-15). Spyros resized Nick's VMs: nick (1041, takaros) now has 4 GiB and nick-2 (1043, evanthoulaki) has 12 GiB. The host table below uses these sizes.
- D4 (2026-12-19). The three k3s masters are the same size, sized to need: 4 vCPU and 6 GiB each. Over 14 days the most any master used was about 3 GiB of memory and about 0.5 cores. This replaces sizing master-52 by the same share of its host as the others, which had left it at 10 vCPU and 12 GiB. Workers keep the sizes above. master-52 keeps `cpu: x86-64-v3`, which its live migration from takaros (Xeon E5-2623 v4) to patroklos (E5-2650 v3) needed; 51 and 53 use `cpu: host`.
- D5 (2026-12-20). Takaros RAID cache (F25). The master-52 shrink kept failing the F24 etcd fsync gate because takaros' SSD write latency stalled fsync during the PBS backup window. The fix moved the SSD behind the P440ar's battery-backed cache: `ssdsmartpath=disable` on array B and `caching=enable` on LD 2 of the HP P440ar. Both latency values below are medians: sdb write latency fell from 9.2 ms to 0.087 ms, and master-51 etcd fsync p99 in the 20:00–23:00 UTC WAL fsync window fell to about 4 ms, well under the 100 ms gate. The pre-change controller config is saved at /root/takaros-ssacli-config-2026-12-20.txt on takaros. To undo, run in order: `ssacli ctrl slot=0 ld 2 modify caching=disable`, then `ssacli ctrl slot=0 array B modify ssdsmartpath=enable`.
- D6 (2026-12-30). The descheduler is removed after its dry run, and there is no routine restart pass after a drain any more. **Rule:** move apps by hand, one at a time, only when a worker is really short of CPU or memory, or when a pod can't be placed. Uneven requested shares alone are no reason.
  - A CPU shortage is real when pods other than the builds and runners wait: three or more of them above 20% for 15 minutes in `rate(container_pressure_cpu_waiting_seconds_total{container="",pod!=""}[10m])`, without being throttled by their own CPU limit.
  - The existing alert `NodeSystemSaturation` (load above 2 per core for 15 minutes) is the signal to check that. From 2026-12-18 to 2026-12-30 it fired around both times that condition was met, on worker-63 on 2026-12-30. It also fired once, on 2026-12-28, for runner load alone.
  - Node CPU wait (`node_pressure_cpu_waiting_seconds_total`) is not enough. It also counts pods that only wait for their own CPU limit: on 2026-12-30 at 10:35 UTC worker-61 showed 85% while its CPUs were half used and only the throttled build pods waited.

  The descheduler trial from 2026-12-22 to 2026-12-30:
  - All 383 dry-run picks since the last policy change were labeled apps, and none was younger than 1 hour.
  - Spread is the gap between the highest and the lowest requested share of workers 61 to 63, in points of CPU / memory. The dry-run columns come from a replay of the policy:

    | Drain | Before | After one dry-run pass | By hand |
    | --- | --- | --- | --- |
    | 12-23 | 31 / 26 | 18 / 15, 9 restarts at once | 19 / 15, 4 restarts |
    | 12-26 | 15 / 33 | 18 / 15, 7 restarts at once | 11 / 15, 3 restarts, begun later at 8 / 27 |
    | 12-27 | 26 / 45 | 18 / 18, 12 restarts at once | none |
    | 12-30 | 44 / 52 | 37 / 25, 11 restarts at once | 20 / 16, 7 restarts, begun later at 32 / 47 |

  - After 12-27 nobody rebalanced. The memory spread stayed above 20 points for about 32 hours, with no evicted pod, no CPU throttling above 2% on workers 61 and 62, and no slower web requests.
  - The one real CPU shortage, on worker-63 on 12-30, came from the `yabrp-build` pods, which the descheduler may not move. They used about 9 cores there, and the six pods the dry run picked on that worker used 0.2.

The agent prepares the request, descheduler and alert PRs. After both resizes are verified, it moves the CNPG primary to 61, merges those PRs and runs one pass of targeted restarts.

## Why

On 2026-12-12 both HPE hosts got more memory. The question was how to use it to balance CPU and memory across the k3s workers and the Proxmox hosts. This note measures what actually limits the cluster, then answers seven questions:

1. What limits scheduling: requests or real use.
2. CPU per host, and whether worker-62 should grow.
3. The right worker memory for N-1 (one host down).
4. NUMA.
5. Placement: Nick's new VMs, CNPG, Prometheus, Loki, and worker-62's TrueNAS dependency.
6. Whether one worker per host is still the right shape.
7. A CPU upgrade path, if CPU is the ceiling.

## Hardware (verified 2026-12-12 with `dmidecode` and `/sys/devices/system/node`)

| Host | Model | CPUs | Threads | RAM | NUMA nodes |
| --- | --- | --- | --- | --- | --- |
| takaros | HPE DL380 Gen9 | 2 × E5-2623 v4 (4 cores each) | 16 | 4 × 32 GB RDIMM (809083-091), slots 9 and 12 per CPU, at 2133 MT/s | 62.8 + 63.0 GiB |
| evanthoulaki | HPE DL380 Gen9 | 2 × E5-2623 v4 | 16 | 3 × 64 GB LRDIMM: CPU 1 slots 9 and 12, CPU 2 slot 12; at 2133 MT/s | 125.8 + 63.0 GiB |
| patroklos | Dell R730xd | 2 × E5-2650 v3 (10 cores each) | 40 | 8 × 16 GB RDIMM, at 2133 MT/s | 62.8 + 63.0 GiB |
| shypowder | Gigabyte Z170 | i5-6600K (4 cores) | 4 | 4 × 8 GB | 31.3 GiB |

- **Memory speed:** the E5-2623 v4 runs memory at 2133 MT/s at most (HPE QuickSpecs DA-15034 v48, processor table).
- **Channels:** each E5 CPU has 4 memory channels (DL380 Gen9 user guide, "Memory subsystem architecture"). takaros uses 2 per CPU; evanthoulaki uses 2 on CPU 1 and 1 on CPU 2. Nothing measured here shows that as a problem.
- **Power:** both HP hosts have 2 × 500 W supplies.

## Measurements

Window: 2026-12-09 00:10 to 2026-12-12 08:30 UTC (3 days 8 hours), between the end of the worker migration and this morning's RAM install. The per-workload numbers use 7 days.

### Hosts (Proxmox exporter)

| Host | CPU avg | CPU p95 | CPU max (5 min) | Memory used avg |
| --- | --- | --- | --- | --- |
| takaros (8 cores, 16 threads) | 4.36 threads | 7.27 | 14.43 | 48.3 GiB of then 62.8 |
| evanthoulaki (8 cores, 16 threads) | 3.87 | 6.53 | 10.46 | 47.3 GiB of then 62.8 |
| patroklos (20 cores, 40 threads) | 2.84 | 5.21 | 12.38 | 100.8 GiB of 125.8 |
| shypowder (4 cores) | 0.42 | 0.80 | 3.11 | 25.6 GiB of 31.3 |

- **Real headroom on the HPs is smaller than "45% of threads" suggests.** p95 is about 7 busy threads on 8 physical cores; the rest is hyper-threading.
- **The takaros peaks** (14.4 and 12.4 threads) were VM 1061 alone. Host data stops at the VM, so it can't show which workload inside caused them. The likely cause is bursts of the work runtime on worker-61, measured as a per-node total only: 3.6 to 5.8 cores in those 5-minute windows.

### Workers (node exporter)

| Worker | vCPU | Real CPU avg | p95 | max | CPU wait avg | worst hour | Steal worst hour | Memory used avg / max |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 61 | 16 | 2.54 | 3.60 | 10.53 | 2.2% | 6.0% | 0.31 | 9.7 / 14.6 GiB |
| 62 | 16 | 1.36 | 2.40 | 5.34 | 1.8% | 16.8% (2026-12-10 21:10, the 21:00 backup) | 0.01 | 7.0 / 8.2 GiB |
| 63 | 16 | 2.00 | 3.62 | 9.35 | 1.5% | 5.3% | 0.28 | 8.3 / 15.5 GiB |
| 64 | 2, then 4 | 0.16 | 0.29 | 0.83 | 1.3% | 3.4% | 0.07 | 3.9 / 19.1 GiB |

- **Masters 51, 52 and 53** use 0.45 to 0.47 cores on average (0.8 max). Their 7-day minimum MemAvailable is 3.0, 8.5 and 2.9 GiB.
- **Outside pods:** worker-61 uses about 0.84 cores there on average (k3s-agent, containerd and the kernel).

### Requests against use (non-work namespaces, 7 days, per workload)

| | Requested | Real use | Ratio |
| --- | --- | --- | --- |
| CPU | 15.4 cores | 3.4 avg; 4.55 as the sum of each workload's p90 | about 3.4 × p90 |
| Memory | 43.8 GiB | 52.4 GiB as the sum of each workload's max working set, which includes page cache | about 1 × |

On workers 61 to 63, all namespaces together, the 7-day maximum is 36.4 GiB of working set and 20.0 GiB of RSS.

Placement now, after this morning's drains (all namespaces):

| Worker | Allocatable | CPU requested | Memory requested | Real CPU (incl. outside pods) | Pod working set p95, summed (modeled) | Node memory used, 10:10 UTC (measured) |
| --- | --- | --- | --- | --- | --- | --- |
| 61 | 15.5 c / 41.8 GiB | 3.0 (19%) | 8.3 GiB (20%) | 1.8 (11%) | 6.3 GiB (15%) | 14% |
| 62 | 15.5 c / 22.2 GiB | 5.6 (36%) | 15.1 GiB (68%) | 1.5 (10%) | 13.0 GiB (59%) | 34% |
| 63 | 15.5 c / 41.8 GiB | 7.8 (50%) | 22.5 GiB (54%) | 2.6 (16%) | 20.0 GiB (48%) | 23% |

- **Real CPU is already even:** 10 to 16% of each worker.
- **The imbalance is memory share.** Measured node memory use (MemTotal minus MemAvailable) is 14%, 34% and 23% now, a 20-point gap. Its p95 in the window before this morning's drains was 32%, 34% and 32%.
- **It came from drains.** Each auto-update or maintenance drain pushes a worker's pods onto the others, and nothing moves them back. Requests that don't match use decide where those pods land.

Proposed request changes (7 days; p90 and p99 are of 5-minute CPU; memory is max working set unless RSS is shown):

| Workload | Now | Real use | Proposed |
| --- | --- | --- | --- |
| home-assistant/roborock | 1000m, 1Gi | p99 0.02 cores, max 0.10 GiB | 50m, 128Mi |
| servarr/byparr | 500m | p99 0.04; a headless browser that bursts | 200m |
| loki chunks-cache, results-cache | 500m each | 0.01 to 0.02 | 50m each. Opus rendered chart 7.7.0: setting `resources` replaces the computed block, so the values must restate the memory (1229Mi and 307Mi, request and limit). |
| app-authentik/authentik-worker | 500m, 1Gi | p99 0.04, max 0.29 GiB | 100m, 512Mi |
| app-authentik/authentik-server (2) | 250m each | p99 0.17 for both | 100m each |
| grafana (2) | 250m, 512Mi each | p90 0.11 for both; RSS 1.51 GiB for both | 100m, 768Mi each |
| renovate/renovate | 100m CPU | p90 0.36, p99 0.54 | 400m. Memory stays 4Gi, because `/tmp` is a memory-backed `emptyDir`. |
| servarr/slskd | 250m, 512Mi | p90 0.67, p99 0.88; RSS 0.78 GiB | 750m, 768Mi |
| paperless/paperless-embed | 256Mi | RSS 0.96 GiB with the model loaded | 1Gi |
| discord-windmill/openclaw | 1.5Gi | RSS 1.91 GiB | 2Gi |

Left alone on purpose:
- **tdarr-node:** real transcodes are not in the 7-day sample.
- **qbittorrent and alloy:** their working set is page cache.
- **CNPG:** changing its requests restarts the database cluster.
- **t3code pods:** they follow their own input-rotation rules.

These changes take CPU requests from 15.4 to about 13.1 cores and memory requests from 43.8 to about 44.4 GiB.

A request is not only a placement number. It also sets the container's CPU weight (cgroup `cpu.weight`), which decides who wins when CPU is contended (Kubernetes, "Resource Management for Pods and Containers"). That is why byparr keeps 200m and tdarr-node is unchanged.

### Placement simulation (simplified model, 300 random orders)

The model is a simplified version of the default kube-scheduler 1.36 resource scoring (NodeResourcesFit LeastAllocated plus BalancedAllocation), not kube-scheduler itself.
- It leaves out the other scoring plugins.
- It keeps pinned pods in place and spreads replicas over distinct nodes.
- It splits each workload's use evenly across its replicas.
- It sums each workload's p95 working set, which includes page cache, and leaves out the work namespaces and memory outside pods. So its shares differ from measured node memory: today's gap is 44 points in the model and 20 measured.

Spread is the gap between the highest and the lowest worker, in percentage points of allocatable.

| Scenario | Real CPU spread (median / p90) | Memory use spread (median / p90) |
| --- | --- | --- |
| Today's placement (modeled) | 6 | 44 |
| Re-place, today's requests, today's sizes | 7.5 / 10.2 | 15.9 / 28.7 |
| Re-place, today's requests, 61 and 63 at 64 GiB | 9.4 / 11.6 | 10.4 / 20.5 |
| Re-place, **proposed changes**, today's sizes | 7.4 / 9.5 | 14.1 / 22.9 |
| Re-place, **proposed changes**, 64 GiB | 5.6 / 7.9 | 10.6 / 22.3 |

What the model shows:
- **Re-placing pods** removes most of the modeled memory imbalance: 44 points becomes 10 to 16.
- **The proposed request changes** trim the tail a little.
- **64 GiB workers** lower the median memory spread from about 14 to about 11 points, because each pod is a smaller share of a bigger node. That is headroom, not a fix.
- **These are estimates,** not promised end states.

### Other facts

- **TrueNAS (VM 1200, 64 GiB):**
  - ARC is at 54 of 61.7 GiB, with a 95% hit rate over 7 days.
  - CPU is 7.5%.
  - The busiest `mpara-tank-lan` disk averages 17%, with a p95 of 46%.
- **CNPG:** three instances, -1 on 61, -2 on 62 and -11 on 63. Replication lag is 0, and the database is 3.3 GiB. The primary is on **62** since this morning's drains.
- **Prometheus:** prometheus-0 on 61 and prometheus-1 on 63, local-path, with hard anti-affinity.
- **Loki:** one instance on 61, local-path 15Gi, 0.41 GiB/day ingest, 31-day retention, with a `NotIn k3s-worker-62` affinity.
- **Agents:** homelab-0 (this agent) runs on 63 and the work runtime on 61; both are pinned.
- **Auto-update** (`1-proxmox/auto-update/README.md`):
  - It reboots one host per night from 05:00 UTC, each host every fourth night, when there are updates. The service may run for up to 5 hours (`TimeoutStartSec=5h`), for example while it waits for backups.
  - It cordons and drains that host's k3s VMs first. It runs kubectl through the QEMU guest agent of a master VM on another host.
  - worker-61 and worker-63 have `down=600`.
- **NUMA:**
  - Host `numa_balancing=1`. In the 25 to 30 minutes after the reboot it migrated about 4.2 M pages per HP host.
  - Host numastat shows about 100% local *allocations*. That shows where memory was allocated, not where vCPUs later read it (kernel docs, "Numa policy hit/miss statistics").

## Answers

### 1. The real constraint

Neither requests nor real use limit scheduling today: the highest requested share is 68% (memory on 62), and every pod fits.

Placement follows requests, and CPU requests are 3.4 times real use, so the scheduler balances numbers that don't match the load. The imbalance itself came from drains, which happen every few nights.

So three things are needed:
- **Requests that match use:** a small, reviewed PR.
- **One pass that re-places pods:** the PR's restarts plus a few targeted restarts.
- **Something that pulls the workers back after drains.** Without it, the balance lasts only until the next auto-update of an HP host.

Resizing VMs does none of these.

The established tool for the third is the Kubernetes descheduler with its `LowNodeUtilization` strategy (kubernetes-sigs/descheduler, release-1.36 README).
- It treats nodes as over- or under-used from their requested shares, by default, or from metrics.
- It evicts from over-used nodes, so the scheduler can place those pods on under-used ones.
- Within a node it evicts by pod priority, low first.
- It acts only when some node is below every configured threshold, and it evicts a limited number of pods per run. So it is best effort: it pulls toward balance but doesn't guarantee it.
- Only after the right requests are in place does it measure anything meaningful.

### 2. CPU per host and worker-62

- **No host is CPU-bound.**
  - Worker CPU wait averages 1.5 to 2.2%, and steal is at most 0.31 cores in the worst hour.
  - HP host p95 is about 7 busy threads on 8 physical cores, so the cores are fairly full at peak and the rest is hyper-threading.
  - The real high points are short bursts inside VM 1061 on takaros, most likely the work runtime.
- **Keep 61 and 63 at 16 vCPU.** Fewer vCPUs would only cap those bursts. The kubelet reports 15.5 allocatable cores against 8 physical cores per HP. That is harmless while all CPU requests together, about 13 cores, stay far below the three workers' allocatable.
- **Don't grow worker-62.** patroklos has 40 threads at 7% average, but worker-62's root disk is a zvol on TrueNAS (`sync=disabled`), and every TrueNAS stop takes 62 down. A bigger 62 would draw more pods there, which grows the part of the cluster that goes down with TrueNAS. At 24 GiB it already does its job: the third host for CNPG, and N-1 capacity.
- **Give TrueNAS nothing more.** Its ARC hit rate is 95%, and its CPU is at 7.5%.
- **master-52 resized to 4 vCPU and 6 GiB (D4), on 2026-12-21.** It had 10 vCPU and 12 GiB but used 0.45 cores and about 3 GiB. The shrink freed 6 GiB on patroklos.

### 3. Worker memory and N-1

N-1 here means one HP host down: the other HP worker plus 62 carry the movable pods, and pods pinned to the down host's disk wait.

| Size of 61 and 63 | Allocatable left with one HP down | Requests (45.9 GiB, all namespaces) | Working-set peak (36.4 GiB, all namespaces) |
| --- | --- | --- | --- |
| 44 GiB (today) | 64.0 GiB | 72% | 57% |
| 64 GiB | 83.9 GiB | 55% | 43% |
| 80 GiB | 99.8 GiB | 46% | 36% |

These are cluster totals. They don't prove that each node fits after a failover, because local-path pins, replica spreading and per-node fit all apply.

- **Today's 44 GiB already survives N-1 on the totals.** The honest value of 64 GiB is headroom: future apps, more page cache, and less risk of a per-node squeeze during a failover.
- **80 GiB buys nothing measured.**
- **Spare RAM:** before any change, takaros has about 64 GiB free and evanthoulaki about 128 GiB. Nick's two VMs fit with room to spare either way.
- **Cost:** growing 61 and 63 costs no extra downtime if the change waits for each host's next auto-update reboot (see O2).

### 4. NUMA

Leave it to the kernel: `numa: 0`, no `affinity`, and host automatic NUMA balancing on.
- **CPUs:** each E5-2623 v4 socket has 4 cores and 8 threads, so a 16-vCPU worker always runs on both sockets. `affinity` to one node would give it 8 threads for 16 vCPUs.
- **Binding:** `numa: 1` with `numaN: hostnodes=…,policy=bind` (`man qm`) would bind guest memory to host nodes. On evanthoulaki's uneven nodes (125.8 and 63.0 GiB), a bound node can run out while the host still has free memory. Unbound, allocations fall back to the other node.
- **Locality:** the evidence shows where memory is allocated and that pages follow threads; it doesn't prove each vCPU reads locally. Nothing measured shows memory latency or bandwidth as a problem, so no change is justified.
- **takaros:** each node has 63 GiB, so a 64 GiB worker can't sit in one node there anyway.
- **Memory hotplug:** `numa: 1` is also what memory hotplug needs (`man qm`), which would allow grows without a restart. It's untested on these guests, so it's not part of this design.

### 5. Placement

- **Nick's two 8 GiB VMs:** on evanthoulaki, with `balloon` equal to memory and 2 vCPU each. It has the most free RAM, and its worker doesn't carry the work runtime's bursts.
- **CNPG:** keep one instance per host, and keep the **primary on 61**. 62's disk is the TrueNAS zvol with `sync=disabled`, so a TrueNAS crash while 62 holds the primary loses the last seconds of commits.
  - The main README has no "move the primary" procedure; it is only in the 2026-12-07 spec. The design adds it to the README:
    1. Cordon **63 first, then 62**.
    2. CNPG moves the primary off the cordoned node, and 61 is the only choice. If 62 were cordoned first, the primary could land on 63.
    3. Check that the primary and two replicas are Ready.
    4. Uncordon both.
  - The `kubectl cnpg promote` plugin would do it in one step, but it isn't installed.
  - Auto-update cordons 61 every fourth night, so the primary will leave 61 again. A warning alert when the primary has been on worker-62 for an hour says when to move it back. It matches the node, not an instance name, because instance names change: `(cnpg_pg_replication_in_recovery == 0) * on (namespace, pod) group_left(node) kube_pod_info{node="k3s-worker-62"}`. Run against Prometheus at 10:10 UTC, it returns `postgres-cluster-2`, today's primary.
- **Prometheus:** keep one replica on each HP worker.
- **Loki:** keep the single local-path instance on 61. Moving it to object storage on TrueNAS is a separate project.
- **worker-62 and TrueNAS:** 31 single-copy apps run on 62 today. 11 of them use TrueNAS storage and go down with TrueNAS anyway. The other 20 go down only because they sit on 62; examples are argocd-application-controller, byparr, immich-server and the mcp-hub pods.
  - Planned TrueNAS stops already drain 62 first, so those pods move in time.
  - An unplanned TrueNAS crash costs them about 5 minutes until the node is marked unreachable.
  - No change is proposed. The rebalance leaves fewer pods on 62.

### 6. Shape

One worker per host stays right.
- **Why it still holds:** hostname spread equals host spread, which keeps CNPG, Prometheus, Alertmanager and the pooler on separate hosts and avoids the 2026-12-04 drain failure.
- **The hosts are unequal,** and that is handled by sizing:
  - equal HP workers;
  - a small worker on the TrueNAS host;
  - spare RAM for VMs.
- **Rejected:**
  - Two workers on evanthoulaki: brings back two copies on one host.
  - A big worker-62: more of the cluster goes down with TrueNAS (see 2).
  - No worker-62: CNPG loses its third host.

### 7. CPU upgrade path (only if CPU becomes the ceiling)

CPU is not the ceiling today. If it becomes one, the cheapest path is a same-socket E5-2600 v4 swap.
- The DL380 Gen9 already runs v4 CPUs, and both CPUs in a server must match (QuickSpecs DA-15034 v48).
- These CPUs support memory up to 2400 MT/s, but DIMM type and population decide the speed reached.
- QuickSpecs contradicts itself on heatsinks. The general note says CPUs up to 120 W ship with the standard heatsink. But the 2680 v4, 2690 v4, 2697A v4 and even the 85 W 2620 v4 kits each say "ships with a High Performance Heatsink" (795235-B21). Check which heatsinks are fitted before buying.

| CPU | Cores / threads | TDP | HPE DL380 Gen9 kit | Used price on finn.no, 2026-12-12 |
| --- | --- | --- | --- | --- |
| E5-2680 v4 | 14 / 28 | 120 W | 817951-B21 | 150 kr (item 462953175), 220 kr (item 378149511), each |
| E5-2690 v4 | 14 / 28 | 135 W | 817959-B21 | 790 kr for 2 (item 482660994) |
| E5-2697A v4 | 16 / 32 | 145 W | 817955-B21 | 1,090 kr for 2 (item 480982412) |

- **The pick:** 2 × E5-2680 v4 per host, about 300 to 450 kr per host. That takes each HP from 8 to 28 cores, at about 70 W more per host at full load. Check the 2 × 500 W supplies with HPE Power Advisor.
- **Prices:** deals.epaflix.com searches RAM only (`kind=ram`), so these are single finn.no listings, and they change daily.
- **Downtime:** about 45 minutes with the host powered off, one host at a time. Its master, worker, Pi-hole and other VMs go down for that time.
- **Trigger:** worker CPU wait above 10% averaged over a week, or worker steal above 1 core in the worst hour of a week. Host p95 is not used, because it counts hyper-threads.

## Options

All options put Nick's VMs on evanthoulaki when he asks.

### O1: right-size and rebalance once

1. **PR: the request changes in the table above** (Git; Argo syncs). Each changed app restarts once and is re-placed. Who: agent. Downtime: seconds to about a minute per app, with a short outage for Recreate apps such as slskd. Rollback: revert the PR.
2. **CNPG primary to 61:** 63-then-62 cordon, as in 5. Who: agent. Downtime: a few seconds of write pause during the switchover. Rollback: none needed; the primary stays on a healthy instance.
3. **One targeted pass:** `kubectl rollout restart` of the largest movable Deployments on the fullest worker, one at a time, until each worker's CPU and memory requested shares are within about 10 points. Who: agent. Downtime: per app as in step 1. Rollback: none needed.

Result: the imbalance is gone today, but it comes back with the next auto-update drain of an HP host, which can be every few nights.

### O2 (recommended): O1, plus a staged rebalance tool, plus 64 GiB at the next reboot

1. to 3. As in O1.
4. **Staged rebalance tool:** a PR adding the descheduler (kubernetes-sigs Helm chart, release 1.36, kind CronJob), first with `--dry-run`, once a day at 11:00 UTC. That is after the auto-update service's 5-hour limit (05:00 to 10:00 UTC) and the Saturday kured window (07:00 to 10:00 UTC).
   - After the next HP auto-update, compare the dry run's planned evictions with the measured node memory gap.
   - Turn on real evictions only if the gap is above 15 points and the planned evictions are sensible. Otherwise, remove it.
   - Who: agent. Downtime: none in dry run; afterwards seconds to a minute per evicted pod, only when a worker is out of balance. Rollback: revert the PR.

   The policy:
   - a top-level `nodeSelector` of `kubernetes.io/hostname in (k3s-worker-61,k3s-worker-62,k3s-worker-63)`, so the masters and worker-64 don't shift the mean. In release 1.36 this selector filters the node list the descheduler works on (`pkg/descheduler/descheduler.go`, `nodeSelectorFromPolicy`);
   - only `LowNodeUtilization`, with `useDeviationThresholds` of about 10 points around the mean of those three;
   - `evictionLimits` of 2 pods per node per run, and `nodeFit: true`;
   - `PodsWithPVC` protection with `protectedStorageClasses` `local-path` and `gpu-local`, because those pods can only come back on the same node. `nodeFit` checks the pod's own affinity, not its volume's;
   - `PodsWithLocalStorage` unprotected, so emptyDir pods can move;
   - `evictableNamespaces.exclude` with exact names, because the match is an exact set lookup (`pkg/descheduler/pod/pods.go`): `t3code-homelab`, `t3code-work`, `t3-build-homelab`, `mcp-hub-homelab`, `mcp-hub-work`, `postgres-system`, `kube-system`.
5. **CNPG alert:** a PR adding a warning when the primary has been on worker-62 for an hour. Who: agent. Downtime: none. Rollback: revert the PR.
6. **61 and 63 to 64 GiB, at the next auto-update reboot:** `qm set 1061 --memory 65536 --balloon 65536`, and the same for 1063, now.
   - The change stays pending until the host reboots. The auto-update reboot drains and restarts the worker anyway, so there is no extra downtime. Expected about 2026-12-14 for takaros and 2026-12-15 for evanthoulaki, if those hosts have updates.
   - Who: agent, for the two `qm set` commands.
   - Check after each reboot: `qm config`, MemTotal in the guest, node allocatable.
   - Rollback: `qm set --revert memory,balloon` while still pending, or set back to 45056 and wait for the next reboot.
   - A drain and restart now is possible too. For 63 it would run as a detached script on evanthoulaki, because the agent pod lives on 63.

Result: requests match use, a tested best-effort tool pulls the workers back toward balance after drains, the primary is watched, and 64 GiB of headroom arrives without an extra outage. The rest of the new RAM stays free for VMs.

### O3: O2, plus the CPU upgrade when the trigger fires

O2 now. Buy and fit 2 × E5-2680 v4 per HP host only when the trigger in 7 fires. Who: the owner buys and fits them; the agent drains the host's worker before and checks it after. Downtime: about 45 minutes per host, one host at a time. Rollback: refit the E5-2623 v4.

## Host memory after O2 (configured guest memory)

| Host | MemTotal | Guests | Configured | Free (about 3 GiB kept for the host) |
| --- | --- | --- | --- | --- |
| takaros | 125.8 | nick 4, master-51 6, worker-61 **64**, Pi-hole 0.5, jump-box 0.5 | 75.0 | 47.8 |
| evanthoulaki | 188.8 | pdm 4, vidar 3, master-53 6, worker-63 **64**, Pi-hole 0.5, nick-2 12 | 89.5 | 96.3 |
| patroklos | 125.8 | TrueNAS 64, worker-62 24, master-52 6, PBS 8, Pi-hole 0.5 | 102.5 | about 16 after its 4 GiB ARC (MemAvailable 25.1, historical) |
| shypowder | 31.3 | worker-64 25.6, Pi-hole 0.5 | 26.1 | 2.2, unchanged |

These are configured budgets, not measured free memory.

## The Dec 22 check

Proposed prompt changes:
1. **Context:**
   - the chosen worker sizes;
   - host RAM since 2026-12-12: takaros 125.8 GiB, evanthoulaki 188.8 GiB;
   - nick on takaros; vidar and Nick's VMs on evanthoulaki;
   - the CNPG primary's intended home on 61;
   - the PR numbers.
2. **Window:** from the end of step 3 (and step 4 if chosen), not 14 days, because resizes and drains fall inside 14 days.
3. **Baseline:** the snapshot taken right after step 3. Compare measured node memory use, requested shares (% of allocatable) and CPU wait, not raw cores.
4. **Rule:** flag any of 61, 62 and 63 whose CPU or memory requested share is at least 1.5 times the lowest of the three. Report the descheduler's planned or real evictions per run, if it exists.
5. **Hosts:** configured guest memory against MemTotal, and worker CPU wait and steal against the trigger in 7.
6. Keep the root-disk check (above 85%) and the NFS and iSCSI stall check.

## Risks

- **R1. Lower requests also lower CPU weight under contention.** byparr's request is above its p99. renovate (400m against p90 0.36 and p99 0.54) and slskd (750m against p90 0.67 and p99 0.88) sit between p90 and p99, so their top 1% of 5-minute samples exceed the request. 7 days can miss a monthly job.
- **R2. The descheduler restarts single-copy apps** when it evicts them. The dry-run stage, `evictionLimits` and the deviation threshold over 61 to 63 keep that to a few pods, after a drain.
- **R3. CNPG can move the primary again** at any cordon or failover. The alert and the procedure cover it.
- **R4. Unattended application of the 64 GiB change.** The pending change applies at an unattended reboot; it only grows memory, and the checks run afterwards.
- **R5. finn.no prices are single used listings** and change daily. Check fitted heatsinks and the power supplies before buying.

## Council disagreements kept

- **"The 36.4 GiB working-set peak excludes the work namespaces"** (Astra, round 1). It doesn't: that query has no namespace filter.
- **"QuickSpecs doesn't require matching CPUs"** (Opus, round 2). It does: "Up to 2 processors supported. Mixing different processor models is not supported" (DA-15034 v48, page 20).
- **"The descheduler README doesn't say it evicts by priority"** (Opus, round 2). It does: release-1.36 README, "Pod Evictions": in `LowNodeUtilization`, "pods are evicted by their priority from low to high".
- **When to add the descheduler.** Astra: only after one drain proves it is needed. Opus: now. Sol: reasonable, but not proven until validated. The dry-run stage in O2 step 4 is the compromise.

## Not in scope

- Memory hotplug.
- Loki on object storage.
- The t3code pods' resources.
- Buying anything.
