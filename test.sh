#!/usr/bin/env sh
# Runs every Flowsaic test in one go (Mac/Linux twin of test.cmd):
#   1. backend   - pytest (DB tests use a separate flowsaic_test database; skipped without Docker)
#   2. front end - Vitest unit tests, then the TypeScript type check
#   3. E2E       - Playwright against the real app (starts it if it isn't running; Docker must be
#                  running; run `npx playwright install chromium` once in frontend/ first)
# Usage:  ./test.sh            everything
#         ./test.sh --no-e2e   skip the browser tests
ROOT=$(cd "$(dirname "$0")" && pwd)
FAILED=""

echo; echo "=== 1/3 Backend tests (pytest) ==="
(cd "$ROOT/backend" && uv run pytest -q) || FAILED="$FAILED backend"

echo; echo "=== 2/3 Front-end tests (Vitest) and type check ==="
(cd "$ROOT/frontend" && npm test) || FAILED="$FAILED frontend-unit"
(cd "$ROOT/frontend" && npm run typecheck) || FAILED="$FAILED frontend-typecheck"

if [ "${1:-}" != "--no-e2e" ]; then
  echo; echo "=== 3/3 End-to-end tests (Playwright) ==="
  (cd "$ROOT/frontend" && npm run test:e2e) || FAILED="$FAILED e2e"
fi

echo
if [ -n "$FAILED" ]; then
  echo "FAILED:$FAILED"
  exit 1
fi
echo "All tests passed."
