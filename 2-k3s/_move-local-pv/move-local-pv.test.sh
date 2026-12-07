#!/usr/bin/env bash
# Checks move-local-pv.sh. kubectl is stubbed; ssh and sudo are pass-through shims, so the
# real tar, find and manifest commands run on local directories. No cluster or node is touched.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d); trap 'chmod -R u+rwX "$work"; rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

mkdir "$work/bin"
cat >"$work/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
echo "kubectl $*" >>"$WORK/calls"
args="$*"
claim_of() { sed 's/.*get pvc \([^ ]*\).*/\1/' <<<"$args"; }
case "$args" in
*"get pvc "*" -o json")
    c=$(claim_of)
    phase=Bound; [ "${PENDING:-}" = "$c" ] && phase=Pending
    printf '{"metadata":{"name":"%s","namespace":"apps","uid":"uid-%s","labels":{"app":"web"},"annotations":{"argocd.argoproj.io/sync-options":"Prune=false","pv.kubernetes.io/bind-completed":"yes"},"managedFields":[{"manager":"x"}]},"spec":{"accessModes":["ReadWriteOnce"],"resources":{"requests":{"storage":"1Gi"}},"storageClassName":"local-path","volumeMode":"Filesystem","volumeName":"pv-%s"},"status":{"phase":"%s"}}' "$c" "$c" "$c" "$phase" ;;
*"get pvc "*"{.spec.volumeName}")
    c=$(claim_of); if [ -e "$WORK/bound-$c" ]; then printf 'moved-apps-%s' "$c"; else printf 'pv-%s' "$c"; fi ;;
"get pv "*" -o json")
    pv=$(awk '{print $3}' <<<"$args"); c=${pv#pv-}; uid=uid-$c; [ "${WRONG_UID:-}" = "$c" ] && uid=other
    printf '{"metadata":{"name":"%s"},"spec":{"capacity":{"storage":"2Gi"},"local":{"path":"%s/src/%s"},"claimRef":{"namespace":"apps","name":"%s","uid":"%s"},"nodeAffinity":{"required":{"nodeSelectorTerms":[{"matchExpressions":[{"key":"kubernetes.io/hostname","operator":"In","values":["k3s-worker-65"]}]}]}}}}' "$pv" "$WORK" "$pv" "$c" "$uid" ;;
"delete --raw /api/v1/namespaces/apps/persistentvolumeclaims/"*)
    c=$(sed 's#.*persistentvolumeclaims/\([^ ]*\) .*#\1#' <<<"$args"); f=${args##* }
    want=uid-$c; [ "${RECREATED:-}" = "$c" ] && want=uid-new
    grep -q "\"uid\":\"$want\"" "$f" || { echo "Conflict: uid precondition" >&2; exit 1; }
    touch "$WORK/deleted-$c" ;;
*"get pvc "*"--ignore-not-found --request-timeout=10s -o name")
    c=$(claim_of); [ -e "$WORK/deleted-$c" ] || printf 'persistentvolumeclaim/%s' "$c" ;;
"patch pv "*) touch "$WORK/retain-$(awk '{print $3}' <<<"$args")" ;;
"get pv "*"persistentVolumeReclaimPolicy"*)
    if [ -e "$WORK/retain-$(awk '{print $3}' <<<"$args")" ]; then printf Retain; else printf Delete; fi ;;
*"-o jsonpath={.spec.replicas}") printf 1 ;;
*"-o go-template="*) printf 'app=web,' ;;
*" scale "*) touch "$WORK/scaled" ;;
*"get pods -l app=web -o name")
    [ -n "${PODS_FAIL:-}" ] && exit 1
    [ -e "$WORK/scaled" ] || printf 'pod/web-0' ;;
"create -f "*)
    f=${args#create -f }; if [ "$f" = - ]; then body=$(cat); else body=$(cat "$f"); fi; n=$(ls "$WORK"/created-* 2>/dev/null | wc -l); echo "$body" >"$WORK/created-$n.json"
    claim=$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["metadata"]["name"] if d["kind"]=="PersistentVolumeClaim" else "")' "$body")
    if [ -n "$claim" ]; then [ -n "${CREATE_FAIL:-}" ] && exit 1; touch "$WORK/bound-$claim"; fi ;;
