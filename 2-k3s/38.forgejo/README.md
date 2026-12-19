# Forgejo

Forgejo holds the Homelable index history, live homelab config snapshots and the agent skills the MCP hubs serve, in private Git repositories. The `forgejo` database in `postgres-cluster` holds metadata. Repositories and attachments live on the `forgejo-data-pithari` PVC. Renovate updates the image pin in `kustomization.yaml`.

At https://git.epaflix.com, sign in through Authentik as a member of `authentik Admins`. The site is on Traefik's internal entrypoint only (LAN and Tailscale); from the internet it returns 404. Traefik forward auth gates the site, then Forgejo signs you in through the Authentik OIDC application `forgejo-sso`. Forgejo creates the account on first login from the part of your email before `@`. The `forgejo-role` scope sends `forgejo: admin` for `authentik Admins`, which makes the account a Forgejo admin. Password and basic-auth login are off; the bot uses tokens.

The hubs' `skills-mcp` pods read `spypsarras/skills` (homelab) and `spypsarras/skills-work` (work) through the internal service. Bots `skills-homelab-bot` and `skills-work-bot` each have write access to one repo. Their hub tokens are `read:repository` and live in Secret `skills-git` in `mcp-hub-homelab` and `mcp-hub-work`. The network policy admits only those pods from the hub namespaces. See the [MCP hub README](../23.mcp-hub/README.md#skills).

Token clients skip Authentik. Route `forgejo-token-https` sends Git smart-HTTP requests (`/<owner>/<repo>/info/refs`, `git-upload-pack`, `git-receive-pack`) and `/api/v1/` requests that carry `Authorization: token …` straight to Forgejo, which then requires a valid token. Browsers and API calls without a token still go through forward auth.

