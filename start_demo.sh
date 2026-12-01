#!/usr/bin/env sh
# Start Flowsaic for the demo (Mac/Linux twin of start_demo.bat).
# DEMO_MODE=true: saved SAU data only (no mySAU sign-in, no requests to SAU), and Flow answers
# the scripted demo prompts from saved answers if Gemini can't be reached. DEV_PAGES=false.
# Starts the database, brings the tables up to date, runs the backend and the front end, and
# opens http://localhost:8443/. Ctrl+C stops everything.
# Usage:  ./start_demo.sh           start for the demo
#         ./start_demo.sh --reset   reset the demo data first (it asks before deleting), then start
set -e
ROOT=$(cd "$(dirname "$0")" && pwd)
export DEMO_MODE=true DEV_PAGES=false

if curl -s --max-time 2 http://127.0.0.1:8000/health | grep -q '"demo_mode":false'; then
  echo "Flowsaic is already running, but not in demo mode. Stop it first, then run this again."
  exit 1
fi

echo "Starting the database..."
docker compose -f "$ROOT/docker-compose.yml" up -d --wait
(cd "$ROOT/backend" && uv run alembic upgrade head)
if [ "${1:-}" = "--reset" ]; then
  (cd "$ROOT/backend" && uv run python ../scripts/reset_demo.py)
fi

(cd "$ROOT/backend" && uv run fastapi run app/main.py --host 127.0.0.1 --port 8000) &
BACKEND=$!
(cd "$ROOT/frontend" && npm run dev) &
FRONTEND=$!
trap 'kill $BACKEND $FRONTEND 2>/dev/null' INT TERM EXIT

# Open the page once both answer (only real answers count; no fixed wait).
until curl -s -o /dev/null --max-time 2 http://127.0.0.1:8000/health && curl -s -o /dev/null --max-time 2 http://localhost:8443/; do
  sleep 1
done
echo "Flowsaic demo is ready: http://localhost:8443/ (sign in as 1, 2 or 3)"
(command -v open >/dev/null && open http://localhost:8443/) || (command -v xdg-open >/dev/null && xdg-open http://localhost:8443/) || true
wait
