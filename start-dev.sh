#!/usr/bin/env bash

# Start the FastAPI backend and Vite frontend for local development.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
    PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
else
    PYTHON_BIN="${PYTHON_BIN:-python3}"
fi

if ! "$PYTHON_BIN" -c "import fastapi, uvicorn" >/dev/null 2>&1; then
    echo "Backend dependencies are missing. Run 'make install' first."
    exit 1
fi

if [[ ! -d "$ROOT_DIR/frontend/node_modules" ]]; then
    echo "Frontend dependencies are missing. Run 'npm ci --prefix frontend' first."
    exit 1
fi

echo "Backend:  http://localhost:8000"
echo "Frontend: http://localhost:5173"
echo "API docs: http://localhost:8000/docs"

cleanup() {
    trap - EXIT INT TERM
    kill "$BACKEND_PID" "$FRONTEND_PID" 2>/dev/null || true
    wait "$BACKEND_PID" "$FRONTEND_PID" 2>/dev/null || true
}

trap cleanup EXIT INT TERM

"$PYTHON_BIN" -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 &
BACKEND_PID=$!

VITE_USE_POLLING=true npm --prefix frontend run dev -- --host 0.0.0.0 &
FRONTEND_PID=$!

wait -n "$BACKEND_PID" "$FRONTEND_PID"
