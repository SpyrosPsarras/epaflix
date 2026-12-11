# HolyArrs

HolyArrs 1.3.27 replaces Sonarr, Radarr, Bazarr, Seerr, Cleanuparr, Unpackerr, Rangarr, Jellysweep and bazarr-autotranslate, for a trial of at least a week from 2026-12-06. Those apps are scaled to 0 with their volumes and databases kept, so reverting the adoption PR brings them back. Prowlarr, Lidarr, Soularr, Digarr, Lingarr, qBittorrent and Jellyfin keep running.

## Access

`https://seerr.epaflix.com` routes to HolyArrs (`_shared/ingress/public-routes.yaml`), so Seerr's users keep their address. They sign in with Authentik through the OAuth2 provider and application `holyarrs` in `07.authentik-deployment/authentik-iac-blueprint.enc.yaml`, which admits `Servarr users` and `authentik Admins`. Joining is on: a new person in those groups gets a member account, and `authentik Admins` get the admin role. The local owner `owner` has its password in the vault and in `_shared/secrets/holyarrs.enc.yaml`.

HolyArrs matches a returning person by the Authentik user UUID (`sub_mode: user_uuid`), never by email. All 9 imported Seerr people and the owner were linked to their UUIDs before the cutover, so they land in their imported accounts with their requests. Keep `sub_mode` at `user_uuid`, or those links stop matching.

## State

`holyarrs-config-pithari` names by `volumeName` the iSCSI volume the import was staged on (`Retain`). Before the first sync that volume must be free: the staging claim deleted and the volume's `claimRef` pointed at `servarr/holyarrs-config-pithari`, or the claim stays Pending. A revert prunes the claim but keeps the volume, so re-applying needs the same `claimRef` step. It holds the SQLite databases and the master key `/config/holyarrs.key`, which opens the stored passwords and keys and is not in backups. HolyArrs mounts `servarr-media` at `/media`, the same single mount Sonarr used, so imports hardlink. Copies across separate mounts hung on the TrueNAS NFS 4.2 export during the trial.

## Safety settings

- Remove failed downloads is off and nothing is removed after seeding, because HolyArrs removes a failed torrent with no private-tracker check. Torrents stay in qBittorrent category `holyarrs` until someone removes them.
- The qBittorrent Downloader only sees its own category (`own_only`), with every per-type category set to `holyarrs` so it never adopts the old apps' categories.
- `HOLYARRS_TRACKER_CHECK=off`: the seeder check would scrape trackers from the home address, outside qBittorrent's VPN.
- Every Jellyfin notification ends in a full library refresh.

## Prowlarr

Prowlarr syncs indexers to three HolyArrs apps, set in Prowlarr's UI: `HolyArrs Movies` and `HolyArrs TV shows` are untagged, and `HolyArrs Music` carries the `music` tag, as the old Lidarr app does. Prowlarr skips an indexer whose categories do not overlap the app's sync categories, and the `prowlarr-appsync-drift` check cannot see categories. An untagged music app made the check fail from 2026-12-06 on AvistaZ, which offers only movie and TV categories. Tag a new indexer `music` only if it carries audio categories.

## What is paused

These CronJobs are suspended because they call Sonarr, Radarr, Cleanuparr or Jellysweep: `configarr`, `blind-queue-check`, `cleanuparr-policy`, `cleanuparr-queuecleaner-health`, `lingarr-arr-key-drift-check`, `orphan-census`, `seadexarr`, `seadexarr-import`, `sonarr-alias-search`, `sonarr-regrab-census`, `first-dates-star-download` and `jellysweep-order-executor`. The Down alerts of the scaled apps stay quiet while their Deployment asks for 0 replicas, and the Rangarr log alerts are removed. The Discord media agent and the Tdarr notify proxy use HolyArrs's own API with the owner key, and Overlook no longer reads Sonarr, Radarr or Seerr. Lingarr syncs its library from HolyArrs's `/sonarr` and `/radarr` compatibility API, with HolyArrs's per-side keys kept only in Lingarr's encrypted settings. HolyArrs itself uses Lingarr through its translation API.

The star.gr and MEGA downloaders in `maintenance/star-gr-download-cronjob.yaml` call HolyArrs. They read episodes from `/api/v1/titles/{id}/episodes` and ask for `/api/v1/titles/{id}/rescan` with the owner key from the `holyarrs` Secret. `gntm-star-download` and `camping-megatv-download` run. `first-dates-star-download` stays suspended: HolyArrs takes episodes from TMDB, which lists none after S05E09, so the job cannot match the files S05E10 to S05E17 to their air dates.

## Rollback

Revert the adoption PR and the PR that moved the star.gr and MEGA downloaders to HolyArrs. The old apps start with their data, Seerr gets its route back, and the CronJobs resume. HolyArrs' grabs since the cutover stay in qBittorrent category `holyarrs`.
