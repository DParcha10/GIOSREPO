#!/usr/bin/env bash
# Start the Tiepoint API (which also serves the built web app from gios-react/dist)
# for the browser tests, with throwaway state and the mock NodeODM node.
# Playwright runs this; see playwright.config.js.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
STATE="${E2E_STATE_DIR:-$(mktemp -d -t tiepoint-e2e-XXXXXX)}"
mkdir -p "$STATE"
rm -rf "$STATE/gios.db" "$STATE/odm_jobs.json" "$STATE/odm" "$STATE/drone_odm_tasks.json" "$STATE/drone_orthos" "$STATE/drone_orthos_meta.json"

export JWT_SECRET="e2e-only-secret-not-for-production-use-0123456789"
export GIOS_ADMIN_PASSWORD="${E2E_ADMIN_PASSWORD:-tiepoint-e2e-password}"
export GIOS_COOKIE_SECURE=false
export TIEPOINT_DATABASE_URL="sqlite:///$STATE/gios.db"
export GIOS_NODEODM_URL="http://127.0.0.1:${MOCK_NODEODM_PORT:-3901}"
export GIOS_NODEODM_TOKEN="e2e-token"
export GIOS_ODM_JOBS_FILE="$STATE/odm_jobs.json"
export GIOS_ODM_JOBS_DIR="$STATE/odm"
export GIOS_ODM_TASKS_FILE="$STATE/drone_odm_tasks.json"
export GIOS_DRONE_UPLOAD_DIR="$STATE/drone_uploads"
export GIOS_DRONE_ORTHOS_DIR="$STATE/drone_orthos"
export GIOS_DRONE_ORTHOS_META_FILE="$STATE/drone_orthos_meta.json"

PY="${PYTHON:-python3}"
cd "$REPO"
exec "$PY" -m uvicorn main:app --host 127.0.0.1 --port "${E2E_PORT:-8765}"
