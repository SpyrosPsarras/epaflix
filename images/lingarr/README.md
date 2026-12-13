# Lingarr batch-contract build

Upstream `ghcr.io/lingarr-translate/lingarr:1.5.0` at commit `1d451c6` with one
patch, `batch-contract.patch`, republished as `ghcr.io/spyrospsarras/lingarr`.
Release 1.4.1 ships part of behaviour 4 via lingarr-translate/lingarr#556 and
release 1.5.0 part of behaviour 2 via lingarr-translate/lingarr#615.
Behaviours 1, 3, 5, 6 and 7 still need the overlay in full.

## What the patch changes

Lingarr's `LocalAiService` chat batch path (used for cliproxy-free -> OpenRouter
free models) had three defects that together published untranslated subtitles
as translated, and the content-translation HTTP API had a fourth defect that
made big files untranslatable through Bazarr:

1. When the structured (`response_format: json_schema`) request failed to
   parse, it fell back to a request with no schema and no JSON instruction.
   Free models answered that with prose, so the fallback never parsed and the
   batch was lost. The fallback is removed; a parse failure is retried with the
   same structured request (`TranslateBatchAsync` already had the loop).
2. A structured response with fewer, extra, duplicate or empty positions was
   accepted as-is. `ValidateBatchCoverage` now rejects it (retryable). An empty
   source line may still come back empty. Upstream 1.5.0 retries only missing
   positions (`ValidateAllPositions`); both checks run. Empty `choices` and null `content`
   are retryable too instead of crashing the attempt.
3. `SubtitleTranslationService.RunBatch` filled any position the batch service
   did not return with the English source and logged a warning. It now throws,
   which fails the job (both callers already set `Failed` before writing
   anything: `TranslationJob` and `TranslateContentAsync`).
4. Upstream 1.4.1 lingarr-translate/lingarr#556 detaches `TranslateContentAsync`
   from the request token and reuses completed requests only when every
   position and source line matches. The overlay keeps both. Upstream returns
   409 for an active duplicate, which Bazarr treats as failure after its
   1920s HTTP timeout.
   The overlay instead waits for a running request that carries exactly the
   same lines (`AwaitDuplicateRequestAsync`), then uses upstream's
   completed-request check or starts fresh. A running request with other lines
   does not block: HolyArrs re-asks a smaller chunk of the same lines after its
   10-minute call timeout, and waiting behind the abandoned chunk made the
   re-ask time out again. Running requests are tracked in memory by a hash of
   their lines; a Pending/InProgress row this process did not start (left over
   from a restart) is waited for as before. A disconnecting waiter stops
   polling without cancelling the running translation. A Pending/InProgress request with no
   line activity for 60 minutes is reaped as Interrupted so the next POST
   starts fresh. This completes the retry convergence endorsed in
   lingarr-translate/lingarr#542, maintainer option 3.
5. `TranslateBatchWithStructuredOutput` wrapped every non-200 as
   `TranslationException`, which `TranslateBatchAsync`'s retry catch filters
   out (it matches on `HttpRequestException.StatusCode`) - so a provider 429
   failed the batch on attempt 1. groq's shared free-tier TPM window 429s
   with a "try again in ~8s" hint; 429/503 now surface as
   `HttpRequestException` and the existing 1/2/4/8/16s backoff retries them.
6. Callers re-POST content as a new request (Bazarr after a failure, HolyArrs
   with a smaller chunk after its own timeout), and `TranslateContentAsync`
   started every request from line 1. With the free pool out of daily quota
   most of the day, each retry re-spent its few successful batches on the same
   opening lines: 1 file completed between 2026-09-27 and 2026-10-05, ~200
   failed per day, one episode retried 62 times in a day. Under HolyArrs, 58%
   of the lines translated between 2026-12-10 and 2026-12-13 were lines Lingarr
   had already stored. A new batch request now carries over, for each line, the
   newest stored translation from any earlier request for the same content
   (running, completed, failed, interrupted or cancelled) whose position and
   source text still match and whose target is neither empty nor the source
   copied through (`CarryOverPriorLinesAsync`), stores them on the new request,
   and sends only the rest to the provider. With batch translation on, this also
   runs before a one-line request, which takes the individual-line path.
7. `TranslateSubtitlesBatch` sent every untranslated subtitle, so a sign or
   karaoke track paid for the same text thousands of times. It now sends each
   distinct source text once per request and gives every repeat the same
   translation, stored as its own line. Batches count distinct texts. Measured
   on 2026-11-05 samples of the Greek backlog: dialogue-size files send 76% of
   their lines, large sign and karaoke tracks 19%. The cost is one Greek form
   per repeated English line within a file, chosen by the owner.

Generate-API (non-chat) batches and per-line translation internals are unchanged
by the overlay. Upstream's individual-line content path and translated context
remain intact. The upstream test asserting behaviour 3 is deleted; the controller
tests for active duplicates are adapted to behaviour 4; upstream disconnect
and API cancellation tests remain.
The patched suite passes all 508 tests, including TranslationRequestServiceTests
for behaviours 4 and 6, the rate-limit retry tests for behaviour 5 and the
`TranslateSubtitlesBatch_*` tests for behaviour 7.

The init container (`2-k3s/08.servarr/lingarr/files/reconcile-ai-provider.sql`)
pins the provider to `or-free` and keeps `local_ai_structured_output` true, so
lingarr-translate/lingarr#574 cannot bypass the batch contract. Release 1.5.0
migration M0026 moves these keys from `settings` into `translation_services` and
`translation_service_settings`; the pin writes `settings` before M0026 and the
new tables after it. `bash images/lingarr/test-provider-pin.sh` runs the init
script against PostgreSQL at migrations 21, 23 and 26 with Lingarr's own
migrations; run it whenever `UPSTREAM_COMMIT` moves.

## Measured need

2026-09-13, production: 91 structured failures, 522 positions kept in English in
three hours across two free models (nemotron-3-super, nex-n2.5-pro). A 100-line
controlled job lost a whole 24-line batch this way while returning HTTP 200.

## Build

`.github/workflows/build-lingarr.yml`, on changes under `images/lingarr/**`.
Pin the printed digest in `2-k3s/08.servarr/kustomization.yaml`.

## Retire when

Retire only when upstream ships all seven behaviours above. Behaviour 4 requires
both waiting for an active duplicate instead of returning 409 and reaping a
request with no line activity for 60 minutes. Then drop this directory, the
workflow, and the overlay image pin, and pin `ghcr.io/lingarr-translate/lingarr`
to the new release tag with its GHCR digest. Tracked in
`.github/workflows/upstream-release-watch.yml`.

Moving `UPSTREAM_COMMIT` means re-checking `git apply --check` and picking the
matching upstream image digest for `BASE_IMAGE` (its
`org.opencontainers.image.revision` label must equal `UPSTREAM_COMMIT`).
