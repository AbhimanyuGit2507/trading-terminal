#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

echo "[1/4] Running backend lint & tests..."
(cd backend && uv run ruff check . && uv run pytest -q)

echo "[2/4] Running frontend typecheck & tests..."
(cd frontend && pnpm run typecheck && pnpm test)

echo "[3/4] Pushing latest main to GitHub (triggers GitHub CI + Render/Vercel auto-deploy)..."
git push origin main

if [[ -n "${RENDER_API_TOKEN:-}" && -n "${RENDER_SERVICE_ID:-}" ]]; then
  echo "[4/4] Triggering Render deploy..."
  curl -fsS -X POST \
    -H "Authorization: Bearer ${RENDER_API_TOKEN}" \
    -H "Content-Type: application/json" \
    "https://api.render.com/v1/services/${RENDER_SERVICE_ID}/deploys" \
    -d '{"clearCache":"do_not_clear"}' >/dev/null
  echo "Render deploy triggered."
fi

if [[ -n "${BACKEND_HEALTH_URL:-}" ]]; then
  echo "Probing ${BACKEND_HEALTH_URL}..."
  curl -fsS "${BACKEND_HEALTH_URL}" && echo ""
fi

echo "Done! TradeFastly deploy pipeline triggered."
