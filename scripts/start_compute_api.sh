#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
umask 077
export COMPUTE_ENABLED=true AUTH_ENABLED=true
exec uv run --locked --no-dev python -m uvicorn backend.app.main:app \
  --host 127.0.0.1 --port "${LLMCLOUD_API_PORT:-8000}" --workers 1 \
  --proxy-headers --forwarded-allow-ips 127.0.0.1 --no-access-log --timeout-graceful-shutdown 100