T3 Code reaches Forgejo through `fj` (Forgejo CLI 0.6 or later); its Forgejo provider ignores `tea`, and it finds `git.epaflix.com` only through an `fj` login, because the name contains neither `forgejo` nor `gitea`. The homelab and work pods sign in as `skills-homelab-bot` and `skills-work-bot` with a second token each, and the laptop signs in as `spypsarras` with its own token `t3-laptop-fj-<date>` (`fj --host https://git.epaflix.com auth add-token`, token on stdin). The pod tokens come from `13.t3code/env/tools/forgejo-grant.py`, see the [Forgejo grant](../13.t3code/env/isolated-runtime.md#forgejo-grant).

## Registry and runner access

On the internal entrypoint, Forgejo handles OCI requests under `/v2/` and runner RPCs sent by POST under `/api/actions/`. A browser login redirect breaks both protocols. The web UI still uses forward auth. Keep `REQUIRE_SIGNIN_VIEW` enabled so anonymous registry requests get a Bearer challenge instead of package data.

After a reviewed sync, check `/v2/` without credentials. Expect HTTP 401 with `WWW-Authenticate: Bearer`, not a login redirect. Test an authenticated pull from a disposable client before changing image pins. Register runners separately and keep publishing disabled until a read-only job passes in isolation. Revert the additional route if browser authentication changes or anonymous package reads succeed.

## Disposable pilot checks

`checks/` creates a restricted namespace, a network policy and a `pilot-job` ConfigMap. Argo CD does not start a runner. Only use the template for reviewed manual checks on the pilot repositories. It runs code in the runner container, so the job can read its own registration. Never mount an organization token, reusable registration, Docker socket, production key or publishing credential.

Manual dispatch grants the job token write access to its repository on Forgejo 17.0.3. Keep this runner idle for read-only checks. Use the offline template below instead.

Before each runner run the owner registers a repository-scoped **ephemeral** runner with label `homelab-checks:host`. Verify the scope and ephemeral flag in Forgejo. Supply only that runner's connection in the `config.yaml` key of the external `pilot-registration` Secret. Configure one connection using the cluster Service, disable the cache and set a 15 minute job timeout. The job can reach DNS, Forgejo and public HTTPS, not the rest of the LAN. Only run one pilot at a time.

Verify the approved workflow SHA and that no other jobs are queued. Dispatch the manual check, then create one Job from the template with `kubectl -n forgejo-checks get configmap pilot-job -o jsonpath='{.data.job\.yaml}' | kubectl create -f -`. Verify both the workflow result and runner retirement in Forgejo. The Job expires after an hour. If it times out before receiving a job, stop and check the registration before retrying. Do not assume an unused registration has expired.

The release runner in `29.t3-build` may start Jobs here and read their results (`checks/runner-rbac.yaml`). Its pod runs in its own namespace. The `runner-*.enc.yaml` files hold its registration (one connection per released repository) and the logins of eight restricted Forgejo accounts it uses: six that can read one repository each, one that can publish packages and one that can only pull them.

### Offline checks

`pilot-job` also holds `offline-job.yaml` and `unpack.py`. The namespace denies ingress and egress by default. Only the original runner label has network access. Verify the live policy and probe the offline label with synthetic inputs before sending private source.

The operator exports a reviewed commit with a repository-specific read grant. A separate launcher supplies a unique source Secret name, `PILOT` and `SOURCE_SHA256`. For infrastructure it also sets a unique wheel Secret name and makes that volume required. Create immutable inputs owned by the Job, each at most 850 KiB before encoding. The ZIP contains regular files and a launcher-generated `.offline-checks.sh`. No Git metadata, credentials or repository code run on the operator host.

The init container verifies and unpacks inputs. The test container sees only scratch volumes. Record the Job UID, source revision, digests and exit status outside the pod. Treat missing results as failure. The Job expires five minutes after finishing and Kubernetes collects its inputs.

## Agent instructions

`AGENTS.md` at the root of `spypsarras/skills` and `spypsarras/skills-work` holds the T3 runtimes' agent rules and the owner's preferences. The pods load a push within about a minute, see [Instructions from Forgejo](../13.t3code/env/isolated-runtime.md#instructions-from-forgejo). Each bot pushes `AGENTS.md` changes to its own repo directly. That is the owner's choice. The agent can change its own rules, and Forgejo's commit history shows who changed what. To require owner review of `AGENTS.md` while bots keep pushing skills, give `main` this branch protection rule:

- Push restricted to an allowlist with only `spypsarras`, deploy keys off.
- Merge restricted to an allowlist with only `spypsarras`.
- Unprotected file patterns `*/**`.
- No protected file patterns.

Forgejo then accepts a push from a user outside the allowlist only when every changed file matches an unprotected pattern (`routers/private/hook_pre_receive.go` in v17.0.2). Patterns are lowercase globs with `/` and `.` as separators, so `*/**` matches every file inside a top-level folder whose name has no dot. That covers every skill and no root file. The bots keep pushing skill changes to `main`, and a bot change to `AGENTS.md` has to be a pull request that only the owner can merge. Do not list `AGENTS.md` as a protected file pattern. Forgejo also refuses to merge pull requests that touch protected files.

After saving the rule, check both directions. A bot push that adds a root file fails with `Not allowed to push to protected branch main`. A bot push that changes only a skill folder succeeds.

## After deploy

1. With the owner's approval, copy the dnsmasq config to Pi-hole and restart `pihole-FTL`. Add the matching Unbound local zone to the live file, then check and reload Unbound. See the [Pi-hole README](https://git.epaflix.com/homelab/homelab-infra/src/branch/main/1-proxmox/pihole/README.md) for paths and commands.
2. Add the Authentik login source once. The client id and secret go from Secret `forgejo-secrets` straight into the pod and are not printed. They also live in provider `forgejo-sso` of `2-k3s/07.authentik-deployment/authentik-iac-blueprint.enc.yaml`; rotate both files in the same PR. Then find the source id with `forgejo admin auth list`, run the same pipe with `forgejo admin auth update-oauth --id <id> --key "$id" --secret "$secret"`, and restart Forgejo with `kubectl -n forgejo rollout restart deploy/forgejo`, because the running server keeps the old credentials.

   ```sh
   kubectl -n forgejo get secret forgejo-secrets -o go-template='{{.data.OIDC_CLIENT_ID|base64decode}}{{"\n"}}{{.data.OIDC_CLIENT_SECRET|base64decode}}{{"\n"}}' \
     | kubectl -n forgejo exec -i deploy/forgejo -- sh -c 'read -r id; read -r secret; forgejo admin auth add-oauth --name authentik --provider openidConnect --key "$id" --secret "$secret" --auto-discover-url https://auth.epaflix.com/application/o/forgejo-sso/.well-known/openid-configuration --scopes email --scopes profile --scopes forgejo --required-claim-name forgejo --group-claim-name forgejo --admin-group admin --skip-local-2fa'
   ```

3. From your own terminal, create the bot and its two `write:repository` tokens, one for Homelable's Git sync and one for the live config snapshot job. Each token prints once; paste it only into the agent's hidden-input card. The first token also has `write:user`, because Forgejo needs it to create the bot's repo through `POST /user/repos`. The bot's first push creates the private repo `homelab-live`; `homelable-config` is created empty beforehand ([Homelable README](../40.homelable/README.md#git-history)). The bot was first created as `rackpeek-bot`. Renaming it to `homelab-bot` in Site administration keeps its repos and tokens.

   ```sh
   kubectl -n forgejo exec deploy/forgejo -- forgejo admin user create --username homelab-bot --email <bot email> --random-password --must-change-password=false
   kubectl -n forgejo exec deploy/forgejo -- forgejo admin user generate-access-token --username homelab-bot --token-name homelable-config --scopes write:repository,write:user --raw
   kubectl -n forgejo exec deploy/forgejo -- forgejo admin user generate-access-token --username homelab-bot --token-name homelab-live --scopes write:repository --raw
   ```
