#!/usr/bin/env bash
# Hourly on TrueNAS: Discord alert when a replica dataset or a Google Drive cloud sync goes stale.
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

# Cloud sync tasks to Google Drive: 1 minio buckets, 2 immich photos, 4 PBS offsite store.
TASKS=(1 2 4)
declare -A WHAT=([1]="mpara-tank-lan/minio" [2]="pithari/immich" [4]="mpara-tank-lan/pbs-offsite")
FIRST_UPLOAD_LIMIT=$((96 * 3600))
if all="$(midclt call cloudsync.query '[["id","in",[1,2,4]]]' '{"select":["id","job"]}' 2>/dev/null)"; then
    for id in "${TASKS[@]}"; do
        suffix=""
        [ "${id}" = 1 ] || suffix="-${id}"
        key="drive${suffix}" what="Google Drive sync${suffix:+ (task ${id})}"
        stored="${STATE_DIR}/drive${suffix}-last-success" first="${STATE_DIR}/${suffix:+drive${suffix}-}first-run"
        [ -f "${first}" ] || echo "${now}" >"${first}"
        job="$(jq -c --argjson id "${id}" '[.[] | select(.id == $id)]' <<<"${all}" 2>/dev/null || echo '[]')"
        if [ "$(jq length <<<"${job}")" = 0 ]; then
            report "${key}" bad "${what}" "Cloud sync task ${id} (${WHAT[${id}]}) does not exist. Check Data Protection > Cloud Sync in the TrueNAS UI."
            continue
        fi
        finished="$(jq -r '.[0].job // {} | select(.state == "SUCCESS" and .method == "cloudsync.sync"
            and ((.arguments[1].dry_run // false) != true)) | .time_finished["$date"] // empty' <<<"${job}" 2>/dev/null || true)"
        [ -n "${finished}" ] && echo $((finished / 1000)) >"${stored}"
        limit="${LIMIT}"
        if [ -s "${stored}" ]; then
            since="$(cat "${stored}")"
        else
            since="$(cat "${first}")"
            [ "$(jq -r '.[0].job.state // empty' <<<"${job}")" = RUNNING ] && limit="${FIRST_UPLOAD_LIMIT}"
        fi
        if [ $((now - since)) -gt "${limit}" ]; then
            report "${key}" bad "${what}" "The Drive sync (cloud sync task ${id}, ${WHAT[${id}]}) has no recorded success in $((limit / 3600)) hours. Check the task in the TrueNAS UI (Data Protection > Cloud Sync)."
        else
            report "${key}" ok "${what}" "The Drive sync of ${WHAT[${id}]} succeeded in the last $((limit / 3600)) hours."
        fi
    done
else
    report drive bad "Google Drive sync" "midclt cloudsync.query failed, so the Drive syncs could not be checked."
fi
exit "${failing}"
