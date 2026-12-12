#!/usr/bin/env bash
# Manual rollback to the previous release (or to a named one). Does NOT touch the database — see the note in deploy.sh.
#
#   bash rollback.sh                 # previous release recorded by the last successful deploy
#   bash rollback.sh --tag <tag>     # any release directory still present under /opt/discom/releases
set -Eeuo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

TARGET=""; TIMEOUT=900
while [[ $# -gt 0 ]]; do
  case "$1" in
    --tag) TARGET="$2"; shift 2 ;;
    --timeout) TIMEOUT="$2"; shift 2 ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done
require_tools
[[ -f "$ENV_FILE" ]] || die "missing $ENV_FILE"
mkdir -p "$DISCOM_HOME"; exec 9>"$DISCOM_HOME/.deploy.lock"
flock -n 9 || die "another deploy/rollback is already running"

CUR="$(state_get current_tag)"
TARGET="${TARGET:-$(state_get previous_tag)}"
[[ -n "$TARGET" ]] || die "no previous release recorded and no --tag given. Available: $(ls -1 "$RELEASES" 2>/dev/null | tr '\n' ' ')"
[[ "$TARGET" =~ ^[A-Za-z0-9._-]+$ ]] || die "invalid tag"
[[ -f "$RELEASES/$TARGET/docker-compose.yml" ]] || die "release $TARGET not found (available: $(ls -1 "$RELEASES" 2>/dev/null | tr '\n' ' '))"

log "rolling back from '${CUR:-?}' to '$TARGET'"
ACTIVE_TAG="$TARGET"; link_release "$TARGET"
dc up -d --remove-orphans --wait --wait-timeout "$TIMEOUT" || die "stack did not become healthy on '$TARGET' — inspect: docker compose -p $PROJECT logs --tail=200"
SMOKE_QUICK=1 run_smoke || die "smoke test failed on '$TARGET'"
state_set previous_tag "${CUR:-}"
state_set current_tag "$TARGET"
state_set deployed_at "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
log "ROLLBACK OK: '$TARGET' is live"
