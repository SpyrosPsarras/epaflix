#!/bin/sh
# Gives the home appliances no DNS answers at all, so they cannot reach their vendor clouds.
# Home Assistant controls them over the LAN by IP and needs no DNS for it.
# Run on the Pi-hole CT as root: sh appliances-offline.sh [on|off]
set -eu

DB=/etc/pihole/gravity.db
GROUP=appliances-offline
RULE_COMMENT="$GROUP: refuse every lookup"
IPS="'192.168.10.204', '192.168.10.219', '192.168.10.210', '192.168.10.221'"

case "${1:-on}" in
on)
  pihole-FTL sqlite3 "$DB" <<SQL
.bail on
BEGIN;
CREATE TEMP TABLE guard (ok INTEGER CHECK (ok = 1));
-- another '.*' deny rule exists that this script does not own
INSERT INTO guard SELECT COUNT(*) = 0 FROM domainlist WHERE type = 3 AND domain = '.*' AND comment IS NOT '$RULE_COMMENT';
INSERT OR IGNORE INTO "group" (enabled, name, description)
  VALUES (1, '$GROUP', 'Home appliances controlled locally by Home Assistant: every lookup refused');
UPDATE "group" SET enabled = 1 WHERE name = '$GROUP';
INSERT OR IGNORE INTO domainlist (type, domain, enabled, comment) VALUES (3, '.*', 1, '$RULE_COMMENT');
UPDATE domainlist SET enabled = 1 WHERE type = 3 AND domain = '.*';
DELETE FROM domainlist_by_group WHERE domainlist_id = (SELECT id FROM domainlist WHERE type = 3 AND domain = '.*');
INSERT INTO domainlist_by_group (domainlist_id, group_id)
  SELECT d.id, g.id FROM domainlist d, "group" g WHERE d.type = 3 AND d.domain = '.*' AND g.name = '$GROUP';
INSERT OR IGNORE INTO client (ip, comment) VALUES
  ('192.168.10.204', 'samsung-dryer'),
  ('192.168.10.219', 'samsung-washer'),
  ('192.168.10.210', 'bosch-dishwasher'),
  ('192.168.10.221', 'samsung-ac');
-- only the appliance group, so no allowlist entry of another group can let a lookup through
DELETE FROM client_by_group WHERE client_id IN (SELECT id FROM client WHERE ip IN ($IPS));
INSERT INTO client_by_group (client_id, group_id)
  SELECT c.id, g.id FROM client c, "group" g WHERE c.ip IN ($IPS) AND g.name = '$GROUP';
-- the catch-all rule is linked exactly once, to the appliance group, which is not Default
INSERT INTO guard SELECT COUNT(*) = 1 AND MIN(b.group_id) = (SELECT id FROM "group" WHERE name = '$GROUP') AND MIN(b.group_id) <> 0
  FROM domainlist_by_group b JOIN domainlist d ON d.id = b.domainlist_id WHERE d.type = 3 AND d.domain = '.*';
-- the appliance group holds exactly the four appliances
INSERT INTO guard SELECT COUNT(*) = 4 AND SUM(c.ip IN ($IPS)) = 4
  FROM client_by_group b JOIN client c ON c.id = b.client_id WHERE b.group_id = (SELECT id FROM "group" WHERE name = '$GROUP');
-- no allowlist entry or allow list in the appliance group, since Pi-hole lets those win over the deny rule
INSERT INTO guard SELECT COUNT(*) = 0 FROM domainlist_by_group b JOIN domainlist d ON d.id = b.domainlist_id
  WHERE d.type IN (0, 2) AND d.enabled = 1 AND b.group_id = (SELECT id FROM "group" WHERE name = '$GROUP');
INSERT INTO guard SELECT COUNT(*) = 0 FROM adlist_by_group b JOIN adlist a ON a.id = b.adlist_id
  WHERE a.type = 1 AND a.enabled = 1 AND b.group_id = (SELECT id FROM "group" WHERE name = '$GROUP');
COMMIT;
SQL
  ;;
off)
  pihole-FTL sqlite3 "$DB" <<SQL
.bail on
BEGIN;
UPDATE "group" SET enabled = 0 WHERE name = '$GROUP';
INSERT OR IGNORE INTO client_by_group (client_id, group_id)
  SELECT b.client_id, 0 FROM client_by_group b JOIN "group" g ON g.id = b.group_id JOIN client c ON c.id = b.client_id
  WHERE g.name = '$GROUP' AND c.ip IN ($IPS);
COMMIT;
SQL
  ;;
*)
  echo "usage: $0 [on|off]" >&2
  exit 2
  ;;
esac

pihole reloadlists
echo "$GROUP is ${1:-on}"
