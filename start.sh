#!/bin/sh
cd "$(dirname "$0")"
if [ -x .venv/bin/python3 ]; then PY=.venv/bin/python3; else PY=python3; fi
if [ -n "$DATABASE_URL" ] || grep -q '^DATABASE_URL=' .env 2>/dev/null; then
  ("$PY" -m alembic upgrade head || echo "WARNING: alembic migration failed") &
fi
exec "$PY" -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-3000}"
