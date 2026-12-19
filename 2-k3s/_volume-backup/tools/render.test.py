#!/usr/bin/env python3
import datetime as dt
import subprocess
import sys
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

HERE = Path(__file__).resolve().parents[1]
K3S = HERE.parent
REPO = K3S.parent
sys.path.insert(0, str(HERE))
import render  # noqa: E402

COMPONENT = {"app.kubernetes.io/component": "volume-backup"}
WORK = {"t3code-work", "mcp-hub-work"}
STOP_APPS = {"app-discord.yaml": {("discord-media", "openclaw"), ("discord-windmill", "openclaw")},
             "app-remote-pi.yaml": {("remote-pi", "cpa-manager-plus")},
             "app-homelable.yaml": {("homelable", "homelable")},
             "app-forgejo.yaml": {("forgejo", "forgejo")},
             "app-ai.yaml": {("ai", "open-webui")}}


def table():
    return render.table()


def docs(namespace):
    path = K3S / table()["outputs"][namespace] / "volume-backup.yaml"
    return list(yaml.safe_load_all(path.read_text()))


def minutes(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def expand(field, top):
    out = set()
    for part in field.split(","):
        rng, _, step = part.partition("/")
        lo, hi = (0, top) if rng == "*" else (int(rng.split("-")[0]), int(rng.split("-")[-1]))
        out.update(range(lo, hi + 1, int(step or 1)))
    return out


def caller_minutes_utc(caller, day):
    """UTC minute-of-day of every run of a caller on one day; day-of-week fields are ignored (conservative)."""
    minute, hour = caller["cron"].split()[:2]
    tz = ZoneInfo(caller["timeZone"])
    out = set()
    for h in expand(hour, 23):
        for m in expand(minute, 59):
            local = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=tz)
            utc = local.astimezone(dt.timezone.utc)
            if utc.date() == day:
                out.add(utc.hour * 60 + utc.minute)
    return out


