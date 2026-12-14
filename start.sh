#!/usr/bin/env bash
# Spectract'i tek komutla ayaga kaldirir.
#
#   ./start.sh           yerel: kurulum + veri seti + API (:8000) + arayuz (:5173), Ctrl+C ile hepsi durur
#   ./start.sh docker    Docker Compose: PostgreSQL/pgvector + Spectract (arayuz ve API ayni portta, :8000)
#
# Ortam degiskenleri: API_PORT (8000), UI_PORT (5173). LLM ayarlari .env dosyasinda (bkz. .env.example).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
API_PORT="${API_PORT:-8000}"
UI_PORT="${UI_PORT:-5173}"
LOG_DIR="$ROOT/.spectract-cache/logs"

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mHata:\033[0m %s\n' "$*" >&2; exit 1; }

# --------------------------------------------------------------------------- docker
if [[ "${1:-}" == "docker" ]]; then
  command -v docker >/dev/null || die "docker bulunamadi."
  docker info >/dev/null 2>&1 || die "Docker calismiyor. Docker Desktop'i baslatip tekrar deneyin."
  say "Docker Compose ile baslatiliyor (ilk sefer imajlar derlenir)..."
  cd "$ROOT"
  docker compose up --build -d
  say "API'nin hazir olmasi bekleniyor..."
  for _ in $(seq 1 90); do
    curl -sf "http://localhost:8000/api/health" >/dev/null && break
    sleep 2
  done
  curl -sf "http://localhost:8000/api/health" >/dev/null || die "Uygulama acilmadi: docker compose logs app"
  say "Hazir: http://localhost:8000   (API dokumani: /docs)"
  say "Durdurmak icin: docker compose down"
  exit 0
fi

# --------------------------------------------------------------------------- yerel
if [[ ! -f "$ROOT/.env" && -f "$ROOT/.env.example" ]]; then
  say ".env yok; LLM olmadan (sadece deterministik kontroller) calisilacak. Ornek: cp .env.example .env"
fi
command -v node >/dev/null || die "Node.js gerekli (https://nodejs.org)."
command -v curl >/dev/null || die "curl gerekli."
mkdir -p "$LOG_DIR"

# 1. Python ortami
VENV="$ROOT/backend/.venv"
if [[ ! -x "$VENV/bin/python" ]]; then
  say "Python ortami olusturuluyor..."
  if command -v uv >/dev/null; then
    uv venv -q "$VENV" --python 3.13 || uv venv -q "$VENV"
  else
    PY="$(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3)" \
      || die "Python 3.11+ gerekli."
    "$PY" -m venv "$VENV"
  fi
fi
# pyproject.toml degistiyse (ornegin git pull sonrasi yeni paketler) bagimliliklari yeniden kur
PY_STAMP="$VENV/.spectract-deps"
PY_HASH="$(shasum "$ROOT/backend/pyproject.toml" | cut -d' ' -f1)"
if ! "$VENV/bin/python" -c "import spectract, fastapi" 2>/dev/null || [[ "$(cat "$PY_STAMP" 2>/dev/null)" != "$PY_HASH" ]]; then
  say "Backend bagimliliklari kuruluyor..."
  if command -v uv >/dev/null; then
    uv pip install -q --python "$VENV/bin/python" -e "$ROOT/backend"
  else
    "$VENV/bin/pip" install -q -e "$ROOT/backend"
  fi
  echo "$PY_HASH" >"$PY_STAMP"
fi

# 2. Arayuz bagimliliklari
# package-lock.json degistiyse yeniden kur
NODE_STAMP="$ROOT/frontend/node_modules/.spectract-deps"
NODE_HASH="$(shasum "$ROOT/frontend/package-lock.json" 2>/dev/null | cut -d' ' -f1)"
if [[ ! -d "$ROOT/frontend/node_modules" || "$(cat "$NODE_STAMP" 2>/dev/null)" != "$NODE_HASH" ]]; then
  say "Arayuz bagimliliklari kuruluyor..."
  (cd "$ROOT/frontend" && npm install --silent)
  echo "$NODE_HASH" >"$NODE_STAMP"
fi

# 3. Kusur yerlestirilmis test seti
if [[ ! -d "$ROOT/dataset/generated" ]] || [[ -z "$(ls -A "$ROOT/dataset/generated" 2>/dev/null)" ]]; then
  say "Test seti olusturuluyor..."
  "$VENV/bin/python" "$ROOT/dataset/build_dataset.py" >/dev/null
fi

for port in "$API_PORT" "$UI_PORT"; do
  if lsof -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    die "Port $port kullanimda. Calisan eski bir oturumu kapatin ya da API_PORT/UI_PORT ile baska port secin."
  fi
done

# 4. Servisler
PIDS=()
cleanup() {
  trap - INT TERM EXIT
  say "Durduruluyor..."
  for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

say "API baslatiliyor (port $API_PORT)..."
# Yerel gelistirme: kendi modeliniz bu makinede / yerel agda olabilir (ozel adreslere izin; metadata adresleri yine kapali)
export SPECTRACT_ALLOW_PRIVATE_LLM_URLS="${SPECTRACT_ALLOW_PRIVATE_LLM_URLS:-true}"
(cd "$ROOT/backend" && exec "$VENV/bin/spectract" serve --host "${API_HOST:-127.0.0.1}" --port "$API_PORT") >"$LOG_DIR/api.log" 2>&1 &
PIDS+=($!)

say "Arayuz baslatiliyor (port $UI_PORT)..."
(cd "$ROOT/frontend" && SPECTRACT_API="http://localhost:$API_PORT" exec npx vite --port "$UI_PORT" --strictPort) \
  >"$LOG_DIR/ui.log" 2>&1 &
PIDS+=($!)

for _ in $(seq 1 60); do
  curl -sf "http://localhost:$API_PORT/api/health" >/dev/null && break
  sleep 1
done
curl -sf "http://localhost:$API_PORT/api/health" >/dev/null || die "API acilmadi, bkz. $LOG_DIR/api.log"

# 5. Demo verisini ice aktar (analizler arka planda calisir)
curl -sf -X POST "http://localhost:$API_PORT/api/dataset/import" >/dev/null || true

# 6. Degerlendirme sonucu yoksa arka planda uret ("Profiles & evaluation" sayfasi icin)
if [[ ! -f "$ROOT/eval/results/latest.json" ]]; then
  say "Degerlendirme arka planda calisiyor (birkac dakika)..."
  (cd "$ROOT/backend" && exec "$VENV/bin/spectract" evaluate) >"$LOG_DIR/eval.log" 2>&1 &
  PIDS+=($!)
fi

LLM="$(curl -sf "http://localhost:$API_PORT/api/health" | sed -n 's/.*"llm":"\([^"]*\)".*/\1/p')"
echo
say "Spectract hazir."
echo "    Arayuz:  http://localhost:$UI_PORT"
echo "    API:     http://localhost:$API_PORT/docs"
echo "    LLM:     ${LLM:-none}  (ayarlar: .env, ornek: .env.example)"
echo "    Loglar:  $LOG_DIR"
echo "    Durdurmak icin Ctrl+C"
[[ -z "${NO_OPEN:-}" ]] && command -v open >/dev/null && open "http://localhost:$UI_PORT" >/dev/null 2>&1 || true

wait "${PIDS[0]}"
