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
#   bash run.sh key      OpenRouter API anahtarini girer / degistirir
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
  up|start|key) ;;
  *) die "Bilinmeyen komut: $1 (kullanim: bash run.sh [stop|logs|reset|key])" ;;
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
# "curl ... | bash" ile stdin script'in kendisidir; sorulari klavyeden (/dev/tty) okuyoruz.
ask() {  # ask "soru" varsayilan -> REPLY
  local q="$1" def="${2:-}"
  REPLY="$def"
  if [[ -n "${NONINTERACTIVE:-}" ]] || ! { : </dev/tty; } 2>/dev/null; then return 0; fi
  printf '\033[1;33m?\033[0m %s ' "$q" >/dev/tty
  read -r REPLY </dev/tty || REPLY="$def"
  REPLY="${REPLY:-$def}"
}

current_key() { sed -n 's/^OPENROUTER_API_KEY=\(sk-or-[^[:space:]]*\).*/\1/p' .env 2>/dev/null | grep -v '\.\.\.' | head -1; }

set_key() {
  echo
  echo "  Yapay zeka kontrolleri icin ucretsiz bir OpenRouter anahtari gerekir (kredi karti istemez):"
  echo "    1. https://openrouter.ai adresinde Sign in (Google hesabi yeterli)"
  echo "    2. https://openrouter.ai/settings/keys  ->  'Create API Key'"
  echo "    3. 'sk-or-' ile baslayan anahtari kopyalayip asagiya yapistirin"
  echo "  Bos birakip Enter'a basarsaniz yapay zeka olmadan calisir (odev icin anahtar gerekir)."
  echo
  local key=""
  while :; do
    ask "OpenRouter API anahtari:" ""
    key="$(printf '%s' "$REPLY" | tr -d '[:space:]')"
    [[ -z "$key" ]] && break
    if [[ "$key" != sk-or-* ]]; then
      echo "  Bu bir OpenRouter anahtari gibi gorunmuyor ('sk-or-' ile baslamali). Tekrar deneyin."
      continue
    fi
    if curl -sf -H "Authorization: Bearer $key" https://openrouter.ai/api/v1/key >/dev/null 2>&1; then
      say "Anahtar gecerli."
      break
    fi
    echo "  OpenRouter bu anahtari kabul etmedi (yanlis kopyalanmis olabilir)."
    ask "Yine de kullanilsin mi? [e/H]" "h"
    [[ "$REPLY" == [eEyY]* ]] && break
  done
  [[ -z "$key" ]] && { say "Anahtar girilmedi: yapay zeka kontrolleri kapali. Sonra eklemek icin: bash run.sh key"; return 0; }
  # .env'deki eski LLM satirlarini cikar, yenilerini ekle (diger ayarlar kalir)
  touch .env
  grep -vE '^(SPECTRACT_LLM_PROVIDER|OPENROUTER_API_KEY)=' .env > .env.tmp || true
  { cat .env.tmp; echo "SPECTRACT_LLM_PROVIDER=openrouter"; echo "OPENROUTER_API_KEY=$key"; } > .env
  rm -f .env.tmp
  chmod 600 .env 2>/dev/null || true
  say "Anahtar .env dosyasina kaydedildi."
}

if [[ "${1:-}" == "key" ]]; then
  set_key
  say "Uygulama yeni anahtarla yeniden baslatiliyor..."
elif [[ -z "$(current_key)" ]]; then
  set_key
else
  k="$(current_key)"
  echo
  ask "Kayitli OpenRouter anahtari bulundu (${k:0:9}...${k: -4}). Bu anahtar kullanilsin mi? [E/h]" "e"
  if [[ "$REPLY" == [hHnN]* ]]; then
    set_key
  else
    say "Kayitli anahtar kullaniliyor."
  fi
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
echo
echo "    Giris:       ilk acilista 'Sign up' ile hesap acin (sadece bu bilgisayarda tutulur;"
echo "                 ilk acilan hesap admin olur) ya da kullanici 'demo', sifre 'demo' ile girin."
if [[ -n "$(current_key)" ]]; then
  echo "    Yapay zeka:  acik (OpenRouter, ucretsiz model)"
else
  echo "    Yapay zeka:  KAPALI - acmak icin: bash run.sh key"
fi
echo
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
