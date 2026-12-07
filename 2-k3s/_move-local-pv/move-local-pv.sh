#!/usr/bin/env bash
# move-local-pv.sh - move every local-path claim of one workload to another node.
#
# Runs steps 2-5 of "Method: move a local-path volume" in
# docs/superpowers/specs/2026-12-07-one-worker-per-host-design.md. Steps 1 (pause Argo
# and rollouts), 6 (pin, restart, restore) and 7 (delete the old PV) stay with the
# operator. Owner-run: it reads and copies the volume directories on the nodes.
#
#   move-local-pv.sh --ns <ns> --kind <deployment|statefulset> --name <workload> \
#       --target-node <node> --claims <c1,c2,...> --manifest <file>
#
# For each claim: source PV to Retain (read back) before anything stops; the writer is
# scaled to 0 once; the directory is copied host to host into the empty
# /var/lib/rancher/k3s/moved/<ns>_<claim>; type/mode/owner/link and content manifests
# must match; a static PV moved-<ns>-<claim> with claimRef is created; the old claim is
# deleted and recreated from the manifest with spec.volumeName (kubectl create, not
# apply); it must be Bound to the new PV. Any failure stops with the writer at 0, the
# source PV on Retain and its data untouched. On success it prints replicas=<n>, the
# count to restore in step 6.
set -euo pipefail

die() { echo "move-local-pv: $*" >&2; exit 1; }
ns="" kind="" name="" target="" claims_csv="" manifest=""
while [ $# -gt 0 ]; do
    case "$1" in
    --ns) ns=$2 ;; --kind) kind=$2 ;; --name) name=$2 ;; --target-node) target=$2 ;;
    --claims) claims_csv=$2 ;; --manifest) manifest=$2 ;;
    *) echo "unknown argument $1" >&2; exit 2 ;;
    esac
    shift 2
done
case "$ns" in
t3code-work | mcp-hub-work) echo "move-local-pv: refusing namespace $ns" >&2; exit 2 ;;
"") echo "move-local-pv: --ns is required" >&2; exit 2 ;;
esac
case "$kind" in deployment | statefulset) ;; *) echo "move-local-pv: --kind must be deployment or statefulset" >&2; exit 2 ;; esac
[ -n "$name" ] && [ -n "$target" ] && [ -n "$claims_csv" ] && [ -f "$manifest" ] || { echo "move-local-pv: missing argument" >&2; exit 2; }
IFS=, read -ra claims <<<"$claims_csv"

declare -A pv src path size mode dst
for c in "${claims[@]}"; do
    read -r pv[$c] size[$c] mode[$c] < <(kubectl -n "$ns" get pvc "$c" -o jsonpath='{.spec.volumeName} {.spec.resources.requests.storage} {.spec.accessModes[0]}')
    [ -n "${pv[$c]}" ] || die "claim $c has no volume"
    read -r src[$c] path[$c] < <(kubectl get pv "${pv[$c]}" -o jsonpath='{.spec.nodeAffinity.required.nodeSelectorTerms[0].matchExpressions[0].values[0]} {.spec.local.path}{.spec.hostPath.path}')
    [ -n "${src[$c]}" ] && [ -n "${path[$c]}" ] || die "cannot read node and path of ${pv[$c]}"
    [ "${src[$c]}" != "$target" ] || die "$c is already on $target"
    dst[$c]=/var/lib/rancher/k3s/moved/${ns}_$c
done

# Step 2: Retain before any scale-down.
for c in "${claims[@]}"; do
    kubectl patch pv "${pv[$c]}" -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}' >/dev/null
    [ "$(kubectl get pv "${pv[$c]}" -o jsonpath='{.spec.persistentVolumeReclaimPolicy}')" = Retain ] || die "${pv[$c]} is not Retain"
done

