"""Guards for the descheduler opt-in label rebalance.epaflix.com/movable.

The label may sit only on the pod templates of the workloads below. None of them may run in an infra, database,
agent or work namespace, carry a host-spread rule, or mount a local-path/gpu-local volume (those pods only run on
one node). The key may appear nowhere else in the repo, in any form: label, selector, or JSON patch path.
Helm workloads are checked on their rendered output, so chart-created claims and extra worker groups count too.
Run: python3 2-k3s/42.descheduler/movable.test.py
"""
import json, pathlib, subprocess, sys, tempfile, yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
KEY = "rebalance.epaflix.com/movable"
SPELLINGS = (KEY, KEY.replace("/", "~1"))  # the second is the JSON Pointer form used in JSON6902 patches
NODE_BOUND = {"local-path", "gpu-local", None}  # no storageClassName means the k3s default, local-path
FORBIDDEN_NS = {
    "kube-system", "postgres-system", "cnpg-system", "argocd", "cert-manager", "arc-systems", "observability",
    "traefik-system", "democratic-csi", "tailscale", "t3code-homelab", "t3code-work", "t3-build-homelab",
    "mcp-hub-homelab", "mcp-hub-work",
}
# Plain manifests: file -> (namespace, Deployment name)
RAW = {
    "2-k3s/35.discord/windmill/deployment.yaml": ("discord-windmill", "openclaw"),
    "2-k3s/35.discord/media/deployment.yaml": ("discord-media", "openclaw"),
    "2-k3s/33.paperless/paperless.yaml": ("paperless", "paperless"),
    "2-k3s/33.paperless/embed.yaml": ("paperless", "paperless-embed"),
    "2-k3s/33.paperless/converters.yaml": ("paperless", "paperless-converters"),
    "2-k3s/08.servarr/slskd/slskd.yaml": ("servarr", "slskd"),
    "2-k3s/08.servarr/qbittorrent/qbittorrent.yaml": ("servarr", "qbittorrent"),
    "2-k3s/08.servarr/tdarr/tdarr.yaml": ("servarr", "tdarr"),
    "2-k3s/08.servarr/holyarrs/holyarrs.yaml": ("servarr", "holyarrs"),
    "2-k3s/14.searxng/deployment.yaml": ("searxng", "searxng"),
    "2-k3s/36.home-assistant/esphome.yaml": ("home-assistant", "esphome"),
    "2-k3s/32.ai/open-webui.yaml": ("ai", "open-webui"),
}
# Helm values: file -> (namespace, labeled Deployment, path of the pod labels in the values)
HELM = {
    "2-k3s/07.authentik-deployment/helm-values.yaml": ("app-authentik", "authentik-worker", ["worker", "podLabels"]),
    "2-k3s/12.renovate/values.yaml": ("renovate", "renovate", ["labels", "pods"]),
    "2-k3s/34.windmill/values.yaml": ("windmill", "windmill-workers-default", ["windmill", "workerGroups", "default", "labels"]),
    "2-k3s/39.immich/values.yaml": ("immich", "immich-server", ["server", "controllers", "main", "pod", "labels"]),
}
DESCHEDULER_VALUES = "2-k3s/42.descheduler/values.yaml"
fail = []


def load(path):
    return [d for d in yaml.safe_load_all(path.read_text()) if d is not None]


