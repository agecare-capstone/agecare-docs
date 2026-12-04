#!/bin/sh
# Arranque en Azure App Service (Linux, Python 3.12): aplica migraciones y levanta la API.
set -e
python -m alembic upgrade head
exec python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips='*'
