#!/usr/bin/env bash
# Run ON THE SERVER, in the project folder:   ./deploy/setup.sh [domain]
#   ./deploy/setup.sh spectract.example.com   -> HTTPS on that domain (its DNS A record must point to this server)
#   ./deploy/setup.sh                         -> HTTP on the server's IP, for a first test
# First run generates deploy/.env with the access token and secrets; later runs keep it and just update.
set -euo pipefail
cd "$(dirname "$0")"

command -v docker >/dev/null || { echo "Docker is not installed: https://docs.docker.com/engine/install/" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "The docker compose plugin is missing." >&2; exit 1; }

rand() { head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 40; }

if [[ ! -f .env ]]; then
  umask 077
  cat > .env <<ENV
SPECTRACT_DOMAIN=${1:-:80}
SPECTRACT_ACCESS_TOKEN=$(rand)
SPECTRACT_SECRET_KEY=$(rand)
POSTGRES_PASSWORD=$(rand)
SPECTRACT_GITHUB_POLL_SECONDS=300
ENV
  echo "Created deploy/.env with new secrets."
elif [[ -n "${1:-}" ]]; then
  sed -i.bak "s|^SPECTRACT_DOMAIN=.*|SPECTRACT_DOMAIN=$1|" .env && rm -f .env.bak
fi

docker compose -f docker-compose.prod.yml --env-file .env up -d --build
docker image prune -f >/dev/null

DOMAIN="$(grep '^SPECTRACT_DOMAIN=' .env | cut -d= -f2)"
TOKEN="$(grep '^SPECTRACT_ACCESS_TOKEN=' .env | cut -d= -f2)"
if [[ "$DOMAIN" == ":80" ]]; then URL="http://$(hostname -I 2>/dev/null | awk '{print $1}')"; else URL="https://$DOMAIN"; fi
echo
echo "Spectract is starting: $URL"
echo "Access token (the UI asks for it once): $TOKEN"
echo "Logs: docker compose -f deploy/docker-compose.prod.yml logs -f app"
