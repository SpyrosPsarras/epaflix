#!/usr/bin/env python3
"""Keep exactly one CLIProxyAPI active across the cliproxy pods.

CLIProxyAPI reads its Postgres store only at startup, and two running copies
spend the same OAuth refresh tokens (upstream #2054, #7803). So both pods run,
but only the holder of the Kubernetes Lease starts the proxy. The standby has its
image and plugins in place and takes over when the holder stops renewing.

Timing follows client-go leader election. The holder renews every RETRY seconds.
If it cannot renew for RENEW_DEADLINE seconds it removes READY, and
cliproxy-run.sh stops the proxy within 4 seconds. READY holds the renew deadline
on the node's boot clock (/proc/uptime), and cliproxy-run.sh stops the proxy on
its own once that passes, so a dead or stuck sidecar cannot keep it running. A holder
whose proxy has not answered on port 8317 for UNHEALTHY_SECONDS stops renewing
for two lease periods so the standby can take over. A standby takes the lease only
after it has seen the same lease record unchanged for LEASE_SECONDS on its own
clock, so clock skew between nodes does not matter and the old proxy is down
before a new one starts.

Plugin state folders (quota-router, pi-bridge token counters) live in an
emptyDir. The holder copies them into the cliproxy database every SYNC seconds
and once more on shutdown. A new holder restores them before the proxy starts.
Each holder writes a fresh token to STATE_OWNER when it restores, and a
checkpoint commits only while that token is still its own, so a late write from
an old holder cannot overwrite the new holder's state.

The Service selects ROLE_LABEL=active, which this process sets only while it
holds the lease and port 8317 answers. A pod that takes the lease over removes
the label from the previous holder, which may be on a dead node.
"""
import hashlib
import json
import os
import signal
import socket
import ssl
import sys
import threading
import time
import uuid
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

LEASE_SECONDS = 20
RENEW_DEADLINE = 10
RETRY = 2
SYNC = 5
UNHEALTHY_SECONDS = 60
HA_DIR = Path("/ha")
READY = HA_DIR / "ready"
RUNNING = HA_DIR / "running"
STATE_ROOT = Path("/plugins")
STATE_DIRS = tuple(d for d in os.environ.get("STATE_DIRS", "").split(",") if d)
STATE_TABLE = "cliproxy_plugin_state"
STATE_OWNER = "cliproxy_plugin_state_owner"
HA_LIB = "/ha-lib"
SKIP_SUFFIXES = (".tmp", ".lock")
ROLE_LABEL = "cliproxy-role"
PROXY_PORT = 8317
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
API = "https://kubernetes.default.svc"


def now():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def publish_ready(deadline):
    """READY holds the boot-clock second after which the proxy must stop."""
    tmp = READY.with_name(READY.name + ".tmp")
    tmp.write_text(f"{int(deadline)}\n")
    tmp.replace(READY)


def log(message):
    print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} ha: {message}", flush=True)


def now_rfc3339():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Conflict(Exception):
    pass


class Fenced(Exception):
    pass


class Kube:
    def __init__(self, namespace, lease, pod):
        self.namespace, self.lease, self.pod = namespace, lease, pod
        self.context = ssl.create_default_context(cafile=str(SA / "ca.crt"))

    def call(self, method, path, body=None, content_type="application/json"):
        request = urllib.request.Request(
            API + path, method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + (SA / "token").read_text().strip(),
                     "Content-Type": content_type, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, context=self.context, timeout=RETRY + 1) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            if error.code == 409:
                raise Conflict(path) from None
            raise

    def lease_path(self, name=""):
        return f"/apis/coordination.k8s.io/v1/namespaces/{self.namespace}/leases{name}"

    def get_lease(self):
        return self.call("GET", self.lease_path("/" + self.lease))

    def create_lease(self, spec):
        return self.call("POST", self.lease_path(), {
            "apiVersion": "coordination.k8s.io/v1", "kind": "Lease",
            "metadata": {"name": self.lease, "namespace": self.namespace}, "spec": spec})

    def replace_lease(self, lease, spec):
        return self.call("PUT", self.lease_path("/" + self.lease), {**lease, "spec": spec})

    def set_role(self, active, pod=None):
        self.call("PATCH", f"/api/v1/namespaces/{self.namespace}/pods/{pod or self.pod}",
                  {"metadata": {"labels": {ROLE_LABEL: "active" if active else None}}},
                  "application/merge-patch+json")


def lease_free(spec, observed_for):
    """A lease is free when nobody holds it or its record has not changed for a
    full lease duration on our clock."""
    if not spec.get("holderIdentity"):
        return True
    return observed_for >= spec.get("leaseDurationSeconds", LEASE_SECONDS)


def acquired_spec(spec, me, stamp):
    taking = spec.get("holderIdentity") != me
    return {
        "holderIdentity": me,
        "leaseDurationSeconds": LEASE_SECONDS,
        "acquireTime": stamp if taking else spec.get("acquireTime", stamp),
        "renewTime": stamp,
        "leaseTransitions": spec.get("leaseTransitions", 0) + (1 if taking and spec.get("holderIdentity") else 0),
    }


