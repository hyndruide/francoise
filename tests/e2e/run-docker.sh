#!/usr/bin/env bash
# Run the Playwright suite inside the official image (all browser system
# dependencies included), against a fake bridge started on the host.
# Usage: tests/e2e/run-docker.sh [playwright args...]
set -euo pipefail
cd "$(dirname "$0")"
PW_VERSION="$(node -p "require('./package.json').devDependencies['@playwright/test']")"
PORT=18300

[ -d node_modules ] || npm install --no-audit --no-fund

python3 fake_server.py "$PORT" > /tmp/chassitant-e2e-server.log 2>&1 &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null || true' EXIT
for _ in $(seq 1 50); do
  curl -sf "http://127.0.0.1:$PORT/api/auth/status" >/dev/null && break
  sleep 0.2
done

docker run --rm --network host --ipc=host \
  -u "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD:/e2e" -w /e2e \
  "mcr.microsoft.com/playwright:v${PW_VERSION}-noble" \
  npx playwright test "$@"
