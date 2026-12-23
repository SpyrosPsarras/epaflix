# Homelab SSH and cluster access

This agent has cluster-admin and full homelab SSH access. The work boundary is
an operating rule, not a technical restriction. Never read, exec, log,
port-forward or copy anything in namespaces `t3code-work` and `mcp-hub-work`,
or node paths holding their volumes. Never use an Azure or Entra login or any
work credential. Confirm with the owner before deleting data.

The owner or an admin performs the first access-app sync, only after confirming
this guide is mounted in the replacement pod. The homelab agent cannot patch
Applications before receiving the grant. Argo CD follows branch `deployed`, which
CI moves to a merge commit once every check on `main` passed. Once granted, wait
until `deployed` contains the merge, then request the Argo sync at the SHA of
`deployed` through the Kubernetes API.
Select only the reviewed resources in `resources`, including obsolete resources
that need pruning. Dry-run first by adding `"dryRun":true` inside `sync`, inspect
the result, then submit the same operation without `dryRun`:

```sh
kubectl -n argocd patch application <app> --type merge -p '{"operation":{"initiatedBy":{"username":"homelab-agent"},"sync":{"revision":"<deployed sha>","prune":true,"dryRun":true,"resources":[...]}}}'
kubectl -n argocd patch application <app> --type merge -p '{"operation":{"initiatedBy":{"username":"homelab-agent"},"sync":{"revision":"<deployed sha>","prune":true,"resources":[...]}}}'
```

Wait for the dry-run operation to finish and inspect its resource results before
submitting the real sync. Replace the placeholders with the reviewed Application,
`deployed` SHA and Argo resource selectors. Never sync a commit that `deployed`
does not contain.

## SSH

Run `ssh homepc true`, `ssh laptop true` or `ssh k3s-master-51 true` before
working on a host. Use the same aliases with scp and rsync. Other configured
aliases are in `/run/t3-ssh-inventory/homelab-ssh.conf`, generated from the homelab DNS
records. Do not ask for an address, user, password or private key.

OpenSSH selects `/run/t3-vault/ssh-agent.sock` through `IdentityAgent` for
inventory hosts. T3 processes and SSH login sessions do not receive
`SSH_AUTH_SOCK`, so other clients do not see the agent by default. The homelab
vault sidecar loads the approved collection's SSH-key items into a UID-1001
agent.
With no SSH-key items, the pod stays usable but the agent is empty and
outbound SSH cannot authenticate. The owner must move the intended keys into
scope. The sidecar picks up key changes within about 10 seconds, without a
restart. An SSH command that was authenticating while the agent reloaded can
fail once; run it again. There are no fallback identity
files, forwarded agents or owner vault logins. Do not read `~/.ssh` or fetch
SSH keys from the vault yourself. If the agent fails, report the failure from
`ssh -v <name> true` without dumping environments or vault responses.

Inventory hosts use the homelab agent and accept a new host key on first
contact. `github.com` uses the same agent with pinned host keys, described
below. Every other host uses no agent and requires strict host-key checking,
even when `SSH_AUTH_SOCK` points to the homelab agent. The config remembers
inventory host keys on the homelab home PVC and rejects a changed key. First
contact uses trust on first use, not an independently verified host key. Do
not delete known_hosts or weaken host-key checking to bypass a mismatch.

`github.com` is the only non-inventory hostname that uses the homelab agent,
so `git@github.com:` remotes fetch and push over SSH. GitHub must know the
public key of a homelab collection SSH key item. Its host keys are pinned from
GitHub's published keys in `~/.ssh/github_known_hosts`; never use `ssh-keyscan`
or accept a new GitHub host key. Check with `ssh -T git@github.com` and report
only the exit code: 1 is success, because GitHub prints a greeting and closes
the session.

`laptop` needs the home LAN. When away, use `laptop-ts`, which goes through
the cluster's Tailscale router.
