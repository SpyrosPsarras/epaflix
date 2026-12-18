# qBittorrent

## Finished torrents

The owner's rule, set on 2026-12-13: "If files are not needed by any application and if seeding is done, I don't want to keep the media files anymore."

Seeding is done at ratio 5 or 90 days (129600 minutes), whichever comes first. Each category's own app or qBittorrent's native share limits apply it; there is no custom cleanup job. These settings are live in each app, not in Git.

| Category | What removes it |
| --- | --- |
| `holyarrs` | HolyArrs downloader `after_seeding` removes new downloads with their files (see `../holyarrs/README.md`). The qBittorrent category limit only stops torrents, because a removal outside HolyArrs could make it grab the title again. A torrent that finished before 2026-12-13 stops at the limit and stays until it is removed through HolyArrs (`POST /api/v1/downloaders/1/items/{hash}/remove`, which searches nothing again). |
| `music` | Category limit with action "Remove torrent and its files". Lidarr's `Remove Completed` is also on. |
| `tv-sonarr`, `radarr`, `animes`, `holyarrs-trial` | Category limit with action "Remove torrent and its files". Their apps are retired. |
| any other category | The global limit (same values) stops the torrent. |

Removing a torrent with its files deletes only its download links. A file an app imported is a hardlink in the library and stays. A download no app imported is deleted completely, which the rule intends. The removal is immediate: it does not go through Lidarr's recycle bin or HolyArrs's holding folder. Two torrents that share one download path (a cross-seed) would lose their shared files when the first one reaches its limit; on 2026-12-13 no path was shared. Give a cross-seed its own hardlinked copy, or put both torrents in a category whose action only stops.

The limits are safe for hit-and-run because ratio 5 is above every ratio rule and 90 days is above every seed-time rule in `tracker-rules.json`. A private tracker missing from that file falls back to `default_private`, a 1440-hour seed time that ratio 5 can reach first. Add every new private tracker to `tracker-rules.json` when it is added to Prowlarr. The public indexers in Prowlarr carry the same seed goals (ratio 5, 129600 minutes), and Prowlarr syncs them to the apps.

Per-torrent share limits override the category limits, so torrents keep their limits at `Default`. Cleanuparr had set a per-torrent Stop at 131040 minutes on 469 torrents; those were reset to `Default` on 2026-12-13. The previous values are in `/media/backups/qbittorrent-share-limits-2026-12-13/backup.json` on the `servarr-media` share.

## Queue limits

Seeding torrents are never queued: `max_active_torrents` and `max_active_uploads` are -1 (unlimited), and `max_active_downloads` is 3. These are live in qBittorrent (`Session\MaxActiveTorrents` and `Session\MaxActiveUploads` in `qBittorrent.conf`), not in Git. A queued private torrent does not seed, so it can miss its hit-and-run rule. `max_active_torrents` counts slow and stalled torrents too, even with "Do not count slow torrents" on. The old limit of 600 started queueing when the 601st torrent was added on 2026-12-16. On 2026-12-18 there were 646 torrents, 600 active and 46 private ones queued, and `TorrentPrivateStoppedEarly` fired until the limit was set to -1.
