#!/usr/bin/env bash
# Logical backup of both databases (pg_dump custom format) from the RUNNING postgres container.
#
#   bash backup.sh            # called automatically by deploy.sh before every release
# Keeps BACKUP_RETENTION_DAYS (default 14) of dumps in /opt/discom/backups. Restore (see docs/JENKINS_DEPLOYMENT.md §7):
#   docker compose -p discom --env-file /opt/discom/shared/.env -f /opt/discom/current/docker-compose.yml exec -T postgres \
#       pg_restore -U postgres -d discom_main --clean --if-exists < /opt/discom/backups/discom_main_<stamp>.dump
set -Eeuo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

[[ -L "$CURRENT" || -d "$CURRENT" ]] || { log "no active release — nothing to back up"; exit 0; }
ACTIVE_TAG="${ACTIVE_TAG:-$(state_get current_tag)}"
CID="$(dc ps -q postgres 2>/dev/null || true)"
[[ -n "$CID" ]] || { log "postgres container is not running — nothing to back up"; exit 0; }

PGUSER="$(env_get POSTGRES_USER postgres)"
PGPASS="$(env_get POSTGRES_PASSWORD '')"
RETENTION="${BACKUP_RETENTION_DAYS:-14}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUPS"; chmod 700 "$BACKUPS"; umask 077

for key in MAIN_DB_NAME SIM_DB_NAME; do
  db="$(env_get "$key" "")"; [[ -n "$db" ]] || db="$([[ $key == MAIN_DB_NAME ]] && echo discom_main || echo discom_sim)"
  out="$BACKUPS/${db}_${STAMP}.dump"
  log "dumping $db -> $out"
  if ! docker exec -e PGPASSWORD="$PGPASS" "$CID" pg_dump -U "$PGUSER" -Fc "$db" >"$out"; then
    rm -f "$out"; die "pg_dump of $db failed"
  fi
  [[ -s "$out" ]] || { rm -f "$out"; die "backup of $db is empty"; }
  log "ok: $(du -h "$out" | cut -f1)"
done

find "$BACKUPS" -maxdepth 1 -name '*.dump' -mtime "+$RETENTION" -print -delete | sed 's/^/[backup] pruned /' || true
