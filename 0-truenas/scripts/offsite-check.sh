#!/usr/bin/env bash
# Hourly on TrueNAS: Discord alert when a replica dataset or the Google Drive sync goes stale.
# Spec: docs/superpowers/specs/2026-12-06-volume-backups-design.md
set -euo pipefail

STATE_DIR="${STATE_DIR:-/var/tmp/offsite-check}"
DISCORD_ENV_FILE="${DISCORD_ENV_FILE:-/root/.config/discord-webhook.env}"
REPLICAS=(mpara-tank-lan/replicas/immich pithari/replicas/minio)
LIMIT=$((30 * 3600))
# shellcheck source=/dev/null
if [ ! -r "${DISCORD_ENV_FILE}" ] || ! . "${DISCORD_ENV_FILE}" \
    || [ -z "${DISCORD_WEBHOOK_URL:-}" ] || [ -z "${DISCORD_ROLE_ID:-}" ]; then
    echo "${DISCORD_ENV_FILE} is missing or does not set DISCORD_WEBHOOK_URL and DISCORD_ROLE_ID" >&2
    exit 2
fi
mkdir -p "${STATE_DIR}"
now="$(date +%s)"
failing=0

notify() {
    local title="$1" priority="$2" body="$3" json
    json="$(jq -n --arg username 'TrueNAS' --arg title "${title}" --arg priority "${priority}" \
        --arg body "${body}" --arg role "${DISCORD_ROLE_ID}" '
        ($priority == "high" or $priority == "urgent") as $loud
        | {username: $username,
           content: ((if $loud then "<@&\($role)> " else "" end) + "**\($title)**\n\($body)")}
        + {allowed_mentions: (if $loud then {roles: [$role]} else {parse: []} end)}')" || return
    # The webhook URL goes to curl as a config on stdin, never in argv.
    printf 'url = "%s"\n' "${DISCORD_WEBHOOK_URL}" | curl -fsS -4 -m 10 -K - \
        -H 'Content-Type: application/json' --data-binary "${json}" >/dev/null || true
}

# report <key> <ok|bad> <what> <message>
report() {
    local key="$1" status="$2" what="$3" message="$4" flag="${STATE_DIR}/$1.failing"
    if [ "${status}" = ok ]; then
        if [ -f "${flag}" ]; then
            notify "TrueNAS ${what} is fresh again" "default" "${message}"
            rm -f "${flag}"
        fi
        return
    fi
    failing=1
    if [ ! -f "${flag}" ]; then
        notify "TrueNAS ${what} is stale" "high" "${message}"
        : >"${flag}"
    fi
}

for ds in "${REPLICAS[@]}"; do
    key="replica-${ds//\//_}"
    if newest="$(zfs list -H -p -t snapshot -o creation -s creation -d 1 "${ds}" 2>/dev/null | tail -n 1)" && [ -n "${newest}" ]; then
        if [ $((now - newest)) -gt "${LIMIT}" ]; then
            report "${key}" bad "replica ${ds}" "The newest snapshot of ${ds} is $(((now - newest) / 3600)) hours old. Check the replication task in the TrueNAS UI (Data Protection)."
        else
            report "${key}" ok "replica ${ds}" "${ds} has a snapshot from the last 30 hours."
        fi
    else
        report "${key}" bad "replica ${ds}" "zfs list on ${ds} failed or returned no snapshot. The dataset may be missing; check the replication task."
    fi
done

stored="${STATE_DIR}/drive-last-success"
[ -f "${STATE_DIR}/first-run" ] || echo "${now}" >"${STATE_DIR}/first-run"
if job="$(midclt call cloudsync.query '[["id","=",1]]' '{"select":["id","job"]}' 2>/dev/null)"; then
    finished="$(jq -r '.[0].job // {} | select(.state == "SUCCESS" and .method == "cloudsync.sync"
        and ((.arguments[1].dry_run // false) != true)) | .time_finished["$date"] // empty' <<<"${job}" 2>/dev/null || true)"
    [ -n "${finished}" ] && echo $((finished / 1000)) >"${stored}"
    if [ -s "${stored}" ]; then
        since="$(cat "${stored}")"
    else
        since="$(cat "${STATE_DIR}/first-run")"
    fi
    if [ $((now - since)) -gt "${LIMIT}" ]; then
        report drive bad "Google Drive sync" "The Drive sync (cloud sync task 1, mpara-tank-lan/minio) has no recorded success in 30 hours. Check the task in the TrueNAS UI (Data Protection > Cloud Sync)."
    else
        report drive ok "Google Drive sync" "The Drive sync succeeded in the last 30 hours."
    fi
else
    report drive bad "Google Drive sync" "midclt cloudsync.query failed, so the Drive sync could not be checked."
fi
exit "${failing}"