def state_files(root, dirs):
    """Return {relative path: bytes} for the regular files in each state folder."""
    found = {}
    for name in dirs:
        folder = root / name
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.is_file() and not path.name.endswith(SKIP_SUFFIXES) and ".corrupt-" not in path.name:
                found[f"{name}/{path.name}"] = path.read_bytes()
    return found


def valid_key(key, dirs):
    folder, _, name = key.partition("/")
    return folder in dirs and name and "/" not in name and name not in (".", "..")


def restore_files(root, dirs, rows):
    """Make each state folder hold exactly the saved files."""
    for name in dirs:
        folder = root / name
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        for path in folder.iterdir():
            if path.is_file():
                path.unlink()
    for key, content in rows.items():
        if not valid_key(key, dirs):
            log(f"skipping saved state {key!r}: not in {dirs}")
            continue
        target = root / key
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(content)
        tmp.chmod(0o600)
        tmp.rename(target)


def digest(files):
    return {key: hashlib.sha256(content).hexdigest() for key, content in files.items()}


class Store:
    def __init__(self):
        sys.path.insert(0, HA_LIB)
        import pg8000.native
        self.connect = lambda: pg8000.native.Connection(
            user=os.environ["PG_USER"], password=os.environ["PG_PASSWORD"],
            host=os.environ["PG_HOST"], database=os.environ["PG_DATABASE"],
            ssl_context=self.ssl_context(), timeout=10)

    @staticmethod
    def ssl_context():
        # sslmode=require, as CLIProxyAPI uses: encrypted, server not verified.
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context

    def run(self, work):
        connection = self.connect()
        try:
            connection.run(f"CREATE TABLE IF NOT EXISTS {STATE_TABLE} "
                           "(path text PRIMARY KEY, content bytea NOT NULL, updated_at timestamptz NOT NULL DEFAULT now())")
            connection.run(f"CREATE TABLE IF NOT EXISTS {STATE_OWNER} (id int PRIMARY KEY, token text NOT NULL)")
            return work(connection)
        finally:
            connection.close()

    def load(self, token, still_leader):
        """Claim the state and read it. The claim commits only while our lease
        renewal is within its deadline; a successor needs a full lease period
        after that, so a slow restore cannot take the state from it."""
        def work(c):
            c.run("BEGIN")
            c.run(f"INSERT INTO {STATE_OWNER} (id, token) VALUES (1, :t) "
                  "ON CONFLICT (id) DO UPDATE SET token = EXCLUDED.token", t=token)
            rows = {path: bytes(content) for path, content in c.run(f"SELECT path, content FROM {STATE_TABLE}")}
            if not still_leader():
                c.run("ROLLBACK")
                raise Fenced("lease deadline passed during restore")
            c.run("COMMIT")
            return rows
        return self.run(work)

    def save(self, token, changed, removed):
        def work(c):
            c.run("BEGIN")
            owner = c.run(f"SELECT token FROM {STATE_OWNER} WHERE id = 1 FOR UPDATE")
            if owner != [[token]]:
                c.run("ROLLBACK")
                raise Fenced("another pod restored the plugin state")
            for key, content in changed.items():
                c.run(f"INSERT INTO {STATE_TABLE} (path, content) VALUES (:p, :c) "
                      "ON CONFLICT (path) DO UPDATE SET content = EXCLUDED.content, updated_at = now()",
                      p=key, c=content)
            for key in removed:
                c.run(f"DELETE FROM {STATE_TABLE} WHERE path = :p", p=key)
            c.run("COMMIT")
        self.run(work)


def port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