# Step 3: stop the writer once.
replicas=$(kubectl -n "$ns" get "$kind" "$name" -o jsonpath='{.spec.replicas}')
selector=$(kubectl -n "$ns" get "$kind" "$name" -o go-template='{{range $k, $v := .spec.selector.matchLabels}}{{$k}}={{$v}},{{end}}')
selector=${selector%,}
[ -n "$selector" ] || die "$kind/$name has no selector"
kubectl -n "$ns" scale "$kind" "$name" --replicas=0 >/dev/null
for _ in $(seq 120); do
    [ -z "$(kubectl -n "$ns" get pods -l "$selector" -o name)" ] && break
    sleep 5
done
[ -z "$(kubectl -n "$ns" get pods -l "$selector" -o name)" ] || die "pods of $kind/$name still exist after 10 minutes"

# Step 4: copy and compare.
manifest_cmd='set -euo pipefail; cd "$1"; find . ! -type s -printf "%y %m %U:%G %l %p\n" | LC_ALL=C sort | sha256sum; find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum | sha256sum'
manifests() { ssh "$1" "sudo bash -c $(printf %q "$manifest_cmd") _ $(printf %q "$2")"; }
for c in "${claims[@]}"; do
    ssh "$target" "sudo bash -c 'set -e; d=$(printf %q "${dst[$c]}"); [ ! -e \"\$d\" ] || [ -z \"\$(ls -A \"\$d\")\" ]; mkdir -p \"\$d\"'" ||
        die "${dst[$c]} on $target is not empty"
    ssh "${src[$c]}" "sudo tar -C $(printf %q "${path[$c]}") --sparse --numeric-owner --xattrs --xattrs-include='*' --acls -cf - ." |
        ssh "$target" "sudo tar -C $(printf %q "${dst[$c]}") --numeric-owner --xattrs --xattrs-include='*' --acls -xpf -" ||
        die "copy of $c failed"
    from=$(manifests "${src[$c]}" "${path[$c]}") || die "manifest of $c on ${src[$c]} failed"
    to=$(manifests "$target" "${dst[$c]}") || die "manifest of $c on $target failed"
    [ "$from" = "$to" ] || die "copy of $c does not match its source"
    echo "copied $c: ${src[$c]}:${path[$c]} -> $target:${dst[$c]}" >&2
done

# Step 5: bind each claim to a static PV on the target.
for c in "${claims[@]}"; do
    new=moved-$ns-$c
    kubectl create -f - >/dev/null <<EOF
{"apiVersion": "v1", "kind": "PersistentVolume",
 "metadata": {"name": "$new"},
 "spec": {"capacity": {"storage": "${size[$c]}"}, "accessModes": ["${mode[$c]}"],
  "persistentVolumeReclaimPolicy": "Retain", "storageClassName": "local-path",
  "local": {"path": "${dst[$c]}"},
  "claimRef": {"namespace": "$ns", "name": "$c"},
  "nodeAffinity": {"required": {"nodeSelectorTerms": [{"matchExpressions": [
   {"key": "kubernetes.io/hostname", "operator": "In", "values": ["$target"]}]}]}}}}
EOF
    kubectl -n "$ns" delete pvc "$c" --ignore-not-found --timeout=120s >/dev/null
    kubectl create --dry-run=client -o json -f "$manifest" |
        python3 -c '
import json, sys
doc, ns, claim, vol = json.load(sys.stdin), sys.argv[1], sys.argv[2], sys.argv[3]
items = doc["items"] if doc.get("kind") == "List" else [doc]
pvc = [i for i in items if i["kind"] == "PersistentVolumeClaim" and i["metadata"]["name"] == claim]
if len(pvc) != 1:
    sys.exit(f"{claim}: expected one claim in the manifest, found {len(pvc)}")
pvc = pvc[0]
pvc["metadata"]["namespace"] = ns
pvc["spec"]["volumeName"] = vol
json.dump(pvc, sys.stdout)
' "$ns" "$c" "$new" | kubectl create -f - >/dev/null
    kubectl -n "$ns" wait --for=jsonpath='{.status.phase}'=Bound "pvc/$c" --timeout=120s >/dev/null
    [ "$(kubectl -n "$ns" get pvc "$c" -o jsonpath='{.spec.volumeName}')" = "$new" ] || die "$c is not bound to $new"
    echo "bound $c -> $new" >&2
done

echo "replicas=$replicas"
