#!/usr/bin/env bash
# Deploy one release on the Linux server. Normally invoked over SSH by the Jenkins pipeline, after Jenkins has uploaded
# the release directory ($DISCOM_HOME/releases/<tag>/ — `git archive` of the commit being deployed).
#
#   bash deploy.sh --tag <tag> [--mode pull|build] [--skip-backup] [--timeout 900]
#
#   --mode pull   (default) images <IMAGE_PREFIX>/<service>:<tag> are pulled from the registry Jenkins pushed them to
#   --mode build  images are built on this server from the uploaded source (no registry needed)
#
# Steps: lock -> backup -> switch `current` symlink -> pull/build -> `up -d --wait` (all health checks) -> smoke test.
# ANY failure rolls back to the previous release (images + containers) and exits non-zero, so Jenkins turns red.
# Database note: the main image runs `alembic upgrade head` on start. Migrations are forward-only: a rollback restarts the
# previous images against the already-migrated database. Restore the pre-deploy dump (backup.sh) if a migration must be undone.
set -Eeuo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

TAG=""; MODE="pull"; SKIP_BACKUP=0; TIMEOUT=900
while [[ $# -gt 0 ]]; do
  case "$1" in
    --tag) TAG="$2"; shift 2 ;;
    --mode) MODE="$2"; shift 2 ;;
    --skip-backup) SKIP_BACKUP=1; shift ;;
    --timeout) TIMEOUT="$2"; shift 2 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done
[[ "$TAG" =~ ^[A-Za-z0-9._-]+$ ]] || die "--tag is required and may only contain letters, digits, . _ -"
[[ "$MODE" == "pull" || "$MODE" == "build" ]] || die "--mode must be pull or build"
[[ -f "$RELEASES/$TAG/docker-compose.yml" ]] || die "release $TAG not found at $RELEASES/$TAG (did the upload step run?)"
[[ -f "$ENV_FILE" ]] || die "missing $ENV_FILE — run deploy/linux/generate-env.sh once on this server"
require_tools

# one deploy at a time
mkdir -p "$DISCOM_HOME"; exec 9>"$DISCOM_HOME/.deploy.lock"
flock -n 9 || die "another deploy/rollback is already running"

PREV="$(state_get current_tag)"
log "deploying release '$TAG' (mode: $MODE); previous release: '${PREV:-none}'"

rollback() {
  if [[ -z "$PREV" || ! -d "$RELEASES/$PREV" ]]; then
    log "no previous release to roll back to — leaving the failed release in place for inspection (docker compose -p $PROJECT logs)"
    return 1
  fi
  log "ROLLING BACK to '$PREV'"
  ACTIVE_TAG="$PREV"; link_release "$PREV"
  if dc up -d --remove-orphans --wait --wait-timeout "$TIMEOUT"; then
    log "rollback complete: '$PREV' is serving again"
    state_set current_tag "$PREV"
  else
    log "ROLLBACK FAILED — manual intervention needed (docker compose -p $PROJECT ps / logs)"
    return 1
  fi
}
fail() { log "FAILED: $*"; rollback || true; exit 1; }

# 1. backup (skipped automatically on the very first deploy: no postgres yet)
if [[ "$SKIP_BACKUP" -eq 0 && -n "$PREV" ]]; then
  ACTIVE_TAG="$PREV" bash "$SCRIPT_DIR/backup.sh" || fail "pre-deploy backup failed (re-run with --skip-backup only if you accept the risk)"
fi

# 2. activate the new release directory, then fetch images
ACTIVE_TAG="$TAG"; link_release "$TAG"
if [[ "$MODE" == "pull" ]]; then
  dc pull --quiet || fail "could not pull images tagged $TAG (was the registry push stage successful? is 'docker login' done on this server?)"
else
  dc build --pull || fail "image build failed on the server"
fi

# 3. (re)create containers and wait for EVERY health check (postgres, mosquitto, both backends, both UIs)
dc up -d --remove-orphans --wait --wait-timeout "$TIMEOUT" || fail "the stack did not become healthy within ${TIMEOUT}s"

# 4. functional smoke test (sync, telemetry, UI proxies, outbound publish round trip)
log "running the smoke test"
run_smoke || fail "post-deploy smoke test failed"

# 5. success: remember it, tidy up
state_set previous_tag "${PREV:-}"
state_set current_tag "$TAG"
state_set deployed_at "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
ls -1dt "$RELEASES"/*/ 2>/dev/null | tail -n +6 | while read -r d; do
  d="${d%/}"; b="$(basename "$d")"
  [[ "$b" == "$TAG" || "$b" == "$PREV" ]] || { log "removing old release $b"; rm -rf -- "$d"; }
done || true   # housekeeping must never turn a successful deploy red
docker image prune -af --filter "until=720h" >/dev/null 2>&1 || true
log "DEPLOY OK: release '$TAG' is live"