*) : ;;
esac
STUB
cat >"$work/bin/ssh" <<'STUB'
#!/usr/bin/env bash
host=$1; shift
echo "ssh $host $*" >>"$WORK/calls"
bash -c "$*"; rc=$?
if [ -n "${TAMPER:-}" ] && [[ "$*" == *"-xpf -"* ]]; then echo changed >>"$WORK/moved/apps_home/a/f"; fi
exit $rc
STUB
printf '#!/usr/bin/env bash\nexec "$@"\n' >"$work/bin/sudo"
printf '#!/usr/bin/env bash\n:\n' >"$work/bin/sleep"
cat >"$work/bin/find" <<'STUB'
#!/usr/bin/env bash
/usr/bin/find "$@"; rc=$?
[ -n "${FIND_FAIL:-}" ] && [[ " $* " == *" -type f "* ]] && exit 1
exit $rc
STUB
chmod +x "$work/bin/"*

seed() {
    chmod -R u+rwX "$work" 2>/dev/null || true
    rm -rf "$work/src" "$work/moved"
    for c in home vault; do
        mkdir -p "$work/src/pv-$c/a/empty"
        printf 'data-%s' "$c" >"$work/src/pv-$c/a/f"
        ln -s a/f "$work/src/pv-$c/link"
        chmod 640 "$work/src/pv-$c/a/f"
    done
}
run() {
    seed
    : >"$work/calls"; rm -f "$work"/created-* "$work"/bound-* "$work"/retain-* "$work"/deleted-* "$work/scaled"
    [ -z "${PRE:-}" ] || eval "$PRE"
    rc=0
    env WORK="$work" PATH="$work/bin:$PATH" MOVE_LOCAL_PV_ROOT="$work/moved" TMPDIR="$work" "$@" \
        bash "$dir/move-local-pv.sh" --ns "${NS:-apps}" --kind statefulset --name web \
        --target-node k3s-worker-63 --claims home,vault >"$work/out" 2>"$work/err" || rc=$?
}
line() { grep -n -- "$1" "$work/calls" | head -1 | cut -d: -f1; }
untouched() { ! grep -qE 'delete --raw|scale statefulset web --replicas=1' "$work/calls" && [ ! -e "$work/created-1.json" ]; }

for bad in t3code-work mcp-hub-work; do
    NS=$bad run
    [ "$rc" = 2 ] && [ ! -s "$work/calls" ] || fail "refuses_work_namespaces: $bad rc=$rc"
done

run
[ "$rc" = 0 ] || { cat "$work/err" >&2; fail "happy path failed: rc=$rc"; }
grep -qx 'replicas=1' "$work/out" || fail "must print replicas=1"
[ "$(line 'patch pv pv-home')" -lt "$(line ' scale ')" ] && [ "$(line 'patch pv pv-vault')" -lt "$(line ' scale ')" ] \
    || fail "retain_before_scale: both PVs must be Retain before the scale-down"
[ "$(grep -c ' scale ' "$work/calls")" = 1 ] || fail "the writer must be scaled once"
for c in home vault; do
    diff -r "$work/src/pv-$c" "$work/moved/apps_$c" >/dev/null || fail "copy of $c differs from its source"
    [ "$(stat -c %a "$work/moved/apps_$c/a/f")" = 640 ] && [ -L "$work/moved/apps_$c/link" ] || fail "copy of $c lost mode or symlink"
