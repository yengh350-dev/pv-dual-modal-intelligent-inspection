#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)

if [[ ! -x "$ROOT/.venv/bin/uvicorn" ]]; then
  python3 -m venv "$ROOT/.venv"
  "$ROOT/.venv/bin/pip" install -r "$ROOT/backend/requirements.txt"
fi

if ! "$ROOT/.venv/bin/python" -c "from shapely import STRtree; from shapely.geometry import Polygon" >/dev/null 2>&1; then
  echo "正在安装场站几何校核依赖..."
  "$ROOT/.venv/bin/python" -m pip install -r "$ROOT/backend/requirements.txt"
fi

if [[ ! -d "$ROOT/frontend/node_modules" ]]; then
  (cd "$ROOT/frontend" && npm install)
fi

(cd "$ROOT/backend" && PYTHONPYCACHEPREFIX=/tmp/sentinel-pycache "$ROOT/.venv/bin/python" -m uvicorn app.main:app --reload --port 8000) &
API_PID=$!

cleanup() {
  kill "$API_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

cd "$ROOT/frontend"
npm run dev -- --host 127.0.0.1 --port 5173
