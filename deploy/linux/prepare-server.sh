#!/usr/bin/env bash
# One-time preparation of a Linux server for Jenkins-driven deployments (idempotent).
#
#   sudo bash prepare-server.sh [--owner deploy] [--home /opt/discom]
#
# Creates the directory layout, hands it to the deploy user, and checks the prerequisites.
# It does NOT install Docker (follow https://docs.docker.com/engine/install/ for your distribution) and does not
# touch the firewall — see docs/JENKINS_DEPLOYMENT.md §2 for the full server checklist.
set -Eeuo pipefail

OWNER="${SUDO_USER:-$(id -un)}"
HOME_DIR="${DISCOM_HOME:-/opt/discom}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --owner) OWNER="$2"; shift 2 ;;
    --home)  HOME_DIR="$2"; shift 2 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

say() { printf '[prepare] %s\n' "$*"; }
warn() { printf '[prepare] WARNING: %s\n' "$*" >&2; }

[[ "$(id -u)" -eq 0 ]] || { echo "run with sudo/root (it creates $HOME_DIR and sets ownership)" >&2; exit 1; }
id "$OWNER" >/dev/null 2>&1 || { echo "user '$OWNER' does not exist — create it first: sudo adduser --disabled-password --gecos '' $OWNER" >&2; exit 1; }

for d in releases shared backups; do mkdir -p "$HOME_DIR/$d"; done
chown -R "$OWNER":"$OWNER" "$HOME_DIR"
chmod 755 "$HOME_DIR"; chmod 700 "$HOME_DIR/shared" "$HOME_DIR/backups"
say "directories ready under $HOME_DIR (owner $OWNER)"

command -v docker >/dev/null 2>&1 && say "docker: $(docker --version)" || warn "docker is not installed"
docker compose version >/dev/null 2>&1 && say "compose: $(docker compose version --short 2>/dev/null)" || warn "docker compose v2 plugin missing (need >= 2.20 for 'up --wait')"
if id -nG "$OWNER" | tr ' ' '\n' | grep -qx docker; then say "$OWNER is in the docker group"; else warn "add the deploy user to the docker group:  sudo usermod -aG docker $OWNER   (then log in again)"; fi
command -v flock >/dev/null 2>&1 || warn "flock (util-linux) missing — deploys are serialised with it"
command -v python3 >/dev/null 2>&1 && say "python3: $(python3 --version)" || warn "python3 missing — the smoke test will run in a container instead (needs to pull python:3.12-slim)"

AVAIL_GB=$(df -BG --output=avail "$HOME_DIR" | tail -n1 | tr -dc '0-9')
[[ "${AVAIL_GB:-0}" -ge 20 ]] && say "free disk: ${AVAIL_GB} GB" || warn "only ${AVAIL_GB:-?} GB free on $HOME_DIR — images + 14-day history need roughly 20 GB or more"

cat <<EOF

Next steps (as $OWNER):
  1. bash deploy/linux/generate-env.sh --domain <your-domain> [--image-prefix registry.example.com/discom]
     (or copy the script to the server first — Jenkins uploads it with every release)
  2. Install the host nginx site from deploy/linux/nginx/discom.conf.example and get a TLS certificate.
  3. Add the Jenkins public SSH key to ~$OWNER/.ssh/authorized_keys.
  4. Run the Jenkins job (docs/JENKINS_DEPLOYMENT.md).
EOF
