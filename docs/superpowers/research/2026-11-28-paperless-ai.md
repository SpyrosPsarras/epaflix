# Paperless-AI v4.8.0 for the homelab: research notes

Sources read on 2026-11-28:

- clusterzx/paperless-ai at tag `v4.8.0` (commit `a929158`). Links below use `PAI/<path>` = `https://github.com/clusterzx/paperless-ai/blob/v4.8.0/<path>`.
- ventouxlabs/paperless-go at `main` (commit `960f179`, 2026-11-20) and tags `v1.1.7` and `v1.5.2`. `PGO@<ref>/<path>` = `https://github.com/ventouxlabs/paperless-go/blob/<ref>/<path>`.
- llama.cpp `master` (commit `ec3dac2`, 2026-11-28): `tools/server/README.md` and `tools/server/server-context.cpp`.
- paperless-ngx `docs/configuration.md` at tag `v3.4.2`. I used it only to confirm the native AI settings mentioned in section 1.

Nothing was deployed or tested. Every claim comes from reading the code or docs.

## 1. Paperless Go AI chat against Paperless-AI

**Verdict: the released app cannot sign in to Paperless-AI v4.x.** The chat endpoints still exist in v4.8.0, but the app's login call does not.

What the app does (identical in F-Droid's current `1.1.7`, the latest GitHub release `v1.5.2`, and `main`):

| Step | Request | Source |
| --- | --- | --- |
| Login | `POST <ai-url>/login`, body `username=…&password=…` (`application/x-www-form-urlencoded`), redirects off. It looks for a `jwt=` cookie in `Set-Cookie`. | `PGO@v1.1.7/lib/features/ai_chat/chat_service.dart` L47-101 |
| Auth on later calls | Sends the cookie value two ways: `Authorization: Bearer <jwt>` and `Cookie: jwt=<jwt>` | same file L104-118 |
| Archive chat (RAG) | `POST api/rag/ask` `{"question": …}`, reads `answer` and `sources[].doc_id/title` | same file L120-128 |
| Document chat | `GET chat/init/<id>`, then `POST chat/message` `{"documentId","message"}`, reads SSE `data: {"content":…}` up to `data: [DONE]` | same file L211, L252 |

- "Paperless-AI Credentials" is a username and password, kept in secure storage. The app does not take an API key, and it does not send `x-api-key` (`PGO@main/lib/features/ai_chat/chat_notifier.dart` L117-135).
- When no credentials are saved, the app calls the endpoints without any auth header (same file L127-130).
- The app's README links the old `clusterpj/paperless-ai` project and names no version (`PGO@main/README.md` L62).
- F-Droid lists `com.ventouxlabs.paperlessgo.nogoogle` at `CurrentVersion: 1.1.7` (`https://gitlab.com/fdroid/fdroiddata/-/raw/master/metadata/com.ventouxlabs.paperlessgo.nogoogle.yml`).

What v4.8.0 offers:

- The legacy routes are kept: `POST /api/rag/ask` (`PAI/src/server/routes/rag.ts` L82-97), `GET /chat/init/:id` and `POST /chat/message` (`PAI/src/server/routes/documents.ts` L414-455). The response shapes match what the app parses. The docs list them as "Kept from 3.x" (`PAI/docs/guide/api.md`).
- There is no `POST /login`. Password login is now `POST /api/auth/login` with JSON (`PAI/src/server/routes/system.ts` L71-110). An unknown POST gets `404 {"error":"Route … not found"}` (`PAI/src/server/http/app.ts` L353-367), so the app's login fails with "Login error".
- The session cookie is named `paperless_ai_session`, not `jwt` (`PAI/src/server/auth.ts` L14).
- v4 accepts `Authorization: Bearer <personal API key>` or `x-api-key` (`PAI/src/server/auth.ts` L145-175). The app can only fill that header with a token from its broken login, so there is no way to hand it an API key.
- The v4 native-app login is `POST /api/auth/token` (`PAI/docs/guide/api.md`). Paperless Go does not call it.
- I found no Paperless Go issue about Paperless-AI v4 (GitHub issue search for "paperless-ai" in ventouxlabs/paperless-go).

**Alternative.** Paperless Go `main` added native Paperless-ngx 3.x chat (commit `070e075`, PR #50, 2026-10-05). It is not in any release yet: `native_chat_service.dart` is missing at tag `v1.5.2`. That chat calls `POST api/documents/chat/` on Paperless-ngx itself and is used when `GET api/ui_settings/` reports `settings.ai_enabled=true` (`PGO@main/lib/core/api/paperless_api.dart` L393-415, `PGO@main/lib/core/api/server_capabilities.dart`, `PGO@main/lib/features/ai_chat/native_chat_providers.dart` L89-107). Paperless-ngx 3.4.2 documents `PAPERLESS_AI_ENABLED`, `PAPERLESS_AI_LLM_BACKEND=openai-like`, `PAPERLESS_AI_LLM_ENDPOINT` and `PAPERLESS_AI_LLM_EMBEDDING_BACKEND` (`openai-like`, `huggingface` or `ollama`) (`https://github.com/paperless-ngx/paperless-ngx/blob/v3.4.2/docs/configuration.md` around L2132-2261). I have not checked that `api/documents/chat/` exists in 3.4.2.

## 2. Container

- **Image:** `clusterzx/paperless-ai:4.8.0` on Docker Hub (also tagged `4.8.0-cpu`). Multi-arch amd64 and arm64, index digest `sha256:1a015fd3109da1659e454b5827d33b87fb3d43560722916478e06d03edbf8a78`, pushed 2026-11-27 (Docker Hub tags API). There is also a `4.8.0-cuda` variant (amd64 only). The release workflow pushes the same tags to `ghcr.io/clusterzx/paperless-ai` (`PAI/.github/workflows/docker-build-push.yml` L48-64). I did not check the GHCR digest. Note from issue #1039: the maintainer once re-pushed a fixed image under an existing tag (`:v4.6.0`), so pin by digest.
- **Port:** 3000 (`PAPERLESS_AI_PORT`, `EXPOSE 3000`), `PAI/Dockerfile` L62-74.
- **Persistent path:** `/app/data` (`VOLUME`, `PAPERLESS_AI_DATA_DIR`). It holds `config.json`, `paperless-ai.db` (SQLite), `index.db` (search index), `models/` (embedding and OCR models), `backups/`, `setup-code`, `tmp/` and, for the built-in archive only, `library/` and `exports/` (`PAI/src/server/context.ts` L68-69, `PAI/src/server/rag/service.ts` L225). `/scans` is only needed for the built-in archive (`PAI/docs/guide/installation.md`).
- **User:** the Dockerfile has no `USER`, so it runs as root (base `node:22-bookworm-slim`). The 3.x `PUID`/`PGID` variables are "no longer used" (`PAI/docs/guide/upgrading.md`). The compose file only drops all capabilities and sets `no-new-privileges` (`PAI/docker-compose.yml`). Running as UID 1000 (the `node` user in the base image) with `fsGroup` is undocumented. The code writes under the data directory, but I have not tested it, and `readOnlyRootFilesystem` is also untested.
- **Memory/CPU:** no overall figure is documented. The documented pieces are: local embedding worker ≈ 0.5 GB RAM while indexing, freed after 5 idle minutes; vector index ≈ 40 MB per 100,000 passages with the local model (`PAI/docs/guide/ask-your-archive.md`); LibreOffice 1-1.3 GB, but only for the built-in archive with Office enabled (`PAI/docs/guide/built-in-archive.md`). OCR is off by default (`PAI/src/server/config/schema.ts`, `ocr.enabled` false).
- **Health:** `GET /health` needs no auth. It returns 200 `{"status":"healthy"|"not_configured","version"}` and 503 only when SQLite fails (`PAI/src/server/routes/system.ts` L43-50). The image HEALTHCHECK calls it (`PAI/Dockerfile` L76-77). A pod that has not finished setup still reports 200.

## 3. Configuration

Settings live in `data/config.json`. Environment variables override them and show as locked in the UI. Empty variables are ignored (`PAI/docs/guide/configuration.md`, mapping in `PAI/src/server/config/legacy.ts` `ENV_MAPPINGS`).

**Only through the wizard or UI (database or `config.json`):** the first admin account (`setupCompleted` has no env var, `PAI/src/server/context.ts` L114-120), users, personal API keys, the prompt library (`PROMPT_RULES` refers to library prompts by name), `processing.maxAttempts`, `rag.topK`, `rag.contextTokens`, `rag.autoSync`, `security.sessionHours`, and the prompt wizard (`PAI/src/server/config/schema.ts`). If any credential is set by env before the first account exists, the wizard asks for a setup code. The code is printed in the log and written to `data/setup-code` (`PAI/docs/guide/installation.md`).

Env vars for the items asked (names from `PAI/src/server/config/legacy.ts`):

| Need | Variable(s) | Notes |
| --- | --- | --- |
| Paperless-ngx | `PAPERLESS_API_URL` (or `PAPERLESS_URL`), `PAPERLESS_API_TOKEN`, optional `PAPERLESS_PUBLIC_URL` | URL with or without `/api` |
| OpenAI-compatible provider | `AI_PROVIDER=custom`, `CUSTOM_BASE_URL`, `CUSTOM_MODEL`, optional `CUSTOM_API_KEY`, `CUSTOM_EXTRA_BODY` (JSON) | The base URL includes `/v1`; the client appends `/chat/completions` (`PAI/src/server/ai/openai.ts` L28-29, L232). Thinking off for llama.cpp: `{"chat_template_kwargs":{"enable_thinking":false}}` (`PAI/docs/guide/local-models.md`) |
| Model limits | `TOKEN_LIMIT` (default 128000), `RESPONSE_TOKENS`, `AI_TEMPERATURE`, `AI_TIMEOUT_SECONDS` (default 300) | Set `TOKEN_LIMIT` to llama-server's real context size |
| Embeddings | `RAG_ENABLED` (default true), `RAG_EMBEDDING_PROVIDER` (`local`, `openai`, `ollama`, `custom`, `azure`, `none`), `RAG_EMBEDDING_MODEL`, `RAG_QUERY_EXPANSION`, `RAG_QUERY_PROMPT`, `RAG_DOCUMENT_PROMPT` | See section 4 |
| Chat only | `DISABLE_AUTOMATIC_PROCESSING=true` | Stops the scheduled scan only. `POST /api/webhook/document` still queues documents when automatic processing is off (`PAI/src/server/routes/processing.ts` L194-225), so do not create the Paperless workflow webhook. Manual review in the UI still works |
| Trigger / exclude tags | `PROCESS_PREDEFINED_DOCUMENTS=true` + `TAGS`, `REMOVE_TRIGGER_TAGS`, `EXCLUDE_TAGS` | `EXCLUDE_TAGS` also applies to the webhook |
| Restrict tags / correspondents / types | `RESTRICT_TO_EXISTING_TAGS`, `RESTRICT_TO_EXISTING_CORRESPONDENTS`, `RESTRICT_TO_EXISTING_DOCUMENT_TYPES` | Independent booleans. `true`/`false`/`true` restricts tags and types and still lets the AI create correspondents (`PAI/src/server/processing/applier.ts` L159, L198, L223). `USE_EXISTING_DATA` sends the existing lists to the AI |
| No created-date changes | `ACTIVATE_DOCUMENT_DATE=false` | The applier only patches `created` when this is on (`applier.ts` L185-189). Also `ACTIVATE_TAGGING`, `ACTIVATE_CORRESPONDENTS`, `ACTIVATE_DOCUMENT_TYPE`, `ACTIVATE_TITLE`, `ACTIVATE_CUSTOM_FIELDS` |
| Custom fields | `ACTIVATE_CUSTOM_FIELDS`, `CUSTOM_FIELDS` as 3.x JSON, e.g. `{"custom_fields":[{"value":"Total","data_type":"monetary","currency":"EUR"}]}` | `monetary` is supported: the prompt asks for a decimal amount, and the applier writes it in Paperless format with the currency from the value, the field's default or the configured one (`PAI/src/server/config/legacy.ts` `parseLegacyCustomFields`, `PAI/src/server/processing/applier.ts` L46-77, `PAI/src/server/processing/prompt.ts` L170). A configured field missing in Paperless is created, except `select` fields |
| Processed tag | `ADD_AI_PROCESSED_TAG`, `AI_PROCESSED_TAG_NAME` (default `ai-processed`) | |
| Failure tag | none | Failures are retried up to `maxAttempts` (default 3, UI only) and shown in the history (`PAI/src/server/processing/engine.ts` L552-555). I found no failure-tag setting |
| Prompt | `SYSTEM_PROMPT`, `USE_PROMPT_TAGS` + `PROMPT_TAGS`, `PROMPT_RULES` (JSON) | |
| Other | `SCAN_INTERVAL` (cron, default `*/30 * * * *`), `OVERWRITE_CORRESPONDENT`, `SHARE_CREATED_OBJECTS`, `TRUST_PROXY`, `TZ`, `JWT_SECRET`, `API_KEY` | `JWT_SECRET` and `API_KEY` are generated when unset (`PAI/docs/guide/configuration.md`) |

Secrets that belong in a Kubernetes Secret: `PAPERLESS_API_TOKEN`, `CUSTOM_API_KEY` (if set), `JWT_SECRET`, `API_KEY`, `OIDC_CLIENT_SECRET` (`SECRET_PATHS` in `PAI/src/server/config/schema.ts`).

The Paperless-ngx API user needs view and change on documents, tags, correspondents, document types and custom fields. Only documents it may change are processed (`PAI/docs/guide/installation.md`). Whether a view-only token is enough for chat-only use is undocumented.

## 4. RAG chat and embeddings

- Embeddings run in-process. There is no Python service any more: the 3.x `RAG_SERVICE_URL` is dropped (`PAI/docs/guide/upgrading.md`). Options (`PAI/docs/guide/ask-your-archive.md`):
  - `local` (default): `Xenova/multilingual-e5-small`, ~120 MB, downloaded once from Hugging Face into `data/models`. It runs on the CPU in a worker thread (`PAI/src/server/rag/embedWorker.ts` L24-25). The first start needs egress to Hugging Face.
  - `custom`: OpenAI-compatible `POST <CUSTOM_BASE_URL>/embeddings`, with the same base URL and key as the chat provider (`PAI/src/server/ai/factory.ts` L185-187). A separate embedding endpoint is not supported (open issue #1054).
  - `ollama`: uses `OLLAMA_API_URL`.
  - `none`: BM25 keyword search only.
- **Index:** SQLite `data/index.db` (passages, full-text index, embedding blobs) plus an int8 vector index held in RAM (`PAI/src/server/db/indexDatabase.ts`, `PAI/docs/guide/ask-your-archive.md`).
- **Answers** use the chat provider. "Smart search terms" add one more LLM call per question (`RAG_QUERY_EXPANSION`, on by default).
- **Fully local with today's llama-server:** yes, with `RAG_EMBEDDING_PROVIDER=local` and `AI_PROVIDER=custom` pointing at llama-server. Nothing else is needed.
- **llama-server embeddings:**
  - A server started without `--embeddings` answers `/v1/embeddings` with "This server does not support embeddings. Start it with `--embeddings`" (`server-context.cpp`, `handle_embeddings_impl`).
  - `--embeddings` means "restrict to only support embedding use case; use only with dedicated embedding models" (`tools/server/README.md` L217).
  - So one single-model process cannot serve both chat and embeddings. You need a second llama-server with an embedding GGUF, or router mode.
  - Router mode (start without a model, plus `--models-dir` or `--models-preset`) serves several models from one endpoint and routes by the `model` field (README "Using multiple models", L2071-2217). With router mode, `RAG_EMBEDDING_PROVIDER=custom` and `RAG_EMBEDDING_MODEL=<embedding model name>` would reach the right model through the shared base URL. Inference from the docs, not tested.
  - A second, separate llama-server cannot be configured for embeddings because of #1054.

## 5. Web UI and API authentication

- **Login:** local username and password, optional TOTP 2FA, and OIDC SSO. Authentik is documented: confidential client, redirect URI `https://<host>/api/auth/oidc/callback`, issuer `https://authentik.example.com/application/o/<slug>/` (`PAI/docs/guide/single-sign-on.md`). Env vars: `OIDC_ENABLED`, `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_ALLOWED_GROUPS`, `OIDC_ADMIN_GROUPS`, `OIDC_AUTO_CREATE`, `PASSWORD_LOGIN=false`, and `PAPERLESS_AI_URL` for the public address (`PAI/docs/guide/configuration.md`).
- **Forward auth:** there is no trusted-header login. I found no `Remote-User` or `X-authentik-*` handling in `src/server`. A forward-auth proxy can sit in front as an extra gate, but users still sign in to Paperless-AI. Set `TRUST_PROXY=1`. Forward auth would also block app and API clients on `/api/*` and `/chat/*`: Paperless Go refuses cross-origin redirects (`PGO@main/lib/features/ai_chat/chat_service.dart` L124-186).
- **Setup window:** until the first account exists, the wizard is open to anyone who can reach it. Finish setup before exposing the service (`PAI/docs/guide/installation.md`).
- **API keys:**
  - Personal keys are created in *Settings → API keys* with scopes (read, change, delete, labels, upload, ask & chat, MCP, webhook, OCR API, admin), optional library limits, expiry and rate limit.
  - Native apps can get a key themselves through `POST /api/auth/token` `{username, password, deviceName}`, which returns a `pai_…` key shown once.
  - Keys are sent as `x-api-key`, `Authorization: Bearer` or `Authorization: Token` (`PAI/docs/guide/api.md`, `PAI/docs/guide/mcp.md`).
  - The legacy global key (`API_KEY`, *Settings → API & webhooks*) still works with admin rights.
  - Paperless Go uses none of these (section 1).
- **CSRF (4.7.1+):** cookie-session changes need an `X-Requested-With` header. Key-based calls are not affected (`PAI/docs/guide/upgrading.md`).

## 6. Known issues

- **Paperless-ngx 3.5.0+ (not 3.4.2):** `ALLOWED_HOSTS` no longer falls back to `*` when `PAPERLESS_URL` is set. Paperless-AI then gets a Django 400. Fix: add the host Paperless-AI uses (here `paperless`) to `PAPERLESS_ALLOWED_HOSTS` (issue #1000, maintainer comment; hint in `PAI/src/server/paperless/client.ts` L141). This matters when Paperless-ngx is upgraded past 3.4.2.
- **Thumbnails 406 on Paperless-ngx 3.5.1:** fixed. v4.8.0 sends `Accept: */*` (issue #1039, `PAI/src/server/paperless/client.ts` L296).
- **Document versions (3.x):** only the opt-in searchable-PDF feature (`OCR_SEARCHABLE_PDF`, off by default) writes versions. It needs `PAPERLESS_OCR_MODE=skip` (`PAI/docs/guide/ocr.md`, `PAI/docs/guide/upgrading.md` "To 4.7"). No other version-related bug was found. The API client prefers API v10 on 3.x (`PAI/src/server/paperless/client.ts` L28-31).
- **llama.cpp:**
  - No separate embedding endpoint (#1054, open).
  - The client starts with `response_format: json_schema` and falls back to `json_object` or none if the server rejects it (`PAI/src/server/ai/openai.ts` L1-10, L186-187). llama-server accepts the OpenAI `json_schema` wrapper (README L1469).
  - Reasoning output returned as chunk arrays was fixed in 4.1.x (#1002).
  - In single-model mode llama-server ignores the `model` field (README L1605), so the alias `qwen3.8-bonsai:27b` is not checked.
  - With the default `TOKEN_LIMIT` of 128000, prompts can exceed a smaller llama-server context.
- **Healthcheck failures** (#995, 4.0.0): the maintainer could not reproduce them. Closed.

## Open unknowns

- Q1: Whether Paperless-AI runs cleanly as non-root (UID 1000) or with a read-only root filesystem. Undocumented and untested.
- Q2: Memory and CPU sizing for chat-only with local embeddings. No upstream figure exists; measure after deploy.
- Q3: Whether a view-only Paperless token is enough for RAG indexing and chat.
- Q4: Whether Paperless-ngx 3.4.2 exposes `POST /api/documents/chat/`, and when Paperless Go will release native chat (merged to `main`, not in `v1.5.2` or F-Droid `1.1.7`).
- Q5: Whether the homelab llama-server runs in single-model or router mode, which decides the embeddings option in section 4. I did not inspect the cluster.
- Q6: The GHCR digest for 4.8.0. Only the Docker Hub digest was checked.