class RenderTest(unittest.TestCase):
    def test_rendered_files_match_table(self):
        subprocess.run([sys.executable, str(HERE / "render.py"), "--check"], check=True)
        for row in table()["volumes"]:
            names = [d["metadata"]["name"] for d in docs(row["namespace"]) if d["kind"] == "CronJob"]
            self.assertEqual(names.count(f"backup-{row['pvc']}"), 1, row["pvc"])

    def test_no_work_namespace(self):
        t = table()
        for item in t["volumes"] + t["exempt"]:
            self.assertNotIn(item["namespace"], WORK)

    def test_jobs_are_confined(self):
        for namespace in table()["outputs"]:
            all_docs = docs(namespace)
            bound = {s["name"] for d in all_docs if d["kind"] == "RoleBinding" for s in d["subjects"]}
            for d in all_docs:
                if d["kind"] != "CronJob":
                    continue
                pod = d["spec"]["jobTemplate"]["spec"]["template"]["spec"]
                name = d["metadata"]["name"]
                with self.subTest(job=f"{namespace}/{name}"):
                    pvcs = [v for v in pod["volumes"] if "persistentVolumeClaim" in v]
                    self.assertFalse(any("hostPath" in v for v in pod["volumes"]))
                    self.assertNotIn("fsGroup", pod["securityContext"])
                    container = pod["containers"][0]
                    sc = container["securityContext"]
                    self.assertTrue(sc["readOnlyRootFilesystem"])
                    self.assertFalse(sc["allowPrivilegeEscalation"])
                    self.assertEqual(sc["capabilities"]["drop"], ["ALL"])
                    if name == "backup-maintenance":
                        self.assertEqual(pvcs, [])
                        self.assertFalse(pod["automountServiceAccountToken"])
                        self.assertNotIn("add", sc["capabilities"])
                        continue
                    self.assertEqual(len(pvcs), 1)
                    self.assertTrue(pvcs[0]["persistentVolumeClaim"]["readOnly"])
                    data = [m for m in container["volumeMounts"] if m["name"] == pvcs[0]["name"]]
                    self.assertTrue(data[0]["readOnly"])
                    self.assertEqual(sc["capabilities"].get("add"), ["DAC_READ_SEARCH"])
                    env = {e["name"]: e.get("value") for e in container["env"]}
                    if env["MODE"] == "stop":
                        self.assertEqual(pod["serviceAccountName"], name)
                    else:
                        self.assertFalse(pod["automountServiceAccountToken"])
                        self.assertNotIn(name, bound)
                    if env["MODE"] == "idle":
                        self.assertNotIn("affinity", pod)
                    else:
                        term = pod["affinity"]["podAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"][0]
                        row = next(r for r in table()["volumes"]
                                   if r["namespace"] == namespace and f"backup-{r['pvc']}" == name)
                        self.assertEqual(term["labelSelector"]["matchLabels"], row["selector"])

    def test_stop_role_scope(self):
        for namespace in table()["outputs"]:
            for d in docs(namespace):
                if d["kind"] != "Role":
                    continue
                dep = d["rules"][0]["resourceNames"]
                self.assertEqual(d["rules"], [
                    {"apiGroups": ["apps"], "resources": ["deployments/scale"], "resourceNames": dep, "verbs": ["get", "update"]},
                    {"apiGroups": ["apps"], "resources": ["deployments"], "resourceNames": dep, "verbs": ["get"]},
                    {"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]}])
                self.assertEqual(len(dep), 1)

    def test_startup_covers_probes(self):
        for row in table()["volumes"]:
            if row.get("startupSeconds"):
                self.assertGreaterEqual(row["startupSeconds"], render.facts(row)["startup"], row["pvc"])

    def test_schedule_window(self):
        rows = table()["volumes"]
        starts = sorted(minutes(r["start"]) for r in rows)
        for s in starts:
            self.assertTrue(minutes("02:00") <= s <= minutes("03:55"))
            self.assertLessEqual(sum(1 for x in starts if s <= x < s + 10), 3, s)
        days = [dt.date(2027, 1, 1) + dt.timedelta(days=i) for i in range(365)]
        for row in rows:
            self.assertLessEqual(len(f"backup-{row['pvc']}"), 52)
            f = render.facts(row)
            if row["mode"] != "stop":
                continue
            start = minutes(row["start"])
            before = [minutes(r["start"]) for r in rows
                      if r["namespace"] == row["namespace"] and r is not row and minutes(r["start"]) <= start]
            if before:
                self.assertGreaterEqual(start - max(before), 10, row["pvc"])
            startup = row.get("startupSeconds", f["startup"])
            end = start + (120 + row.get("downtimeBudgetSeconds", 600) + 90 + startup) / 60
            for caller in row.get("callers", []):
                for day in days:
                    hits = [m for m in caller_minutes_utc(caller, day) if start <= m <= end]
                    self.assertEqual(hits, [], f"{row['pvc']} vs {caller['name']} on {day}")

    def test_tolerations_follow_the_app(self):
        rows = table()["volumes"]
        for row in rows:
            cronjob = next(d for d in docs(row["namespace"])
                           if d["kind"] == "CronJob" and d["metadata"]["name"] == f"backup-{row['pvc']}")
            pod = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]
            self.assertEqual(pod.get("tolerations", []), render.facts(row)["tolerations"], row["pvc"])
        self.assertIn("jellyfin-config", {r["pvc"] for r in rows if render.facts(r)["tolerations"]})

    def test_excludes(self):
        for row in table()["volumes"]:
            env = {e["name"]: e.get("value") for e in render.cronjob(row, render.facts(row))["spec"]["jobTemplate"]["spec"]
                   ["template"]["spec"]["containers"][0]["env"]}
            self.assertEqual(env.get("EXCLUDES", ""), " ".join(row.get("excludes", [])), row["pvc"])
        row = {"pvc": "p", "excludes": ["node_modules", "*.tmp", "/var/cache"]}
        self.assertEqual(render.excludes(row), row["excludes"])
        for bad in ["a/b", "/a/*", "/", "lost+found", "a b", "/a/../b", "", "/foo/", "//foo", "/./foo", "/a//b",
                    "[!a]*", "!cache", "a?b", ".", "..", "/.", "a\\b"]:
            with self.assertRaises(SystemExit, msg=bad):
                render.excludes({"pvc": "p", "excludes": [bad]})

    def test_memory_follows_the_row(self):
        for namespace in table()["outputs"]:
            rows = [r for r in table()["volumes"] if r["namespace"] == namespace]
            for d in docs(namespace):
                if d["kind"] != "CronJob":
                    continue
                pod = d["spec"]["jobTemplate"]["spec"]["template"]["spec"]
                pvc = d["metadata"]["name"].removeprefix("backup-")
                own = rows if pvc == "maintenance" else [r for r in rows if r["pvc"] == pvc]
                gi = max([1] + [r.get("memoryGi", 1) for r in own])
                self.assertEqual(pod["containers"][0]["resources"]["limits"]["memory"], f"{gi}Gi", d["metadata"]["name"])
                work = next(v for v in pod["volumes"] if v["name"] == "work")
                self.assertEqual(work["emptyDir"]["sizeLimit"], f"{2 * gi}Gi", d["metadata"]["name"])
        self.assertTrue(any(r.get("memoryGi", 1) > 1 for r in table()["volumes"]))

    def test_namespace_plumbing(self):
        t = table()
        for namespace, out in t["outputs"].items():
            with self.subTest(namespace=namespace):
                policy = next(d for d in docs(namespace) if d["kind"] == "NetworkPolicy")
                self.assertEqual(policy["spec"]["podSelector"]["matchLabels"], COMPONENT)
                self.assertEqual(policy["spec"]["ingress"], [])
                ports = {(p["protocol"], p["port"]) for e in policy["spec"]["egress"] for p in e["ports"]}
                stops = any(d["kind"] == "Role" for d in docs(namespace))
                expected = {("UDP", 53), ("TCP", 53), ("TCP", 8443)} | ({("TCP", 6443)} if stops else set())
                self.assertEqual(ports, expected)
                for d in docs(namespace):
                    if d["kind"] == "CronJob":
                        labels = d["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
                        self.assertEqual(labels["app.kubernetes.io/component"], "volume-backup")
                secret_dir = K3S / ("08.servarr/_shared/secrets" if namespace == "servarr" else out)
                secret = (secret_dir / "volume-backup.enc.yaml").read_text()
                self.assertIn("sops:", secret)
                self.assertIn("ENC[", secret)

    def test_kustomizations_include_outputs(self):
        owners = {"servarr": "08.servarr", "remote-pi": "17.remote-pi"}
        for namespace, out in table()["outputs"].items():
            kdir = K3S / owners.get(namespace, out)
            k = yaml.safe_load((kdir / "kustomization.yaml").read_text())
            rel = str((K3S / out / "volume-backup.yaml").relative_to(kdir))
            self.assertIn(rel, k["resources"], namespace)
            images = {i["name"]: i for i in k.get("images", [])}
            needed = {"restic/restic"} | ({"alpine/kubectl"} if any(d["kind"] == "Role" for d in docs(namespace)) else set())
            for image in needed:
                self.assertIn("@sha256:", images[image]["newTag"], f"{namespace} {image}")
            generators = "".join((kdir / g).read_text() for g in k.get("generators", []))
            self.assertIn("volume-backup.enc.yaml", generators, namespace)

    def test_argo_replica_ignores(self):
        apps = REPO / "2-k3s/11.argocd/apps"
        for filename in list(STOP_APPS) + ["app-servarr.yaml"]:
            self.assertNotIn("RespectIgnoreDifferences", (apps / filename).read_text(), filename)
        for filename, pairs in STOP_APPS.items():
            app = yaml.safe_load((apps / filename).read_text())
            found = {(i.get("namespace", app["spec"]["destination"]["namespace"]), i["name"])
                     for i in app["spec"].get("ignoreDifferences", [])
                     if i.get("kind") == "Deployment" and "/spec/replicas" in i.get("jsonPointers", [])}
            self.assertEqual(found, pairs, filename)

    def test_every_truenas_iscsi_pvc_in_git_is_covered(self):
        t = table()
        rows = {(r["namespace"], r["pvc"]) for r in t["volumes"] + t["exempt"]}
        for path in sorted(K3S.rglob("*.yaml")):
            if "13.t3code-work" in path.parts or path.name.endswith(".enc.yaml"):
                continue
            try:
                found = [d for d in yaml.safe_load_all(path.read_text()) if isinstance(d, dict)]
            except yaml.YAMLError:
                continue
            for d in found:
                if d.get("kind") != "PersistentVolumeClaim" or (d.get("spec") or {}).get("storageClassName") != "truenas-iscsi":
                    continue
                ns, pvc = d["metadata"].get("namespace"), d["metadata"]["name"]
                # Kustomize sets the namespace of a PVC that has none; any row with that PVC name matches it.
                covered = (ns, pvc) in rows if ns else any(p == pvc for _, p in rows)
                self.assertTrue(covered, f"{path.relative_to(K3S)}: {ns}/{pvc} is neither backed up nor exempt")

    def test_alert_lists_match_table(self):
        import re
        spec = yaml.safe_load((K3S / "10.observability/alertmanager-config/custom-alerts.yaml").read_text())["spec"]
        rules = {r["alert"]: r["expr"] for g in spec["groups"] for r in g["rules"] if "alert" in r}
        exempt = set(re.findall(r'namespace="([^"]+)",persistentvolumeclaim="([^"]+)"', rules["VolumeBackupMissing"]))
        self.assertEqual(exempt, {(e["namespace"], e["pvc"]) for e in table()["exempt"]})
        ns = re.search(r'namespace=~"([^"]+)", owner_kind="CronJob", owner_name=~"backup-\.\+"', rules["KubeJobFailedLastRun"])
        self.assertEqual(set(ns.group(1).split("|")), set(table()["outputs"]))


if __name__ == "__main__":
    unittest.main()
