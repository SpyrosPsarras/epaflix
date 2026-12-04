# Proxmox auto-update Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Each Proxmox node installs all updates and reboots on its own, one node per night, with k3s drained first and only failures reaching Discord.

**Architecture:** One bash script, `pve-auto-update`, runs on every node from a 04:30 timer. It picks today's node, checks the cluster, silences alerts, drains the node's k3s VMs through the guest agent of a k3s master on another node, runs `dist-upgrade` and reboots. A boot-time unit finishes the run: it waits for k3s and guests, uncordons, and on patroklos waits for TrueNAS iSCSI. State lives in `/etc/pve/auto-update/`.

**Tech Stack:** bash, systemd timer and oneshot units, `pvesh` (guest-agent exec, cluster status, tasks), `k3s kubectl` inside a master VM, `amtool` inside an Alertmanager pod, `mail` to root, Proxmox vzdump jobs.

**Spec:** `docs/superpowers/specs/2026-12-02-proxmox-auto-update-design.md`

## Global Constraints

- Rotation order: `shypowder takaros evanthoulaki patroklos`. Today's node is index `(epoch_seconds / 86400) % 4`.
- Timer: daily 04:30 node time (Europe/Oslo). No new run starts after 06:00.
- vzdump jobs: `backup-ef3c2d49-5f5a` at 21:00, `backup-9b5ad67c-76dd-4bb5-a693-d9fe63b85dbc` at 22:00.
- Drain settings, from kured: `--ignore-daemonsets --delete-emptydir-data --pod-selector=drain.epaflix.com/skip!=true --grace-period=60 --timeout=15m`.
- Upgrade: `DEBIAN_FRONTEND=noninteractive apt-get -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold -y dist-upgrade`.
- Silence: matchers `alertname=~".+"` and `alertname!="Watchdog"`, 75 minutes, author `pve-auto-update`.
- After boot: wait up to 30 minutes for this node's k3s nodes. On patroklos, TrueNAS `192.168.10.200:3260` must answer within 600 s of the reboot.
- State dir `/etc/pve/auto-update/`: `failed` (rotation stops while it exists), `pending-<node>` (written before reboot), `silence-<node>` (silence ID).
- Report only failures and skips, by `mail -s "pve-auto-update: <node> <what>" root`. Successful runs log to the journal only.
- No new secret anywhere. No change to a node outside the files and units this plan installs.
- Live steps (marked **LIVE**) are approved by Spyros: the backup move, the catch-up runs, the install and one Discord test message.
- Rebase onto `origin/main` before every commit.

## Review Focus

1. A node whose k3s master is the only one reachable: the script must pick a master VM running on another node, and skip if none is running (Task 2 test `no_remote_master`).
2. `/etc/pve` read-only because the cluster lost quorum: writing a marker fails, so the run must stop before draining (Task 2 test `not_quorate`).
3. A drain that succeeds on one k3s VM and fails on the next: both must be uncordoned (Task 2 test `drain_partial`).
4. A reboot that never comes back to k3s Ready within 30 min: report, marker, expire the silence (Task 3 test `k3s_timeout`).
5. The boot unit running on a normal reboot with no pending run: it must do nothing (Task 3 test `no_pending`).

---

### Task 1: LIVE. Move the backups earlier