def occurrences(node, path=()):
    """Yield the path of every place a spelling of KEY appears as a mapping key or inside a string."""
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(k, str) and any(s in k for s in SPELLINGS):
                yield path + (k,)
            yield from occurrences(v, path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from occurrences(v, path + (i,))
    elif isinstance(node, str) and any(s in node for s in SPELLINGS):
        yield path


def selector_has_key(spec):
    sel = (spec or {}).get("selector") or {}
    return KEY in (sel.get("matchLabels") or {}) or any(e.get("key") == KEY for e in sel.get("matchExpressions") or [])


def has_spread(pod):
    return bool(pod.get("topologySpreadConstraints") or (pod.get("affinity") or {}).get("podAntiAffinity", {}).get(
        "requiredDuringSchedulingIgnoredDuringExecution"))


def effective_namespace(rel, doc):
    """The nearest kustomization with a namespace overrides the manifest's own, as kustomize does."""
    d = (ROOT / rel).parent
    while d != ROOT / "2-k3s":
        k = d / "kustomization.yaml"
        if k.exists():
            ns = (yaml.safe_load(k.read_text()) or {}).get("namespace")
            if ns:
                return ns
        d = d.parent
    return doc["metadata"].get("namespace")


def claim_storage(app_dir, extra_docs=()):
    """claim name -> storage class; a claim with storageClassName "" follows its PV (pinned means local-path)."""
    pvcs, pvs = {}, {}
    docs = [d for f in app_dir.rglob("*.y*ml") if not f.name.endswith(".enc.yaml") for d in load(f)] + list(extra_docs)
    for d in docs:
        if isinstance(d, dict) and d.get("kind") == "PersistentVolumeClaim":
            pvcs.setdefault(d["metadata"]["name"], d["spec"])
        elif isinstance(d, dict) and d.get("kind") == "PersistentVolume":
            pvs[d["metadata"]["name"]] = d["spec"]
    out = {}
    for name, spec in pvcs.items():
        cls = spec.get("storageClassName")
        if cls == "":
            pv = pvs.get(spec.get("volumeName"), {})
            cls = "local-path" if (not pv or pv.get("local") or pv.get("hostPath") or pv.get("nodeAffinity")) else "static"
        out[name] = cls
    return out


def check_workload(where, dep, namespace, expected_ns, classes):
    if namespace != expected_ns or namespace in FORBIDDEN_NS:
        fail.append(f"{where}: {dep['metadata']['name']} runs in {namespace!r}, expected {expected_ns!r} (never infra, database, agent or work)")
    if (dep["spec"]["template"]["metadata"].get("labels") or {}).get(KEY) != "true":
        fail.append(f"{where}: {dep['metadata']['name']} must carry {KEY}: \"true\" on its pod template")
    if selector_has_key(dep["spec"]):
        fail.append(f"{where}: {KEY} must not be in the selector (selectors are immutable)")
    pod = dep["spec"]["template"]["spec"]
    if has_spread(pod):
        fail.append(f"{where}: {dep['metadata']['name']} has a host-spread rule, so an eviction would put it back on the same node")
    for v in pod.get("volumes", []):
        claim = (v.get("persistentVolumeClaim") or {}).get("claimName")
        if claim and claim not in classes:
            fail.append(f"{where}: {dep['metadata']['name']} mounts {claim}, but no manifest defines that claim, so its node binding is unknown")
        elif claim and classes[claim] in NODE_BOUND:
            fail.append(f"{where}: {dep['metadata']['name']} mounts {claim} ({classes[claim]!r}), which pins it to one node")


def render_chart(rel):
    """Render the app's Helm chart with its values only (no secrets needed), as descheduler.test.sh does."""
    app = (ROOT / rel).parent
    kust = yaml.safe_load((app / "kustomization.yaml").read_text())
    [chart] = [c for c in kust["helmCharts"] if c.get("valuesFile") == pathlib.Path(rel).name]
    with tempfile.TemporaryDirectory() as tmp:
        (pathlib.Path(tmp) / "values.yaml").write_text((ROOT / rel).read_text())
        (pathlib.Path(tmp) / "kustomization.yaml").write_text(yaml.safe_dump({
            "apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization",
            "helmCharts": [{**{k: chart[k] for k in ("name", "repo", "version", "releaseName")},
                            "namespace": kust.get("namespace") or chart.get("namespace"), "valuesFile": "values.yaml"}]}))
        for attempt in range(3):
            r = subprocess.run(["kustomize", "build", "--enable-helm", tmp], capture_output=True, text=True)
            if r.returncode == 0:
                return kust.get("namespace") or chart.get("namespace"), [d for d in yaml.safe_load_all(r.stdout) if d]
        sys.exit(f"FAIL: could not render the chart for {rel}: {r.stderr[-500:]}")


# 1. Every occurrence of the key, in any spelling, must be at an allowed place.
allowed = {}
for rel, (_, name) in RAW.items():
    for i, d in enumerate(load(ROOT / rel)):
        if d.get("kind") == "Deployment" and d["metadata"]["name"] == name:
            allowed.setdefault(rel, set()).add((i, "spec", "template", "metadata", "labels", KEY))
for rel, (_, _, path) in HELM.items():
    allowed[rel] = {(0, *path, KEY)}
for f in sorted(p for ext in ("*.yaml", "*.yml") for p in (ROOT / "2-k3s").rglob(ext)):
    rel = str(f.relative_to(ROOT))
    if f.name.endswith(".enc.yaml") or rel.startswith("2-k3s/42.descheduler/charts/"):
        continue
    if not any(s in f.read_text() for s in SPELLINGS):
        continue
    if rel == DESCHEDULER_VALUES:
        continue  # the policy that selects on the key
    found = {(i, *p) for i, d in enumerate(load(f)) for p in occurrences(d)}
    if not found:
        fail.append(f"{rel}: mentions {KEY} outside YAML structure (a comment or a block string)")
    for p in sorted(found - allowed.get(rel, set()), key=str):
        fail.append(f"{rel}: {KEY} at {'.'.join(map(str, p[1:]))} is not an allowed place (see movable.test.py)")
    for p in sorted(allowed.get(rel, set()) - found, key=str):
        fail.append(f"{rel}: expected {KEY} at {'.'.join(map(str, p[1:]))}")
for rel in sorted(set(allowed) - {str(f.relative_to(ROOT)) for f in (ROOT / "2-k3s").rglob("*.y*ml")}):
    fail.append(f"{rel}: allowlisted file is missing")

# 2. Plain manifests: namespace, selector, spread rules and storage of the labeled Deployment.
for rel, (ns, name) in RAW.items():
    deps = [d for d in load(ROOT / rel) if d.get("kind") == "Deployment" and d["metadata"]["name"] == name]
    if len(deps) != 1:
        fail.append(f"{rel}: expected one Deployment {name}")
        continue
    check_workload(rel, deps[0], effective_namespace(rel, deps[0]), ns, claim_storage(ROOT / "/".join(rel.split("/")[:2])))

# 3. Helm apps: check what the chart renders, so chart-created claims and extra workloads count.
for rel, (ns, name, _) in HELM.items():
    namespace, docs = render_chart(rel)
    workloads = [d for d in docs if d.get("kind") in ("Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob")]
    labeled = [d["metadata"]["name"] for d in workloads
               if KEY in (d["spec"].get("template", d["spec"].get("jobTemplate", {}).get("spec", {}).get("template", {}))
                          .get("metadata", {}).get("labels") or {}) or selector_has_key(d["spec"])]
    if labeled != [name]:
        fail.append(f"{rel}: the chart labels {labeled}, expected only {name}")
    dep = next((d for d in workloads if d.get("kind") == "Deployment" and d["metadata"]["name"] == name), None)
    if dep is None:
        fail.append(f"{rel}: the chart renders no Deployment {name}")
        continue
    check_workload(rel, dep, namespace, ns, claim_storage(ROOT / "/".join(rel.split("/")[:2]), docs))

if fail:
    print("\n".join("FAIL: " + f for f in fail), file=sys.stderr)
    sys.exit(1)
print(f"movable tests OK: {len(RAW) + len(HELM)} opt-in workloads")
