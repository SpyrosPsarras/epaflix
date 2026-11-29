import hashlib
import os
import tempfile

X_SHA = hashlib.sha256(b"x").hexdigest()

TODAY = "2026-11-24"


def meta(name, ns=None, **extra):
    m = {"name": name}
    if ns:
        m["namespace"] = ns
    m.update(extra)
    return m


def pod_spec(image, cm=None, secret=None, env=None, pvc=None):
    c = {"name": "main", "image": image, "env": env or []}
    if secret:
        c["envFrom"] = [{"secretRef": {"name": secret}}]
    vols = []
    if cm:
        vols.append({"name": "cfg", "configMap": {"name": cm}})
    if pvc:
        vols.append({"name": "data", "persistentVolumeClaim": {"claimName": pvc}})
    return {"metadata": {"labels": {"app": "x"}}, "spec": {"containers": [c], "volumes": vols}}


def k8s():
    forgejo_tpl = pod_spec("codeberg.org/forgejo/forgejo:17.0.2-rootless@sha256:abc", cm="forgejo-cfg",
                           secret="forgejo-secrets", pvc="forgejo-data",
                           env=[{"name": "DB", "value": "postgres-cluster-rw.postgres-system.svc:5432"}])
    forgejo_tpl["metadata"]["labels"] = {"app": "forgejo"}
    hidden_tpl = pod_spec("evil:1")
    return {
        "namespaces": [{"metadata": meta(n)} for n in ("forgejo", "rackpeek", "t3code-work", "mcp-hub-work", "loose")],
        "nodes": [{"metadata": meta("k3s-worker-61")}, {"metadata": meta("k3s-master-51")}],
        "applications": [
            {"metadata": meta("forgejo", "argocd"),
             "spec": {"source": {"path": "2-k3s/38.forgejo"}, "destination": {"namespace": "forgejo"}},
             "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"},
                        "resources": [{"kind": "Deployment", "namespace": "forgejo", "name": "forgejo"},
                                      {"kind": "ConfigMap", "namespace": "forgejo", "name": "forgejo-cfg"}]}},
            {"metadata": meta("t3code-work", "argocd"),
             "spec": {"source": {"path": "2-k3s/13.t3code-work"}, "destination": {"namespace": "t3code-work"}},
             "status": {"resources": [{"kind": "StatefulSet", "namespace": "t3code-work", "name": "t3code-0"}]}},
        ],
        "deployments": [
            {"metadata": meta("forgejo", "forgejo"), "spec": {"template": forgejo_tpl}},
            {"metadata": meta("Forgejo", "forgejo"), "spec": {"template": forgejo_tpl}},
            {"metadata": meta("stray", "loose"), "spec": {"template": pod_spec("nginx:1", pvc="stray-data")}},
            {"metadata": meta("rackpeek", "rackpeek"), "spec": {"template": pod_spec("aptacode/rackpeek:v2")}},
        ],
        "statefulsets": [{"metadata": meta("secret-pod", "t3code-work"), "spec": {"template": hidden_tpl}}],
        "daemonsets": [],
        "cronjobs": [],
        "replicasets": [{"metadata": meta("rackpeek-77", "rackpeek", ownerReferences=[{"kind": "Deployment", "name": "rackpeek"}])},
                        {"metadata": meta("forgejo-6dfb", "forgejo", ownerReferences=[{"kind": "Deployment", "name": "forgejo"}])}],
        "jobs": [{"metadata": meta("rackpeek-sync-123", "rackpeek", ownerReferences=[{"kind": "CronJob", "name": "rackpeek-sync"}])}],
        "pods": [{"metadata": meta("forgejo-6dfb-abcde", "forgejo", ownerReferences=[{"kind": "ReplicaSet", "name": "forgejo-6dfb"}]),
                  "spec": {"nodeName": "k3s-worker-61"}},
                 {"metadata": meta("rackpeek-sync-123-zz", "rackpeek", ownerReferences=[{"kind": "Job", "name": "rackpeek-sync-123"}]),
                  "spec": {"nodeName": "k3s-worker-62"}},
                 {"metadata": meta("rackpeek-77-aa", "rackpeek", ownerReferences=[{"kind": "ReplicaSet", "name": "rackpeek-77"}]),
                  "spec": {"nodeName": "k3s-worker-63"}},
                 {"metadata": meta("secret-pod-0", "t3code-work"), "spec": {"nodeName": "k3s-worker-65"}}],
        "configmaps": [{"metadata": meta("forgejo-cfg", "forgejo"), "data": {"a": "url=http://rackpeek.rackpeek.svc:8080", "b": "http://hub.mcp-hub-work.svc:80", "DB_PASSWORD": "secret-db.postgres-system.svc"}}],
        "services": [{"metadata": meta("forgejo", "forgejo"), "spec": {"selector": {"app": "forgejo"}}}],
        "ingressroutes": [{"metadata": meta("forgejo-https", "forgejo"),
                           "spec": {"entryPoints": ["internal"],
                                    "routes": [{"match": "Host(`git.epaflix.com`)",
                                                "middlewares": [{"name": "authentik-forwardauth"}],
                                                "services": [{"name": "forgejo"}]}]}}],
        "networkpolicies": [{"metadata": meta("forgejo-egress", "forgejo"),
                             "spec": {"podSelector": {"matchLabels": {"app": "forgejo"}},
                                      "egress": [{"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "postgres-system"}}}]},
                                                 {"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}}}]}]}}],
        "persistentvolumeclaims": [{"metadata": meta("forgejo-data", "forgejo"), "spec": {"volumeName": "pvc-111"}},
                                   {"metadata": meta("stray-data", "loose"), "spec": {"volumeName": "pvc-222"}}],
        "persistentvolumes": [
            {"metadata": meta("pvc-111"), "spec": {"claimRef": {"namespace": "forgejo", "name": "forgejo-data"},
                                                   "csi": {"driver": "org.democratic-csi.iscsi", "volumeHandle": "pvc-111"}}},
            {"metadata": meta("pvc-222"), "spec": {"claimRef": {"namespace": "loose", "name": "stray-data"},
                                                   "hostPath": {"path": "/var/lib/rancher/k3s/storage/pvc-222"},
                                                   "nodeAffinity": {"required": {"nodeSelectorTerms": [{"matchExpressions": [
                                                       {"key": "kubernetes.io/hostname", "operator": "In", "values": ["k3s-worker-61"]}]}]}}}},
            {"metadata": meta("pvc-999"), "spec": {"claimRef": {"namespace": "mcp-hub-work", "name": "x"},
                                                   "csi": {"volumeHandle": "pvc-999"}}},
        ],
    }


def scans():
    return {
        "takaros": {"schema": 1, "host": "takaros", "os": {"name": "Debian GNU/Linux 13", "kernel": "6.17"},
                    "hardware": {"vendor": "HP", "product": "ProLiant DL380 Gen9", "serial": "S1", "cpu": "Xeon",
                                 "sockets": 2, "dimms": [{"size": "16 GB"}, {"size": "16 GB"}]},
                    "packages": ["pve-manager 9.2"],
                    "files": [{"path": "/etc/hosts", "sha256": X_SHA, "content": "x", "kind": "text", "masked": False, "size": 1, "mtime": 0},
                              {"path": "/root/fan.sh", "sha256": "bb", "content": "pw=***", "kind": "text", "masked": True, "size": 1, "mtime": 0}],
                    "pve": {"cluster_reader": True,
                            "resources": [{"type": "node", "node": "takaros", "status": "online"},
                                          {"type": "qemu", "node": "takaros", "vmid": 1200, "name": "truenas"},
                                          {"type": "lxc", "node": "takaros", "vmid": 1030, "name": "pihole.epaflix.com"},
                                          {"type": "qemu", "node": "takaros", "vmid": 1061, "name": "k3s-worker-61"}],
                            "guests": {"1200": {"cores": 4, "memory": "16384", "scsi0": "local-lvm:vm-1200-disk-0,size=32G"},
                                       "1030": {"cores": 1, "memory": "512"},
                                       "1061": {"cores": 8, "memory": "32768", "scsi0": "ssd-raid5:vm-1061-disk-0,size=200G"}},
                            "storage": []},
                    "truenas": None, "errors": []},
        "pihole": {"schema": 1, "host": "pihole", "os": {"name": "Debian"}, "hardware": {}, "packages": ["a 1"],
                   "files": [], "pve": None, "truenas": None, "errors": []},
        "truenas": {"schema": 1, "host": "truenas", "os": {"name": "TrueNAS"}, "hardware": {}, "packages": [], "files": [],
                    "pve": None,
                    "truenas": {"pools": [], "datasets": [{"name": "apps/k8s/iscsi/vols/pvc-111", "type": "VOLUME"}],
                                "nfs": [], "iscsi_extents": [], "apps": [{"name": "silo", "state": "RUNNING", "version": "1"}]},
                    "errors": []},
    }


def repo():
    root = tempfile.mkdtemp()

    def w(rel, text):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    w(".github/renovate.json", '{"packageRules": []}')
    w("2-k3s/38.forgejo/kustomization.yaml",
      "images:\n  - name: codeberg.org/forgejo/forgejo\n    newTag: 17.0.2-rootless@sha256:abc\n")
    w("2-k3s/38.forgejo/secrets.enc.yaml",
      "apiVersion: v1\nkind: Secret\nmetadata:\n    name: forgejo-secrets\nstringData:\n    DB_PASSWD: ENC[AES256_GCM,data:zz]\n    SECRET_KEY: ENC[AES256_GCM,data:yy]\nsops:\n    version: 3\n")
    w("1-proxmox/takaros/hosts", "x")
    return root


def stored():
    return [
        {"kind": "System", "name": "app/forgejo", "type": "other", "tags": ["sync", "critical"],
         "labels": {"source": "k8s"}, "notes": "why"},
        {"kind": "System", "name": "app/old-thing", "type": "other", "tags": ["sync"], "labels": {"source": "k8s"}},
        {"kind": "System", "name": "app/older", "type": "other", "tags": ["sync"],
         "labels": {"source": "k8s", "gone-since": "2026-11-01"}},
        {"kind": "System", "name": "vm/nick", "type": "vm", "tags": ["sync"], "labels": {"source": "nick"}},
        {"kind": "Server", "name": "my-switch-notes", "tags": ["mine"], "labels": {}},
        {"kind": "System", "name": "VM/Truenas", "type": "vm", "tags": ["mine"], "labels": {}, "notes": "hand made"},
        {"kind": "System", "name": "lxc/pihole", "type": "container", "tags": ["sync"],
         "labels": {"source": "takaros", "os": "OldOS", "files": "9 (1 in Git, 0 masked)", "live-config": "homelab-live/pihole/"}},
    ]


CORE_CHASSIS = "02:00:00:00:00:a0"
CORE_MGMT = "02:00:00:00:00:a1"
TAKAROS_ILO = "02:00:00:00:10:99"
EDGE_CHASSIS = "02:00:00:00:00:b0"
TAKAROS_NIC4 = "02:00:00:00:10:04"
TAKAROS_NIC5 = "02:00:00:00:10:05"
ROUTER_MAC = "02:00:00:00:00:01"


def _hex(text):
    return " ".join(f"{b:02X}" for b in text.encode()) + " "


def _mac_hex(m):
    return " ".join(x.upper() for x in m.split(":")) + " "


def _mac_oid(m):
    return ".".join(str(int(x, 16)) for x in m.split(":"))


def snmp_raw(host):
    own = [CORE_CHASSIS, CORE_MGMT] if host == "192.0.2.6" else [EDGE_CHASSIS]
    if host == "192.0.2.6":
        ports = ["Te1/0/1", "Te1/0/6", "Te1/0/23", "Te1/0/24"]
        fdb = [(TAKAROS_NIC4, 1), (TAKAROS_NIC5, 2), (ROUTER_MAC, 4), ("02:00:00:00:99:99", 3)]
        lldp = [(3, EDGE_CHASSIS, "g5")]
        chassis, descr = CORE_CHASSIS, "Powerconnect 8024F, 4.2.0.4, VxWorks 6.6"
    else:
        ports = ["g1", "g5", "g21"]
        fdb = [(ROUTER_MAC, 2), (TAKAROS_NIC4, 2), ("02:00:00:00:77:77", 1), (TAKAROS_ILO, 1), (CORE_MGMT, 3)]
        lldp = [(2, CORE_CHASSIS, "Te1/0/23")]
        chassis, descr = EDGE_CHASSIS, "GS724Tv3"
    ifname = "\n".join(f".1.3.6.1.2.1.31.1.1.1.1.{i + 1} {p}" for i, p in enumerate(ports))
    return {
        "descr": f".1.3.6.1.2.1.1.1.0 {descr}",
        "chassis": f'.1.0.8802.1.1.2.1.3.2.0 "{_mac_hex(chassis)}"',
        "ifname": ifname,
        "bport": "\n".join(f".1.3.6.1.2.1.17.1.4.1.2.{i + 1} {i + 1}" for i in range(len(ports))),
        "fdb": "\n".join(f".1.3.6.1.2.1.17.7.1.2.2.1.2.1.{_mac_oid(m)} {p}" for m, p in fdb),
        "locport": "\n".join(f'.1.0.8802.1.1.2.1.3.7.1.3.{i + 1} "{_hex(p)}"' for i, p in enumerate(ports)),
        "remchassis": "\n".join(f'.1.0.8802.1.1.2.1.4.1.1.5.519363.{lp}.2 "{_mac_hex(c)}"' for lp, c, _ in lldp),
        "remport": "\n".join(f'.1.0.8802.1.1.2.1.4.1.1.7.519363.{lp}.2 "{_hex(rp)}"' for lp, _, rp in lldp),
        "physaddr": "\n".join(f'.1.3.6.1.2.1.2.2.1.6.{i + 1} "{_mac_hex(m)}"' for i, m in enumerate(own))
                    + '\n.1.3.6.1.2.1.2.2.1.6.99 ""',
    }


TARGETS = {"core-8024f": ("v3", "192.0.2.6"), "edge-gs724t": ("v2c", "192.0.2.5")}


def network_scans():
    s = scans()
    s["takaros"]["hardware"]["nics"] = [
        {"ifname": "lo", "link_type": "loopback", "address": "00:00:00:00:00:00"},
        {"ifname": "nic4", "link_type": "ether", "address": TAKAROS_NIC4, "master": "vmbr0"},
        {"ifname": "vmbr0", "link_type": "ether", "address": TAKAROS_NIC4},
        {"ifname": "nic5", "link_type": "ether", "address": TAKAROS_NIC5, "master": "vmbr1"},
        {"ifname": "tap1061i0", "link_type": "ether", "address": "02:00:00:00:55:55"},
    ]
    s["takaros"]["gateway"] = {"ip": "192.0.2.1", "dev": "vmbr0", "mac": ROUTER_MAC}
    s["takaros"]["bmc"] = {"mac": TAKAROS_ILO, "ip": "192.0.2.2", "channel": "2"}
    return s
