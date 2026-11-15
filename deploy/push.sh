#!/usr/bin/env bash
# Run ON YOUR MACHINE: copies the project to the server and (re)starts it there.
#   ./deploy/push.sh user@server [domain]
# Needs SSH access to the server (key-based login recommended) and Docker on the server.
set -euo pipefail
[[ $# -ge 1 ]] || { echo "usage: $0 user@server [domain]" >&2; exit 1; }
HOST="$1"; DOMAIN="${2:-}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REMOTE_DIR="${REMOTE_DIR:-spectract}"

rsync -az --delete \
  --exclude '.git' --exclude 'node_modules' --exclude '.venv' --exclude '__pycache__' --exclude '*.egg-info' \
  --exclude 'frontend/dist' --exclude 'dataset/generated' --exclude '.spectract-cache' --exclude '.spectract-data' \
  --exclude '/.env' --exclude 'deploy/.env' --exclude '*.db' \
  "$ROOT/" "$HOST:$REMOTE_DIR/"
ssh "$HOST" "cd $REMOTE_DIR && ./deploy/setup.sh $DOMAIN"
