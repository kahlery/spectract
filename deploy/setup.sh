#!/usr/bin/env bash
# Run ON THE SERVER, in the project folder:   ./deploy/setup.sh [domain]
#   ./deploy/setup.sh spectract.example.com   -> HTTPS on that domain (its DNS A record must point to this server)
#   ./deploy/setup.sh                         -> HTTP on the server's IP, for a first test
# Behind a reverse proxy that already owns ports 80/443 (no Caddy of our own):
#   SPECTRACT_PROXY=external SPECTRACT_BIND=172.18.0.1:8095 ./deploy/setup.sh spectract.example.com
# First run generates deploy/.env with the access token and secrets; later runs keep it and just update.
set -euo pipefail
cd "$(dirname "$0")"

command -v docker >/dev/null || { echo "Docker is not installed: https://docs.docker.com/engine/install/" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "The docker compose plugin is missing." >&2; exit 1; }

rand() { head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 40; }

FIRST_RUN=0
if [[ ! -f .env ]]; then
  FIRST_RUN=1
  umask 077
  cat > .env <<ENV
SPECTRACT_DOMAIN=${1:-:80}
SPECTRACT_ACCESS_TOKEN=$(rand)
SPECTRACT_SECRET_KEY=$(rand)
POSTGRES_PASSWORD=$(rand)
SPECTRACT_GITHUB_POLL_SECONDS=300
SPECTRACT_PROXY=${SPECTRACT_PROXY:-caddy}
SPECTRACT_BIND=${SPECTRACT_BIND:-127.0.0.1:8000}
ENV
  echo "Created deploy/.env with new secrets."
elif [[ -n "${1:-}" ]]; then
  sed -i.bak "s|^SPECTRACT_DOMAIN=.*|SPECTRACT_DOMAIN=$1|" .env && rm -f .env.bak
fi

PROXY="$(grep '^SPECTRACT_PROXY=' .env | cut -d= -f2)"
PROFILE_ARGS=()
[[ "${PROXY:-caddy}" == "caddy" ]] && PROFILE_ARGS=(--profile caddy)
docker compose -f docker-compose.prod.yml --env-file .env "${PROFILE_ARGS[@]}" up -d --build
docker image prune -f >/dev/null

DOMAIN="$(grep '^SPECTRACT_DOMAIN=' .env | cut -d= -f2)"
TOKEN="$(grep '^SPECTRACT_ACCESS_TOKEN=' .env | cut -d= -f2)"
if [[ "$DOMAIN" == ":80" ]]; then URL="http://$(hostname -I 2>/dev/null | awk '{print $1}')"; else URL="https://$DOMAIN"; fi
echo
echo "Spectract is starting: $URL"
if [[ "$FIRST_RUN" == 1 ]]; then
  echo "Invite code for creating accounts: $TOKEN"
  echo "Sign up first: the first account becomes the administrator."
else
  echo "Invite code: unchanged (SPECTRACT_ACCESS_TOKEN in deploy/.env on the server)"
fi
echo "Logs: docker compose -f deploy/docker-compose.prod.yml logs -f app"
if [[ "${PROXY:-caddy}" == "external" ]]; then
  echo "Behind an external proxy: point $DOMAIN at $(grep '^SPECTRACT_BIND=' .env | cut -d= -f2) in that proxy."
fi
