#!/usr/bin/env python3
import copy
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

FILES = Path(__file__).resolve().parents[1] / "files"
SPEC = importlib.util.spec_from_file_location("ha", FILES / "ha.py")
ha = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ha)
DIRS = ("quota-data", "bridge-data")


class FakeKube:
    def __init__(self):
        self.lease = None
        self.version = 0
        self.roles = []
        self.fail = False

    def bump(self, spec):
        self.version += 1
        self.lease = {"metadata": {"name": "lease", "resourceVersion": str(self.version)}, "spec": spec}
        return copy.deepcopy(self.lease)

    def get_lease(self):
        if self.fail:
            raise OSError("api down")
        return copy.deepcopy(self.lease)

    def create_lease(self, spec):
        if self.lease is not None:
            raise ha.Conflict("exists")
        return self.bump(spec)

    def replace_lease(self, lease, spec):
        if lease["metadata"]["resourceVersion"] != self.lease["metadata"]["resourceVersion"]:
            raise ha.Conflict("stale")
        return self.bump(spec)

    def set_role(self, active, pod=None):
        self.roles.append(active if pod is None else (pod, active))


class FakeStore:
    def __init__(self, rows=None):
        self.rows = dict(rows or {})
        self.saves = []
        self.owner = None

    def load(self, token, still_leader):
        if not still_leader():
            raise ha.Fenced("lease deadline passed during restore")
        self.owner = token
        return dict(self.rows)

    def save(self, token, changed, removed):
        if token != self.owner:
            raise ha.Fenced("another pod restored the plugin state")
        self.saves.append((dict(changed), list(removed)))
        self.rows.update(changed)
        for key in removed:
            self.rows.pop(key, None)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class HaTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.state = root / "plugins"
        self.ha_dir = root / "ha"
        self.ha_dir.mkdir()
        self.clock = Clock()
        for target, value in (("STATE_ROOT", self.state), ("STATE_DIRS", DIRS), ("HA_DIR", self.ha_dir),
                              ("READY", self.ha_dir / "ready"), ("RUNNING", self.ha_dir / "running")):
            patcher = patch.object(ha, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(ha, "now", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(ha, "port_open", lambda port: True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.kube = FakeKube()

    def elector(self, name, store=None):
        return ha.Elector(self.kube, store or FakeStore(), name)

    def test_first_pod_creates_the_lease_restores_state_and_goes_active(self):
        store = FakeStore({"quota-data/state.json": b'{"a":1}', "bridge-data/tokens.json": b"{}"})
        (self.state / "quota-data").mkdir(parents=True)
        (self.state / "quota-data" / "stale.json").write_text("old")
        one = self.elector("pod-a", store)
        one.tick()
        self.assertTrue(one.leader)
        self.assertFalse(ha.READY.exists())
        one.restore()
        self.assertTrue(ha.READY.exists())
        self.assertEqual((self.state / "quota-data" / "state.json").read_bytes(), b'{"a":1}')
        self.assertFalse((self.state / "quota-data" / "stale.json").exists())
        one.tick()
        self.assertEqual(self.kube.roles, [False, True])

    def test_standby_waits_a_full_lease_on_its_own_clock_before_taking_over(self):
        one, two = self.elector("pod-a"), self.elector("pod-b")
        one.tick()
        two.tick()
        self.assertFalse(two.leader)
        self.clock.now += ha.LEASE_SECONDS - 1
        two.tick()
        self.assertFalse(two.leader)
        self.clock.now += 1
        two.tick()
        self.assertTrue(two.leader)
        self.assertEqual(self.kube.lease["spec"]["holderIdentity"], "pod-b")
        self.assertEqual(self.kube.lease["spec"]["leaseTransitions"], 1)

    def test_takeover_removes_the_active_label_from_the_old_holder(self):
        one, two = self.elector("pod-a"), self.elector("pod-b")
        one.tick()
        two.tick()
        self.clock.now += ha.LEASE_SECONDS
        two.tick()
        self.assertIn(("pod-a", False), self.kube.roles)
        self.assertIsNone(two.previous)

    def test_renewals_keep_the_standby_out(self):
        one, two = self.elector("pod-a"), self.elector("pod-b")
        one.tick()
        for _ in range(30):
            self.clock.now += ha.RETRY
            one.tick()
            two.tick()
        self.assertTrue(one.leader)
        self.assertFalse(two.leader)

    def test_holder_fences_itself_before_a_standby_can_take_over(self):
        # deadline, watchdog poll 0.5s, run-script poll 1s, TERM grace 3s
        self.assertLess(ha.RENEW_DEADLINE + 0.5 + 1 + 3, ha.LEASE_SECONDS)
        one = self.elector("pod-a")
        one.tick()
        one.restore()
        self.assertTrue(ha.READY.exists())
        self.kube.fail = True
        self.clock.now += ha.RENEW_DEADLINE + 0.1
        with patch.object(one.stopping, "wait", side_effect=[False, True]):
            one.watchdog()
        self.assertFalse(one.leader)
        self.assertFalse(ha.READY.exists())

    def test_renewal_deadline_counts_from_before_the_lease_call(self):
        one = self.elector("pod-a")
        slow = self.kube.get_lease

        def delayed():
            self.clock.now += 5
            return slow()
        self.kube.get_lease = delayed
        started = self.clock.now
        one.tick()
        self.assertEqual(one.last_renew, started)

    def test_renewal_moves_the_ready_deadline(self):
        one = self.elector("pod-a")
        one.tick()
        one.restore()
        self.assertEqual(ha.READY.read_text(), f"{int(self.clock.now) + ha.RENEW_DEADLINE}\n")
        self.clock.now += ha.RETRY
        one.tick()
        self.assertEqual(ha.READY.read_text(), f"{int(self.clock.now) + ha.RENEW_DEADLINE}\n")

    def test_a_late_lease_reply_does_not_activate(self):
        one = self.elector("pod-a")
        slow = self.kube.get_lease

        def late():
            self.clock.now += ha.RENEW_DEADLINE + 1
            return slow()
        self.kube.get_lease = late
        one.tick()
        self.assertFalse(one.leader)

    def test_a_holder_that_cannot_restore_leaves_the_lease(self):
        class DownStore(FakeStore):
            def load(self, token, still_leader):
                raise OSError("database down")
        one = self.elector("pod-a", DownStore())
        with patch.object(ha, "port_open", lambda port: False):
            for _ in range(ha.UNHEALTHY_SECONDS // ha.RETRY + 2):
                one.tick()
                one.restore()
                self.clock.now += ha.RETRY
        self.assertFalse(one.leader)
        self.assertGreater(one.paused_until, self.clock.now)

    def test_a_restore_after_the_renew_deadline_does_not_claim_the_state(self):
        store = FakeStore()
        one = self.elector("pod-a", store)
        one.tick()
        self.clock.now += ha.RENEW_DEADLINE + 1
        one.restore()
        self.assertIsNone(store.owner)
        self.assertFalse(ha.READY.exists())

    def test_an_old_holder_cannot_overwrite_state_after_a_new_restore(self):
        store = FakeStore()
        old, new = self.elector("pod-a", store), self.elector("pod-b", store)
        old.tick()
        old.restore()
        new.leader, new.last_renew = True, self.clock.now
        new.restore()
        (self.state / "quota-data" / "state.json").write_bytes(b"stale")
        old.sync()
        self.assertEqual(store.saves, [])
        self.assertFalse(old.leader)

    def test_holder_with_a_dead_proxy_leaves_the_lease_to_the_standby(self):
        one, two = self.elector("pod-a"), self.elector("pod-b")
        one.tick()
        one.restore()
        with patch.object(ha, "port_open", lambda port: False):
            for _ in range(ha.UNHEALTHY_SECONDS // ha.RETRY + 2):
                self.clock.now += ha.RETRY
                one.tick()
        self.assertFalse(one.leader)
        self.assertFalse(ha.READY.exists())
        for _ in range(ha.LEASE_SECONDS // ha.RETRY + 1):
            self.clock.now += ha.RETRY
            one.tick()
            two.tick()
        self.assertTrue(two.leader)
        self.assertFalse(one.leader)

    def test_stepping_down_drops_a_pending_label_cleanup(self):
        one = self.elector("pod-a")
        one.tick()
        one.previous = "pod-b"
        one.step_down("test")
        self.assertIsNone(one.previous)

    def test_losing_a_renewal_race_steps_down_at_once(self):
        one = self.elector("pod-a")
        one.tick()
        one.restore()
        self.kube.bump({**self.kube.lease["spec"], "holderIdentity": "pod-b"})
        one.tick()
        self.assertFalse(one.leader)
        self.assertFalse(ha.READY.exists())

    def test_restore_after_losing_the_lease_does_not_start_the_proxy(self):
        one = self.elector("pod-a")
        one.tick()
        one.leader = False
        one.restore()
        self.assertFalse(ha.READY.exists())
        self.assertFalse(one.restored)

    def test_sync_uploads_changed_and_removed_files_only(self):
        store = FakeStore({"quota-data/state.json": b"1", "quota-data/history.json": b"h"})
        one = self.elector("pod-a", store)
        one.tick()
        one.restore()
        (self.state / "quota-data" / "state.json").write_bytes(b"2")
        (self.state / "quota-data" / "history.json").unlink()
        (self.state / "quota-data" / "state.lock").write_bytes(b"")
        (self.state / "quota-data" / "state.json.tmp").write_bytes(b"partial")
        (self.state / "bridge-data" / "tokens.json").write_bytes(b"t")
        one.sync()
        self.assertEqual(store.saves, [({"quota-data/state.json": b"2", "bridge-data/tokens.json": b"t"},
                                        ["quota-data/history.json"])])
        one.sync()
        self.assertEqual(len(store.saves), 1)

    def test_standby_never_writes_state(self):
        store = FakeStore()
        one = self.elector("pod-a", store)
        one.restored = True
        (self.state / "quota-data").mkdir(parents=True)
        (self.state / "quota-data" / "state.json").write_bytes(b"x")
        one.sync()
        self.assertEqual(store.saves, [])

    def test_shutdown_saves_state_and_releases_the_lease(self):
        store = FakeStore()
        one, two = self.elector("pod-a", store), self.elector("pod-b")
        one.tick()
        one.restore()
        two.tick()
        (self.state / "bridge-data" / "tokens.json").write_bytes(b"final")
        one.shutdown()
        self.assertEqual(store.rows["bridge-data/tokens.json"], b"final")
        self.assertEqual(self.kube.lease["spec"]["holderIdentity"], "")
        self.assertFalse(ha.READY.exists())
        two.tick()
        self.assertTrue(two.leader)

    def test_saved_rows_outside_the_state_folders_are_ignored(self):
        rows = {"../escape": b"x", "other/file": b"x", "quota-data/../x": b"x", "quota-data/ok.json": b"ok"}
        ha.restore_files(self.state, DIRS, rows)
        self.assertEqual(sorted(p.name for p in (self.state / "quota-data").iterdir()), ["ok.json"])
        self.assertFalse((self.state.parent / "escape").exists())


class RunScriptTests(unittest.TestCase):
    def wait_for(self, check, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if check():
                return True
            time.sleep(0.1)
        return False

    def test_proxy_runs_only_while_ready_exists(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "ha").mkdir()
            marker = root / "alive"
            proxy = root / "CLIProxyAPI"
            proxy.write_text(f"#!/bin/sh\ntrap 'rm -f {marker}; exit 0' TERM\ntouch {marker}\n"
                             "while :; do sleep 0.1; done\n")
            proxy.chmod(0o755)
            def deadline(offset):
                uptime = float(Path("/proc/uptime").read_text().split()[0])
                (root / "ha" / "ready").write_text(f"{int(uptime + offset)}\n")

            script = subprocess.Popen(["sh", str(FILES / "cliproxy-run.sh")], cwd=root,
                                      env={**os.environ, "HA_DIR": str(root / "ha")},
                                      stdout=subprocess.DEVNULL)
            try:
                time.sleep(1.5)
                self.assertFalse(marker.exists())
                deadline(30)
                self.assertTrue(self.wait_for(marker.exists, 3))
                self.assertTrue((root / "ha" / "running").exists())
                (root / "ha" / "ready").unlink()
                self.assertTrue(self.wait_for(lambda: not (root / "ha" / "running").exists(), 5))
                self.assertFalse(marker.exists())
                deadline(30)
                self.assertTrue(self.wait_for(marker.exists, 3))
                deadline(-5)
                self.assertTrue(self.wait_for(lambda: not marker.exists(), 5))
                deadline(30)
                self.assertTrue(self.wait_for(marker.exists, 3))
                script.send_signal(signal.SIGTERM)
                self.assertEqual(script.wait(timeout=6), 0)
                self.assertFalse(marker.exists())
            finally:
                script.kill()


if __name__ == "__main__":
    unittest.main()
