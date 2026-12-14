#!/usr/bin/env bash
# Spectract'i tek komutla kurar ve calistirir. Sadece Docker Desktop ve Git gerekir (Python / Node.js gerekmez).
#
# Link ile (macOS / Linux terminali, Windows'ta Git Bash):
#   curl -fsSL https://raw.githubusercontent.com/kahlery/spectract/main/run.sh | bash
#   ... | bash -s stop      (ayni klasorde: stop / logs / reset)
#
# Repo icinden:
#   bash run.sh          kur + baslat, tarayicida acar (http://localhost:8000)
#   bash run.sh stop     durdurur (veriler kalir)
#   bash run.sh logs     uygulama loglarini izler
#   bash run.sh reset    durdurur ve tum verileri siler
#
# Bu dosya tek basina indirildiyse repoyu yanina klonlar. Port: PORT=8001 bash run.sh
set -euo pipefail

REPO_URL="${SPECTRACT_REPO:-https://github.com/kahlery/spectract.git}"
PORT="${PORT:-8000}"
export PORT
URL="http://localhost:$PORT"

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mHata:\033[0m %s\n' "$*" >&2; exit 1; }

case "$(uname -s)" in
  Darwin) OS=mac ;;
  MINGW*|MSYS*|CYGWIN*) OS=windows ;;
  *) OS=linux ;;
esac

# --------------------------------------------------------------------------- 1. repo
# "curl ... | bash" ile calistirildiginda dosya yolu yoktur: o zaman bulunulan klasor kullanilir
SRC="${BASH_SOURCE[0]:-}"
if [[ -n "$SRC" && -f "$SRC" ]]; then HERE="$(cd "$(dirname "$SRC")" && pwd)"; else HERE="$(pwd)"; fi
if [[ -f "$HERE/docker-compose.yml" && -f "$HERE/Dockerfile" ]]; then
  ROOT="$HERE"
else
  command -v git >/dev/null || die "Git gerekli: https://git-scm.com/downloads"
  ROOT="$HERE/spectract"
  if [[ -d "$ROOT/.git" ]]; then
    say "Repo guncelleniyor ($ROOT)..."
    git -C "$ROOT" pull --ff-only || say "git pull yapilamadi, mevcut surumle devam ediliyor."
  else
    say "Repo klonlaniyor: $REPO_URL"
    # Windows'ta satir sonlari LF kalsin (aksi halde shell dosyalari bozulur)
    git clone -c core.autocrlf=false "$REPO_URL" "$ROOT"
  fi
fi
cd "$ROOT"

# --------------------------------------------------------------------------- 2. docker
command -v docker >/dev/null || die "Docker bulunamadi. Docker Desktop'i kurun: https://www.docker.com/products/docker-desktop/"

if docker compose version >/dev/null 2>&1; then
  dc() { docker compose "$@"; }
elif command -v docker-compose >/dev/null; then
  dc() { docker-compose "$@"; }
else
  die "Docker Compose bulunamadi. Docker Desktop'i guncelleyin."
fi

case "${1:-up}" in
  stop)  dc down; say "Durduruldu."; exit 0 ;;
  logs)  dc logs -f app; exit 0 ;;
  reset) dc down -v; say "Durduruldu ve veriler silindi."; exit 0 ;;
  up|start) ;;
  *) die "Bilinmeyen komut: $1 (kullanim: bash run.sh [stop|logs|reset])" ;;
esac

if ! docker info >/dev/null 2>&1; then
  say "Docker calismiyor, Docker Desktop baslatiliyor..."
  case "$OS" in
    mac) open -a Docker || true ;;
    windows)
      for exe in "/c/Program Files/Docker/Docker/Docker Desktop.exe" "$PROGRAMFILES/Docker/Docker/Docker Desktop.exe"; do
        [[ -f "$exe" ]] && { "$exe" >/dev/null 2>&1 & break; }
      done ;;
    linux) (systemctl --user start docker-desktop || sudo systemctl start docker) >/dev/null 2>&1 || true ;;
  esac
  for _ in $(seq 1 90); do docker info >/dev/null 2>&1 && break; sleep 2; done
  docker info >/dev/null 2>&1 || die "Docker baslamadi. Docker Desktop'i elle acip tekrar deneyin."
fi

# --------------------------------------------------------------------------- 3. ayarlar
if [[ ! -f .env ]]; then
  say ".env yok: LLM olmadan calisacak (deterministik kontroller). LLM icin .env.example'i .env olarak kopyalayip anahtar girin."
fi

# --------------------------------------------------------------------------- 4. derle + baslat
say "Derleniyor ve baslatiliyor (ilk sefer ~3-5 dakika)..."
dc up --build -d

say "Uygulamanin hazir olmasi bekleniyor..."
for _ in $(seq 1 120); do
  curl -sf "$URL/api/health" >/dev/null 2>&1 && break
  sleep 2
done
curl -sf "$URL/api/health" >/dev/null 2>&1 || die "Uygulama acilmadi. Loglar icin: bash run.sh logs"

echo
say "Spectract hazir: $URL"
echo "    Durdurmak:   bash run.sh stop"
echo "    Loglar:      bash run.sh logs"
echo "    Sifirlamak:  bash run.sh reset"

if [[ -z "${NO_OPEN:-}" ]]; then
  case "$OS" in
    mac) open "$URL" ;;
    windows) cmd.exe //c start "" "$URL" ;;
    linux) command -v xdg-open >/dev/null && xdg-open "$URL" >/dev/null 2>&1 ;;
  esac || true
fi
