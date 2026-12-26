# T3 runners

Each T3 namespace (`t3code-homelab`, `t3code-work`) has a `t3code-runner` DaemonSet. Agents run CPU-heavy commands
there with `/scripts/t3-offload <command>`, so a full test suite no longer fills the T3 pod's node. Homelab and work
runners share nothing: separate namespaces, keys, caches and network policies.

Benchmark of 2026-12-17 (HolyArrs `go test ./...`, same commit, 16-core workers): two suites on one node ran each
package 1.71x slower than one alone (median). A suite sent to an idle runner ran 1.02x. Worker-61 ran it 4.57x slower
because the Postgres, Prometheus and Loki disks there kept 3 to 4 cores in iowait, so runners skip it. Worker-64 is
skipped for its 4 cores. Test temp files in RAM made packages 0.62x the time.

## How a command runs

`t3-offload` (in `/scripts` of the T3 pod):

1. Resolves the headless Service `t3code-runner` to the ready runner pods.
2. Under a pod-local lock, scores each runner by CPU plus IO pressure (`/proc/pressure` avg10, node-wide) and adds 100
   per job this pod already runs there. It takes the lowest score.
3. Copies `~/.local/sdk` and `~/.local/bin`, then the repository root without `.git` and `node_modules`, with
   `rsync --delete` to the same absolute paths on the runner. Remote `node_modules` and build caches stay.
4. Runs the command over SSH in the same directory with the caller's `PATH`. The remote stdin stays open while the
   client lives; when it closes, the runner stops the command's process group.
   `GRADLE_OPTS` turns the Gradle daemon off, because daemons left behind by earlier jobs filled the 8 GiB limit on
   2026-12-26. Setting `GRADLE_OPTS` inside the command replaces that default.

The runner image is the T3 image's Node base plus the same Debian packages, so tools
behave the same. Language toolchains come from the T3 pod's `~/.local/sdk`, so a runner always has the version the
agent installed. [SpyrosPsarras/t3-runtime](https://github.com/SpyrosPsarras/t3-runtime) builds it (`runner/` there) and
publishes `runner-latest`; Renovate moves the digest in `runner.yaml`. The image changes rarely, so
running jobs are not cut by the T3 image's frequent updates.

Each runner's home (`/home/t3`, caches and synced checkouts) is a 60 GiB disk emptyDir. It survives container
restarts and kured reboots, not pod replacement. Checkouts unused for 7 days are deleted. `/tmp` is 4 GiB of RAM
inside the 8 GiB memory limit. There is no CPU limit.

## Keys and network

The PreSync hook Job `t3code-runner-keygen` creates the immutable Secret `t3code-runner-ssh` once: a client key, the
runners' host key and a `known_hosts` line. The T3 container mounts only the client key and `known_hosts`; the
runners mount only the host key and `authorized_keys`. The client checks the host key strictly. Nothing is in Git.

To rotate the keys, delete Secret `t3code-runner-ssh` in the namespace, let Argo CD sync, then restart the runner pods
and the T3 pod.

NetworkPolicy `t3code-runner` admits TCP 2222 only from the namespace's T3 pod and lets runners reach DNS and the
public internet, not the LAN or cluster services. `t3code-runner-client` lets the T3 pod reach the runners.

## Tests

`T3_RUNNER_IMAGE=<image> smoke.sh` runs two runners and a client from that image in Docker. It checks the working directory, exit code
and streams, toolchain and delete sync, spreading two jobs, cancelling before and after the command starts, and
refusing a changed host key, a missing key and directories outside `$HOME`. CI runs it on the pinned image in the `t3-runner` job.
