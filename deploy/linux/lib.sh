#!/usr/bin/env bash
# Shared helpers for the Linux deployment scripts (sourced, not executed).
#
# Server layout (override the root with DISCOM_HOME):
#   /opt/discom/releases/<tag>/   one directory per deployed release (uploaded by Jenkins: compose file, deploy/, source for build mode)
#   /opt/discom/current           symlink -> the active release
#   /opt/discom/shared/.env       runtime configuration + secrets (mode 600, NEVER in git; created by generate-env.sh)
#   /opt/discom/shared/deploy_state   current_tag= / previous_tag=
#   /opt/discom/backups/          pg_dump files (custom format)

DISCOM_HOME="${DISCOM_HOME:-/opt/discom}"
RELEASES="$DISCOM_HOME/releases"
SHARED="$DISCOM_HOME/shared"
CURRENT="$DISCOM_HOME/current"
BACKUPS="$DISCOM_HOME/backups"
ENV_FILE="$SHARED/.env"
STATE_FILE="$SHARED/deploy_state"
PROJECT="${COMPOSE_PROJECT:-discom}"

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }

require_tools() {
  command -v docker >/dev/null 2>&1 || die "docker is not installed or not on PATH"
  docker compose version >/dev/null 2>&1 || die "the docker compose v2 plugin is required (docker compose version failed)"
  docker info >/dev/null 2>&1 || die "cannot talk to the docker daemon (is this user in the 'docker' group?)"
}

# env_get KEY [DEFAULT]  — read a value from the shared .env WITHOUT sourcing it (no shell evaluation of secrets)
env_get() {
  local key="$1" def="${2:-}" line val
  [[ -f "$ENV_FILE" ]] || { printf '%s' "$def"; return; }
  line="$(grep -E "^[[:space:]]*${key}=" "$ENV_FILE" | tail -n 1 || true)"
  [[ -n "$line" ]] || { printf '%s' "$def"; return; }
  val="${line#*=}"; val="${val%%  #*}"; val="${val#"${val%%[![:space:]]*}"}"; val="${val%"${val##*[![:space:]]}"}"
  if [[ "${#val}" -ge 2 && ( ( "${val:0:1}" == "'" && "${val: -1}" == "'" ) || ( "${val:0:1}" == '"' && "${val: -1}" == '"' ) ) ]]; then val="${val:1:${#val}-2}"; fi
  printf '%s' "${val:-$def}"
}

state_get() { [[ -f "$STATE_FILE" ]] && grep -E "^$1=" "$STATE_FILE" | tail -n 1 | cut -d= -f2- || true; }
state_set() {
  local k="$1" v="$2" tmp
  mkdir -p "$SHARED"; touch "$STATE_FILE"; tmp="$(mktemp "$STATE_FILE.XXXXXX")"
  { grep -vE "^${k}=" "$STATE_FILE" || true; echo "${k}=${v}"; } >"$tmp" && mv "$tmp" "$STATE_FILE"
}

# dc ARGS...  — docker compose against the ACTIVE release ($CURRENT) with the shared env; $ACTIVE_TAG selects the image tag.
dc() {
  IMAGE_TAG="${ACTIVE_TAG:-$(state_get current_tag)}" \
    docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f "$CURRENT/docker-compose.yml" "$@"
}

link_release() { # atomically point $CURRENT at a release directory
  local tag="$1"
  [[ -d "$RELEASES/$tag" ]] || die "release $tag not found in $RELEASES"
  ln -sfn "$RELEASES/$tag" "$CURRENT.new" && mv -T "$CURRENT.new" "$CURRENT"
}

# run_smoke — post-deploy checks against THIS server's loopback ports (python3 if present, else a throw-away container)
run_smoke() {
  local mp sp mu su
  mp="$(env_get MAIN_API_PORT 8000)"; sp="$(env_get SIM_API_PORT 8001)"; mu="$(env_get MAIN_UI_PORT 3000)"; su="$(env_get SIM_UI_PORT 3001)"
  local args=(--main "http://127.0.0.1:$mp" --sim "http://127.0.0.1:$sp" --main-ui "http://127.0.0.1:$mu" --sim-ui "http://127.0.0.1:$su" --timeout "${SMOKE_TIMEOUT:-900}")
  [[ "${SMOKE_QUICK:-0}" == "1" ]] && args+=(--quick)
  if command -v python3 >/dev/null 2>&1; then
    python3 "$CURRENT/deploy/ci/smoke.py" --env-file "$ENV_FILE" "${args[@]}"
  else
    log "python3 not found — running the smoke test in a python:3.12-slim container"
    docker run --rm --network host -v "$CURRENT/deploy/ci/smoke.py:/smoke.py:ro" -v "$ENV_FILE:/smoke.env:ro" \
      python:3.12-slim python /smoke.py --env-file /smoke.env "${args[@]}"
  fi
}