**Files:**
- Modify: `1-proxmox/pbs/jobs.cfg` (schedules, and add 1033,1034,1035 to the 22:00 job's vmid as it is live)
- Modify: `1-proxmox/pbs/verification.cfg` (comment), `1-proxmox/pbs/datastore-usage-alert.sh` (the "before the 01:00 job" text)

- [ ] **Step 1:** On one node, `pvesh set /cluster/backup/backup-ef3c2d49-5f5a --schedule 21:00` and `pvesh set /cluster/backup/backup-9b5ad67c-76dd-4bb5-a693-d9fe63b85dbc --schedule 22:00`. Expected: `pvesh get /cluster/backup` shows both, and `next-run` is today 21:00 and 22:00.
- [ ] **Step 2:** Update the git files to match `/etc/pve/jobs.cfg` exactly (`diff` empty).
- [ ] **Step 3:** Commit with the message `chore(pbs): backups run at 21:00 and 22:00, clear of the node update window`.

### Task 2: The run path

**Files:**
- Create: `1-proxmox/auto-update/pve-auto-update.sh`, `1-proxmox/auto-update/pve-auto-update.test.sh`

**Interfaces:**
- Produces: `pve-auto-update.sh run` and `pve-auto-update.sh after-boot`, both exit 0 when they finish or skip as designed and non-zero only on their own errors. When sourced (`BASH_SOURCE != $0`) it defines functions without running. Each external call goes through one function the test overrides: `pvesh_json`, `guest_exec <node> <vmid> <args...>` (prints stdout, returns the command's exit code), `kubectl_remote <args...>` (a `k3s kubectl` through `guest_exec` on a running master on another node), `apt_run`, `notify <subject> <body>`, `do_reboot`, `port_open <host> <port>`, `now`, `nap`.

- [ ] **Step 1: Write the tests** with those functions overridden, recording calls:
  - `not_today`: a node whose index is not today's exits 0 with no other call.
  - `failed_marker`: `failed` exists, so it reports a skip and makes no drain or apt call.
  - `not_quorate`: cluster status not quorate or a node offline, so it skips with a report.
  - `backup_running`: a running vzdump task while `now` is before 06:00 makes it wait; after 06:00 it skips with a report.
  - `k3s_not_ready`: one k3s node not Ready or cordoned, so it skips with a report.
  - `nothing_to_do`: the simulated upgrade lists nothing, so it exits 0 with no report, drain or silence.
  - `no_remote_master`: no master VM running on another node, so it skips with a report.
  - `drain_partial`: the drain fails on the second k3s VM, so both are uncordoned, the silence expires, `failed` is written, a report goes out, and there's no apt call.
  - `apt_fails`: uncordon, expire the silence, write `failed`, report, no reboot.
  - `happy_path`: silence added and its ID saved, the k3s VMs drained, `pending-<node>` written with the epoch and k3s VM names, apt run, reboot called, no report.
- [ ] **Step 2: Run the tests.** `bash 1-proxmox/auto-update/pve-auto-update.test.sh`. Expected: FAIL, because the script doesn't exist.
- [ ] **Step 3: Write the run path.**
  - The k3s VMs on this node are running VMs named `k3s-*` in `pvesh get /cluster/resources --type vm`.
  - A running vzdump is a `/cluster/tasks` entry with type `vzdump` and no `endtime`.
  - `guest_exec` polls `agent/exec-status` once a second, for up to 400 s.
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** with the message `feat(proxmox): nodes update and reboot one per night`.

### Task 3: The after-boot path

**Files:**
- Modify: `1-proxmox/auto-update/pve-auto-update.sh`, `1-proxmox/auto-update/pve-auto-update.test.sh`

- [ ] **Step 1: Write the tests:**
  - `no_pending`: no `pending-<node>`, so it exits 0 with no calls.
  - `happy_boot`: the k3s nodes are Ready, so it uncordons them, every `onboot` guest on this node is running, `pending-<node>` is removed, and there's no report. The silence is left to run out.
  - `k3s_timeout`: not Ready after 30 minutes of `now`, so it writes `failed`, expires the silence, reports, and still tries to uncordon.
  - `guest_down`: an `onboot: 1` guest is stopped, so it's a failure as above.
  - `truenas_slow`: on patroklos, `port_open 192.168.10.200 3260` is first true 601 s after the `pending` epoch, so it's a failure. At 300 s it's a success, and the seconds are logged.
- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Write `after-boot`.**
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** with the message `feat(proxmox): the boot unit finishes a node update and reports failures`.

### Task 4: Units, README, CI, and the nebula-sync gap

**Files:**
- Create: `1-proxmox/auto-update/pve-auto-update.service` (oneshot, `ExecStart=/usr/local/sbin/pve-auto-update run`, `TimeoutStartSec=3h`)
- Create: `1-proxmox/auto-update/pve-auto-update.timer` (`OnCalendar=*-*-* 04:30:00`, `Persistent=false`)
- Create: `1-proxmox/auto-update/pve-auto-update-boot.service` (oneshot, `After=pve-guests.service network-online.target`, `ExecStart=/usr/local/sbin/pve-auto-update after-boot`, `TimeoutStartSec=45min`, `WantedBy=multi-user.target`)
- Create: `1-proxmox/auto-update/README.md`. It covers install, check (`systemctl list-timers pve-auto-update.timer`, `journalctl -u pve-auto-update -u pve-auto-update-boot`), clearing a failure (`rm /etc/pve/auto-update/failed` after fixing the cause), a run by hand (`pve-auto-update run --now` skips the today and 06:00 checks), and roll-back (disable the timer).
- Modify: `.github/workflows/ci.yml` (add the test next to the pihole tests)
- Modify: `2-k3s/maintenance/nebula-sync-cronjob.yaml` (schedule `17 0-3,8-23 * * *` and one header line saying why)

- [ ] **Step 1:** Add `--now` to `run`, with a test that it bypasses only the today and 06:00 checks.
- [ ] **Step 2: Run** `bash 1-proxmox/auto-update/pve-auto-update.test.sh`, `systemd-analyze verify` on the three units in a `debian:trixie` `t3-run` container, and `kustomize build 2-k3s/maintenance`. Expected: PASS and no warnings.
- [ ] **Step 3: Commit** with the message `feat(proxmox): timer, boot unit and README for node updates`. Open the PR and merge it (sol-loop first).

### Task 5: LIVE. Install, catch up, enable

- [ ] **Step 1:** Install the script and units on all four nodes, with `pve-auto-update-boot.service` enabled and the timer not enabled.
- [ ] **Step 2: Send one test message.** `mail -s "pve-auto-update: test, ignore" root` from shypowder. Expected: it appears in Discord.
- [ ] **Step 3: Catch up each node.** One at a time, in rotation order, run `pve-auto-update run --now` and watch it. Expected:
  - the drain succeeds;
  - pve-manager reaches 9.3.x;
  - the node reboots;
  - the boot unit logs success and removes `pending-<node>`;
  - all four Pi-holes answer, and `.30` is back on CT 1030 after evanthoulaki.

  On patroklos, record the TrueNAS seconds.
- [ ] **Step 4: Enable the timer** on the nodes. patroklos joins only if TrueNAS answered within 300 s; otherwise report and leave its timer off. Expected: `systemctl list-timers` shows the next 04:30.
