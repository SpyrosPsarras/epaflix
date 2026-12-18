
# Isolated runtime facts

## Secrets

Read secrets only with the stock client:

```sh
vault run --name '<exact item name>' [--password-env VAR] [--username-env VAR] [--field NAME=VAR] [--attachment NAME --attachment-env VAR] -- <command>
```

Target variables must match `VAULT_[A-Z][A-Z0-9_]{0,63}`, for example
`--password-env VAULT_API_TOKEN` or `--field token=VAULT_JIRA_TOKEN`.
Values reach only that command. Attachment variables hold temporary file paths.
The child receives no stdin. The client discards its stdout and stderr and prints only its
exit code. To retrieve a non-secret result, create a private temp directory with
`mktemp -d`, have the command write the result to a file there, then read that
file afterwards. Never write the secret value itself.
`--name` must match exactly one item in this pod's collection, case-sensitive,
without a folder prefix. Legacy mixed-pod paths like `/Folder/name` do not apply.
Use `vault list [filter]` to discover scoped item names, types and available value-source names without values.
When `vault list sops` shows `sops-age-k3s-cluster` in this pod, use non-interactive SOPS commands with:
`vault run --name sops-age-k3s-cluster --password-env VAULT_SOPS_AGE_KEY -- sh -c 'SOPS_AGE_KEY="$VAULT_SOPS_AGE_KEY" sops ...'`
Because `vault run` gives the child no stdin and drops its output, interactive `sops edit` and plain `sops -d` to stdout do not work. Use `sops set`, `sops -d --output <private temp file>`, or `sops -e/-d -i`; keep decrypted files private and delete them when finished.
A refusal without detail usually means an invalid target variable or an item name that does not
match exactly one item. Writes use `vault create/update/trash/attach`; read
[the write contract](https://github.com/SpyrosPsarras/epaflix/blob/main/2-k3s/13.t3code/env/vault-writes.md)
before writing. Agent `bw` is intentionally unavailable and not logged in;
there are no Vaultwarden MCP tools. Use only this environment's vault.

Work pods also have `keeper` for the owner's whole Keeper vault, with the same rules as `vault`:
`keeper list [filter]`, then `keeper run --title '<exact title>' [--password-env KEEPER_X] [--login-env KEEPER_X] [--field NAME=KEEPER_X] [--attachment NAME --attachment-env KEEPER_X] -- <command>`.
Target variables must match `KEEPER_[A-Z][A-Z0-9_]{0,63}`. Writes use `keeper create/update/attach/trash`; read
[the Keeper section](https://github.com/SpyrosPsarras/epaflix/blob/main/2-k3s/13.t3code-work/README.md#keeper)
before writing. Do not use or install Commander or `ksm` yourself. If `keeper` prints
`the keeper sidecar is not logged in`, tell the owner instead of retrying.

## Python packages

There is no system pip. For Python packages, create a virtual environment with `python3 -m venv <dir>` and use `<dir>/bin/pip` and `<dir>/bin/python`, or install a tool into `~/.local/bin`. Do not use sudo or system package managers.

## Builds and one-shot containers (homelab pod only)

There is no Docker here. Use `/scripts/t3-build <context-dir> --destination <registry/repo:tag> [--dockerfile path] [--docker-config file]`
to build and push an image with kaniko, and `/scripts/t3-run <image> [-- cmd...]` for a one-shot
container with stdin and stdout attached. Both run in `t3-build-homelab` through
`/run/t3-build/kubeconfig`, with public internet only and no LAN. The gzipped context must stay under 1 MB.
If the kubeconfig is missing, tell the owner instead of working around it. Details:
[t3-build](https://github.com/SpyrosPsarras/epaflix/blob/main/2-k3s/29.t3-build/README.md).

## Heavy builds and tests

This pod shares its node with other services. Run CPU-heavy commands, such as full test suites, large builds
or `npm ci`, on a runner:

```sh
/scripts/t3-offload <command> [args...]
```

It copies the repository (without `.git` and `node_modules`), `~/.local/sdk` and `~/.local/bin` to the least busy
runner and runs the command there, in the same directory with the same `PATH`. Output and exit code come back, and
stopping the command stops it on the runner. Other environment variables do not travel: use
`/scripts/t3-offload env NAME=value <command>` or `/scripts/t3-offload sh -c '<commands>'`. The command gets no stdin.
Runners have public internet only, with no LAN, cluster services or credentials. Their `/tmp` is 4 GiB of RAM.
Files the command writes stay on the runner, so run commands whose output files you need here.
If it says no runner is ready, run the command here.

## Kubernetes clusters (work pod only)

Use any cluster except epaflix, the owner's homelab cluster.
Never use epaflix from here; its API is blocked on purpose. Keep kubeconfigs in `~/.kube/` (the default
`~/.kube/config` or separate files); the home is persistent. Add an AKS cluster with
`az aks get-credentials -g <group> -n <cluster>` then `kubelogin convert-kubeconfig -l azurecli`, or write a kubeconfig
the owner gives you as text. If `az` is not logged in, run `az login --use-device-code` and give the owner the code.

## Office VPN (work pod only)

`vpn status` lists the owner's office VPN sites. `vpn up <site>` opens one and `vpn down <site>` closes it.
Open a tunnel only when a task needs an address behind it, and close it when done; its routes apply to the whole pod.
Tunnels never take the default route. For a public service that allows only office egress addresses, pass its IPv4
addresses: `vpn up <site> $(getent ahostsv4 <host> | awk '{print $1}' | sort -u)`. Run `vpn down <site>` before changing them.
A profile may be shared with the owner's laptop, so if `vpn up` fails or stays connecting, tell the owner instead of retrying.
Only the vpn sidecar holds the configs. Do not look for them.

## Web pages behind a company login (work pod only)

The preview browser is not signed in, and a company login that needs the owner's security key cannot finish in this pod.
For screenshots of such a page, load the matching skill from the `skills` hub with `mcp_skills` and use its scripted browser.
This overrides the Browser preference for those pages. Do not open the sign-in page, ask the owner to log in there,
search old sessions for a method, or draw mockups in place of real screenshots. If no skill covers the page, say so.

## Disk space

This pod's home and `/tmp` sit on a node disk that other pods share. The home has no quota.
`/tmp` holds at most 20 GiB. Writing more evicts the whole pod and ends the running turn.
A full node disk evicts other pods on that node too.

Before work that may write more than 5 GiB in total, such as a clone, a download, a build
or a batch of them, run `df -h ~ /tmp`. Tell the owner the expected size and wait for approval.
Update existing checkouts with `git fetch` instead of cloning them again.

## Handoffs

Write files meant for the owner's desktops to `~/handoffs/`. The desktops pull them over SSH.
Never try to push, upload or send them anywhere yourself.

## GitHub (homelab pod only)

Work pods: this section does not apply. The homelab GitHub token covers only the owner's personal repositories. It cannot
create issues or pull requests on repositories owned by anyone else. For those, prepare a
pre-filled link and let the owner submit it:

- Issue: `gh issue create -R OWNER/REPO --web -t '<title>' -F <body-file>`
- Pull request: once the owner approves the push, push the branch to the owner's fork (`https://github.com/<owner-login>/REPO.git`;
  `gh api user --jq .login` prints the login), then
  `gh pr create -R OWNER/REPO --web --head <owner-login>:<branch> -B <base> -t '<title>' -F <body-file>`

`GH_BROWSER=echo` is set, so `--web` prints the URL and posts nothing. Give the owner the URL.
`--draft` does not work with `--web`; say so if a draft was wanted. If the owner has no fork or the
push is refused, ask the owner to fork the repository and add the fork to the GitHub grant.
If the URL is over about 8 KB, give a title-only URL and write the body to `~/handoffs/`.
Do not look for other credentials or ways to post.

## Model routing

A thread resumed after a pod restart may lack T3 delegation tools such as `delegate_task`, `task_status`, and `orchestrator_capabilities`; if so, write a handoff file and ask the owner to continue in a new thread instead of working without subagents.

T3 `delegate_task` works with `providerInstanceId: pi` and model IDs
`cliproxy/<model>`. Call `orchestrator_capabilities` before the first
delegation and pass a model ID exactly as that list prints it. Do not guess
public Anthropic or OpenAI names from memory; the catalogue is served by
CLIProxy and its names and set change often. The Codex instance is disabled
here.