class Elector:
    """The main thread renews the lease. A worker thread restores and syncs plugin
    state, so a slow database never delays a renewal. A watchdog thread fences
    the proxy on time even when a lease call hangs."""

    def __init__(self, kube, store, me):
        self.kube, self.store, self.me = kube, store, me
        self.lock = threading.Lock()
        self.leader = False
        self.restored = False
        self.last_renew = 0.0
        self.observed = None
        self.observed_at = 0.0
        self.saved = {}
        self.last_sync = 0.0
        self.role = None
        self.previous = None
        self.down_since = None
        self.paused_until = 0.0
        self.token = None
        self.threads = []
        self.stopping = threading.Event()

    def step_down(self, reason):
        with self.lock:
            if self.leader:
                log(f"stepping down: {reason}")
            self.leader = False
            self.restored = False
            self.previous = None
            self.down_since = None
            READY.unlink(missing_ok=True)

    def try_lease(self):
        lease = self.kube.get_lease()
        stamp = now_rfc3339()
        if lease is None:
            self.kube.create_lease(acquired_spec({}, self.me, stamp))
            return True
        spec = lease.get("spec") or {}
        record = (spec.get("holderIdentity"), spec.get("renewTime"), lease["metadata"].get("resourceVersion"))
        if record != self.observed:
            self.observed, self.observed_at = record, now()
        holder = spec.get("holderIdentity")
        if holder != self.me and not lease_free(spec, now() - self.observed_at):
            return False
        self.kube.replace_lease(lease, acquired_spec(spec, self.me, stamp))
        if holder and holder != self.me:
            self.previous = holder
        return True

    def tick(self):
        if now() < self.paused_until:
            self.update_role(False)
            return
        sent = now()
        try:
            held = self.try_lease()
        except Conflict:
            held = False
        except Exception as error:
            log(f"lease call failed: {error}")
            held = None
        if held and now() - sent > RENEW_DEADLINE:
            log("lease reply came after the renew deadline, ignoring it")
            held = None
        if held:
            with self.lock:
                if not self.leader:
                    log("acquired the lease")
                self.leader, self.last_renew = True, sent
                if self.restored:
                    publish_ready(sent + RENEW_DEADLINE)
        elif held is False:
            self.step_down("another pod holds the lease")
        if self.previous:
            self.clear_previous()
        serving = self.leader and self.restored and port_open(PROXY_PORT)
        if self.leader and not serving:
            self.down_since = self.down_since or now()
            if now() - self.down_since > UNHEALTHY_SECONDS:
                self.step_down(f"not serving on port {PROXY_PORT} for {UNHEALTHY_SECONDS}s, leaving the lease to the standby")
                self.paused_until = now() + 2 * LEASE_SECONDS
        else:
            self.down_since = None
        self.update_role(serving)

    def watchdog(self):
        while not self.stopping.wait(0.5):
            if self.leader and now() - self.last_renew > RENEW_DEADLINE:
                self.step_down(f"no renewal for {RENEW_DEADLINE}s")

    def worker(self):
        while not self.stopping.wait(1):
            if self.leader and not self.restored and not RUNNING.exists():
                self.restore()
            elif self.restored and now() - self.last_sync >= SYNC:
                self.sync()

    def restore(self):
        token = uuid.uuid4().hex
        try:
            rows = self.store.load(token, lambda: self.leader and now() - self.last_renew < RENEW_DEADLINE)
        except Exception as error:
            log(f"restore failed, retrying: {error}")
            return
        restore_files(STATE_ROOT, STATE_DIRS, rows)
        with self.lock:
            if not self.leader:
                return
            self.saved, self.token = digest(rows), token
            self.restored, self.last_sync = True, now()
            publish_ready(self.last_renew + RENEW_DEADLINE)
        log(f"restored {len(rows)} state files, starting the proxy")

    def sync(self):
        self.last_sync = now()
        try:
            files = state_files(STATE_ROOT, STATE_DIRS)
            hashes = digest(files)
            changed = {k: v for k, v in files.items() if self.saved.get(k) != hashes[k]}
            removed = [k for k in self.saved if k not in files]
            if (changed or removed) and self.leader:
                self.store.save(self.token, changed, removed)
                self.saved = hashes
        except Fenced as error:
            self.step_down(str(error))
        except Exception as error:
            log(f"state sync failed: {error}")

    def clear_previous(self):
        """A holder that lost the lease without shutting down (dead node, lost
        network) still carries the active label. Take it off so the Service stops
        sending it traffic; a missing pod returns 404, which is fine."""
        try:
            self.kube.set_role(False, self.previous)
            log(f"cleared the active label on {self.previous}")
            self.previous = None
        except Exception as error:
            log(f"could not clear the label on {self.previous}: {error}")

    def update_role(self, active):
        if active == self.role:
            return
        try:
            self.kube.set_role(active)
            self.role = active
            log(f"role {'active' if active else 'standby'}")
        except Exception as error:
            log(f"could not set the role label: {error}")

    def shutdown(self):
        """Runs after the proxy container has stopped (native sidecar order)."""
        self.stopping.set()
        for thread in self.threads:
            thread.join()
        self.update_role(False)
        if self.restored and self.leader:
            self.sync()
        READY.unlink(missing_ok=True)
        if not self.leader:
            return
        try:
            lease = self.kube.get_lease()
            if lease and (lease.get("spec") or {}).get("holderIdentity") == self.me:
                self.kube.replace_lease(lease, {**lease["spec"], "holderIdentity": "", "leaseDurationSeconds": 1})
                log("released the lease")
        except Exception as error:
            log(f"could not release the lease: {error}")


def main():
    for name in ("POD_NAME", "POD_NAMESPACE", "LEASE_NAME", "STATE_DIRS"):
        if not os.environ.get(name):
            sys.exit(f"{name} is required")
    HA_DIR.mkdir(parents=True, exist_ok=True)
    READY.unlink(missing_ok=True)
    elector = Elector(Kube(os.environ["POD_NAMESPACE"], os.environ["LEASE_NAME"], os.environ["POD_NAME"]),
                      Store(), os.environ["POD_NAME"])
    elector.update_role(False)
    signal.signal(signal.SIGTERM, lambda *_: elector.stopping.set())
    signal.signal(signal.SIGINT, lambda *_: elector.stopping.set())
    elector.threads = [threading.Thread(target=target, daemon=True) for target in (elector.watchdog, elector.worker)]
    for thread in elector.threads:
        thread.start()
    while not elector.stopping.is_set():
        elector.tick()
        elector.stopping.wait(RETRY)
    elector.shutdown()


if __name__ == "__main__":
    main()