done
grep -- '-cf -' "$work/calls" | grep -q -- '--sparse' || fail "the source tar needs --sparse"
! grep -q 'kubectl apply' "$work/calls" || fail "binds_with_create_not_apply: kubectl apply used"
python3 - "$work" <<'EOF' || fail "binds_with_create_not_apply: wrong PV or claim"
import glob, json, sys
docs = [json.load(open(f)) for f in sorted(glob.glob(sys.argv[1] + "/created-*.json"))]
pvs = {d["metadata"]["name"]: d for d in docs if d["kind"] == "PersistentVolume"}
pvcs = {d["metadata"]["name"]: d for d in docs if d["kind"] == "PersistentVolumeClaim"}
for c in ("home", "vault"):
    pv = pvs[f"moved-apps-{c}"]["spec"]
    assert pv["claimRef"] == {"namespace": "apps", "name": c}, pv
    assert pv["storageClassName"] == "local-path" and pv["persistentVolumeReclaimPolicy"] == "Retain", pv
    assert pv["local"]["path"] == f"{sys.argv[1]}/moved/apps_{c}", pv
    assert pv["capacity"] == {"storage": "1Gi"}, pv  # the claim's request, not the 2Gi source PV
    assert pv["accessModes"] == ["ReadWriteOnce"], pv
    assert pv["nodeAffinity"]["required"]["nodeSelectorTerms"][0]["matchExpressions"][0]["values"] == ["k3s-worker-63"], pv
    claim = pvcs[c]
    assert claim["spec"]["volumeName"] == f"moved-apps-{c}", claim
    assert claim["metadata"]["namespace"] == "apps" and claim["metadata"]["labels"] == {"app": "web"}, claim
    assert claim["metadata"]["annotations"] == {"argocd.argoproj.io/sync-options": "Prune=false"}, claim
    assert "managedFields" not in claim["metadata"] and "uid" not in claim["metadata"], claim
EOF
grep -q "wait --for=jsonpath={.status.phase}=Bound pvc/home" "$work/calls" || fail "must wait for Bound"

run PENDING=vault
[ "$rc" = 1 ] && ! grep -q 'patch pv' "$work/calls" || fail "a Pending claim must stop before any change, rc=$rc"

run WRONG_UID=home
[ "$rc" = 1 ] && ! grep -q 'patch pv' "$work/calls" && grep -q 'is not bound to this claim' "$work/err" || fail "a PV bound to another claim must stop before any change, rc=$rc"

PRE='mkdir -p "$work/moved/apps_home"; touch "$work/moved/apps_home/"$'"'"'\n'"'"'' run
[ "$rc" = 1 ] && ! grep -q -- '-cf -' "$work/calls" && untouched || fail "nonempty_target_aborts_before_copy: rc=$rc"

PRE='mkdir -p "$work/moved" "$work/elsewhere"; ln -s "$work/elsewhere" "$work/moved/apps_home"' run
[ "$rc" = 1 ] && ! grep -q -- '-cf -' "$work/calls" || fail "a symlinked target must abort before the copy, rc=$rc"

run TAMPER=1
[ "$rc" = 1 ] && untouched && grep -q 'patch pv pv-home' "$work/calls" || fail "mismatch_leaves_source_alone: rc=$rc"

run FIND_FAIL=1
[ "$rc" = 1 ] && untouched || fail "a failing find in the remote manifest must abort, rc=$rc"

run PODS_FAIL=1
[ "$rc" = 1 ] && ! grep -q -- '-cf -' "$work/calls" || fail "a failing pod listing must not count as stopped, rc=$rc"

run CREATE_FAIL=1
saved=$(sed -n 's/.*kubectl create -f \(.*json\)$/\1/p' "$work/err" | head -1)
[ "$rc" = 1 ] && [ -f "$saved" ] && grep -q '"volumeName": "moved-apps-home"' "$saved" \
    || fail "a failed claim create must point to the saved replacement, rc=$rc"

run RECREATED=home
[ "$rc" = 1 ] && [ ! -e "$work/deleted-home" ] && ! grep -q 'bound-home' <(ls "$work") \
    || fail "a claim recreated during the copy must not be deleted, rc=$rc"

echo "ok: move-local-pv checks the binding, retains before scaling, copies with modes and links, stops on mismatch, failed find or used target, binds with create"
