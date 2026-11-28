#!/usr/bin/env bash
# ==============================================================================
# StockMock Indian F&O Terminal — 10/10 Smart Local Runner & Live Observability
# ==============================================================================
# Starts PostgreSQL, runs migrations, seeds Parquet simulator data if empty,
# launches FastAPI (port 8000) + Next.js (port 3000), bridges UI & WS telemetry,
# and streams color-highlighted logs to both terminal and ./logs/*.log.
# ==============================================================================

set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="${ROOT_DIR}/backend"
FRONTEND_DIR="${ROOT_DIR}/frontend"
LOG_DIR="${ROOT_DIR}/logs"
BACKEND_LOG="${LOG_DIR}/backend.log"
FRONTEND_LOG="${LOG_DIR}/frontend.log"
COMBINED_LOG="${LOG_DIR}/combined.log"

BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-3000}"

DEBUG_MODE=0
PROD_MODE=0
CHECK_ONLY=0
RESET_PORTS=0
AUTO_PORT=1
JITTER_ENABLED=1
START_DB=1

# --- ANSI Colors --------------------------------------------------------------
if [[ -t 1 && "${NO_COLOR:-0}" != "1" ]]; then
  C_RESET=$'\033[0m'
  C_BOLD=$'\033[1m'
  C_DIM=$'\033[2m'
  C_RED=$'\033[31m'
  C_GREEN=$'\033[32m'
  C_YELLOW=$'\033[33m'
  C_BLUE=$'\033[34m'
  C_MAGENTA=$'\033[35m'
  C_CYAN=$'\033[36m'
  C_BG_RED=$'\033[41m'
else
  C_RESET="" C_BOLD="" C_DIM="" C_RED="" C_GREEN="" C_YELLOW="" C_BLUE="" C_MAGENTA="" C_CYAN="" C_BG_RED=""
fi

now_ist() {
  TZ="Asia/Kolkata" date +"%H:%M:%S"
}

log_step() {
  local tag="$1" color="$2" msg="$3"
  local ts
  ts="$(now_ist)"
  printf "%b%s%b %b%b[%-8s]%b %s\n" "${C_DIM}" "${ts}" "${C_RESET}" "${color}" "${C_BOLD}" "${tag}" "${C_RESET}" "${msg}"
  printf "%s [%-8s] %s\n" "${ts}" "${tag}" "${msg}" >> "${COMBINED_LOG}"
}

log_warn() {
  local tag="$1" msg="$2"
  log_step "${tag}" "${C_YELLOW}" "${C_YELLOW}WARN: ${msg}${C_RESET}"
}

log_err() {
  local tag="$1" msg="$2"
  log_step "${tag}" "${C_RED}" "${C_RED}ERROR: ${msg}${C_RESET}"
}

usage() {
  cat <<'EOF'
Usage: ./start.sh [OPTIONS]

Smart local launcher for StockMock Indian F&O Terminal (Postgres + FastAPI + Next.js)

Options:
  --debug               Verbose DEBUG logging across API, WS, SQL, and UI telemetry
  --prod                Run production build (next build + next start, no --reload)
  --backend-port PORT   Override backend port (default: 8000; syncs frontend URLs)
  --frontend-port PORT  Override frontend port (default: 3000; syncs CORS_ORIGINS)
  --auto-port           Auto-pick next free port if busy (enabled by default)
  --strict-ports        Fail instead of auto-switching when target port is busy
  --reset-ports         Terminate existing processes on target ports before starting
  --no-jitter           Disable synthetic live price breathing (deterministic prices)
  --no-db-start         Skip `docker compose up -d postgres` (use already-running DB)
  --check               Boot stack, verify health/migrations/endpoints, print summary, exit
  -h, --help            Show this help message

Logs persisted in:
  logs/backend.log   FastAPI, Uvicorn, API traces, WS, Risk Guard, Dhan, UI events
  logs/frontend.log  Next.js compiler, SSR/route timings, client build diagnostics
  logs/combined.log  Unified plain-text chronological log across all services
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --debug)         DEBUG_MODE=1; shift ;;
    --prod)          PROD_MODE=1; shift ;;
    --check)         CHECK_ONLY=1; shift ;;
    --reset-ports)   RESET_PORTS=1; shift ;;
    --auto-port)     AUTO_PORT=1; shift ;;
    --strict-ports)  AUTO_PORT=0; shift ;;
    --no-jitter)     JITTER_ENABLED=0; shift ;;
    --no-db-start)   START_DB=0; shift ;;
    --backend-port)  BACKEND_PORT="${2:?Missing port after --backend-port}"; shift 2 ;;
    --frontend-port) FRONTEND_PORT="${2:?Missing port after --frontend-port}"; shift 2 ;;
    -h|--help)       usage; exit 0 ;;
    *)
      echo "Unknown option: $1" >&2
      usage
      exit 2
      ;;
  esac
done

# --- Log Directory & Rotation -------------------------------------------------
mkdir -p "${LOG_DIR}"
for f in "${BACKEND_LOG}" "${FRONTEND_LOG}" "${COMBINED_LOG}"; do
  if [[ -f "$f" ]]; then
    mv -f "$f" "${f%.log}.prev.log"
  fi
  : > "$f"
done

# --- Process Cleanup Trap -----------------------------------------------------
BACKEND_PID=""
FRONTEND_PID=""
TAIL_PIDS=()
CLEANED_UP=0

kill_tree() {
  local pid="$1"
  [[ -z "$pid" ]] && return 0
  if kill -0 "$pid" 2>/dev/null; then
    kill -TERM -- "-${pid}" 2>/dev/null || kill -TERM "${pid}" 2>/dev/null || true
    for _ in {1..15}; do
      kill -0 "$pid" 2>/dev/null || return 0
      sleep 0.2
    done
    kill -KILL -- "-${pid}" 2>/dev/null || kill -KILL "${pid}" 2>/dev/null || true
  fi
}

cleanup() {
  local exit_code=$?
  [[ "${CLEANED_UP}" -eq 1 ]] && return 0
  CLEANED_UP=1

  echo ""
  log_step "SHUTDOWN" "${C_YELLOW}" "Stopping backend & frontend gracefully (PostgreSQL kept warm)..."

  for tp in "${TAIL_PIDS[@]:-}"; do
    [[ -n "$tp" ]] && kill "${tp}" 2>/dev/null || true
  done
  kill_tree "${FRONTEND_PID}"
  kill_tree "${BACKEND_PID}"

  log_step "SHUTDOWN" "${C_GREEN}" "Clean exit complete. Logs saved under ${LOG_DIR}/"
  exit "${exit_code}"
}

trap cleanup INT TERM EXIT

# --- Pre-Flight & Environment -------------------------------------------------
log_step "BOOT" "${C_CYAN}" "StockMock F&O Terminal — Smart Orchestrator starting in ${ROOT_DIR}"

if [[ ! -f "${ROOT_DIR}/.env" ]]; then
  cp "${ROOT_DIR}/.env.example" "${ROOT_DIR}/.env"
  log_warn "ENV" "Created .env from .env.example"
fi

set -a
# shellcheck source=/dev/null
source "${ROOT_DIR}/.env"
set +a

export PARQUET_DATA_DIR="${ROOT_DIR}/data/parquet"
export SCRIP_MASTER_CACHE_PATH="${ROOT_DIR}/data/cache/dhan_scrip_master.csv"
export DATABASE_URL="${DATABASE_URL:-postgresql+asyncpg://stockmock:stockmock_dev@localhost:5434/stockmock}"
export FORCE_COLOR=1
export PYTHONUNBUFFERED=1

if [[ "${DEBUG_MODE}" -eq 1 ]]; then
  export LOG_LEVEL="DEBUG"
  export DEV_VERBOSE_LOGS="1"
else
  export LOG_LEVEL="${LOG_LEVEL:-INFO}"
  export DEV_VERBOSE_LOGS="0"
fi

if [[ "${JITTER_ENABLED}" -eq 1 ]]; then
  export MOCK_LIVE_JITTER="${MOCK_LIVE_JITTER:-true}"
else
  export MOCK_LIVE_JITTER="false"
fi

for cmd in uv pnpm python3 curl; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    log_err "PREFLIGHT" "Required command '${cmd}' not found in PATH."
    exit 1
  fi
done

if [[ ! -d "${BACKEND_DIR}/.venv" ]]; then
  log_step "SETUP" "${C_MAGENTA}" "Creating backend virtualenv via uv sync..."
  (cd "${BACKEND_DIR}" && uv sync)
fi

if [[ ! -d "${FRONTEND_DIR}/node_modules" ]]; then
  log_step "SETUP" "${C_MAGENTA}" "Installing frontend dependencies via pnpm install..."
  (cd "${FRONTEND_DIR}" && pnpm install --frozen-lockfile)
fi

# --- Port Guard ---------------------------------------------------------------
find_port_pids() {
  local port="$1"
  if command -v lsof >/dev/null 2>&1; then
    lsof -tiTCP:"${port}" -sTCP:LISTEN 2>/dev/null || true
  elif command -v ss >/dev/null 2>&1; then
    ss -tlnp "sport = :${port}" 2>/dev/null | sed -n 's/.*pid=\([0-9]\+\).*/\1/p' | sort -u || true
  fi
}

is_port_busy() {
  local port="$1"
  python3 - "$port" <<'PY' >/dev/null 2>&1
import socket, sys
port = int(sys.argv[1])
for family, host in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::")):
    try:
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.bind((host, port))
    except OSError:
        sys.exit(0)  # busy
sys.exit(1)  # free
PY
}

check_or_clear_port() {
  local port_var="$1" port="$2" name="$3" reserved_port="${4:-}"
  local pids
  pids="$(find_port_pids "${port}")"

  if is_port_busy "${port}" || [[ -n "${pids}" ]] || [[ -n "${reserved_port}" && "${port}" == "${reserved_port}" ]]; then
    if [[ "${RESET_PORTS}" -eq 1 && -n "${pids}" ]]; then
      log_warn "PORT" "Clearing existing ${name} listener(s) on port ${port}: ${pids//$'\n'/ }"
      echo "${pids}" | xargs -r kill -TERM 2>/dev/null || true
      sleep 1
      pids="$(find_port_pids "${port}")"
      if [[ -n "${pids}" ]]; then
        echo "${pids}" | xargs -r kill -KILL 2>/dev/null || true
        sleep 0.5
      fi
    fi

    if is_port_busy "${port}" || [[ -n "$(find_port_pids "${port}")" ]] || [[ -n "${reserved_port}" && "${port}" == "${reserved_port}" ]]; then
      if [[ "${AUTO_PORT}" -eq 1 ]]; then
        local orig="${port}"
        local tries=0
        while is_port_busy "${port}" || [[ -n "$(find_port_pids "${port}")" ]] || [[ -n "${reserved_port}" && "${port}" == "${reserved_port}" ]]; do
          port=$((port + 1))
          tries=$((tries + 1))
          if [[ "${tries}" -gt 100 ]]; then
            log_err "PORT" "Could not find a free port near ${orig} for ${name}."
            exit 1
          fi
        done
        printf -v "${port_var}" "%s" "${port}"
        local holder="${pids:+ (PID ${pids//$'\n'/ })}"
        log_warn "PORT" "Port ${orig} (${name}) already in use${holder}; auto-switched ${name} -> port ${port}"
      else
        log_err "PORT" "Port ${port} (${name}) is already in use${pids:+ by PID(s): ${pids//$'\n'/ }}. Remove '--strict-ports' or pass '--reset-ports'."
        exit 1
      fi
    fi
  fi
}

check_or_clear_port BACKEND_PORT "${BACKEND_PORT}" "FastAPI Backend"
check_or_clear_port FRONTEND_PORT "${FRONTEND_PORT}" "Next.js Frontend" "${BACKEND_PORT}"

export NEXT_PUBLIC_API_BASE_URL="http://localhost:${BACKEND_PORT}"
export NEXT_PUBLIC_WS_URL="ws://localhost:${BACKEND_PORT}/api/v1/ws/stream"
export CORS_ORIGINS="[\"http://localhost:${FRONTEND_PORT}\",\"http://127.0.0.1:${FRONTEND_PORT}\"]"

# --- PostgreSQL Readiness -----------------------------------------------------
if [[ "${START_DB}" -eq 1 ]]; then
  if command -v docker >/dev/null 2>&1; then
    log_step "POSTGRES" "${C_CYAN}" "Ensuring PostgreSQL container (stockmock_postgres on :5434) is running..."
    (cd "${ROOT_DIR}" && docker compose up -d postgres >> "${COMBINED_LOG}" 2>&1)
    db_ready=0
    for i in {1..30}; do
      if docker exec stockmock_postgres pg_isready -U "${POSTGRES_USER:-stockmock}" -d "${POSTGRES_DB:-stockmock}" >/dev/null 2>&1; then
        db_ready=1
        log_step "POSTGRES" "${C_GREEN}" "PostgreSQL healthy on localhost:${POSTGRES_PORT:-5434} (attempt ${i})"
        break
      fi
      sleep 0.5
    done
    if [[ "${db_ready}" -ne 1 ]]; then
      log_err "POSTGRES" "Timed out waiting for PostgreSQL readiness."
      exit 1
    fi
  else
    log_warn "POSTGRES" "Docker CLI not found; assuming PostgreSQL is already reachable at ${DATABASE_URL}"
  fi
fi

# --- Alembic Migrations -------------------------------------------------------
log_step "MIGRATE" "${C_MAGENTA}" "Checking PostgreSQL schema migrations..."
(cd "${BACKEND_DIR}" && uv run alembic upgrade head 2>&1 | while IFS= read -r line; do
  log_step "MIGRATE" "${C_MAGENTA}" "${line}"
done)

# --- Historical Parquet Seed Check --------------------------------------------
if ! find "${PARQUET_DATA_DIR}" -name "*.parquet" -print -quit 2>/dev/null | grep -q .; then
  log_step "DATA" "${C_YELLOW}" "No historical Parquet data found — seeding synthetic NIFTY & BANKNIFTY datasets..."
  (cd "${BACKEND_DIR}" && uv run python scripts/seed_synthetic_history.py 2>&1 | while IFS= read -r line; do
    log_step "DATA" "${C_CYAN}" "${line}"
  done)
else
  parquet_count="$(find "${PARQUET_DATA_DIR}" -name "*.parquet" 2>/dev/null | wc -l | tr -d ' ')"
  log_step "DATA" "${C_GREEN}" "Parquet historical store ready (${parquet_count} dataset partition(s))"
fi

# --- Start Backend (Process Group + Highlighted Logger) -----------------------
log_step "BACKEND" "${C_BLUE}" "Launching FastAPI + Uvicorn on port ${BACKEND_PORT} (LOG_LEVEL=${LOG_LEVEL}, JITTER=${MOCK_LIVE_JITTER})..."

UVICORN_CMD=(uv run uvicorn app.main:app --host 0.0.0.0 --port "${BACKEND_PORT}" --no-access-log)
if [[ "${PROD_MODE}" -eq 0 ]]; then
  UVICORN_CMD+=(--reload)
fi

(
  cd "${BACKEND_DIR}"
  exec setsid "${UVICORN_CMD[@]}" > "${BACKEND_LOG}" 2>&1
) &
BACKEND_PID=$!

# Stream backend logs with tee-style persistence + live terminal display
(
  tail -n +1 -F "${BACKEND_LOG}" 2>/dev/null | while IFS= read -r line; do
    printf "%s\n" "${line}"
    printf "%s\n" "${line}" | sed -E 's/\x1B\[[0-9;]*[A-Za-z]//g' >> "${COMBINED_LOG}"
  done
) &
TAIL_PIDS+=($!)

# Wait for Backend /health
health_json=""
for i in {1..45}; do
  if ! kill -0 "${BACKEND_PID}" 2>/dev/null; then
    log_err "BACKEND" "FastAPI process exited unexpectedly! Last 25 lines:"
    tail -n 25 "${BACKEND_LOG}" >&2 || true
    exit 1
  fi
  if health_json="$(curl -fsS "http://127.0.0.1:${BACKEND_PORT}/health" 2>/dev/null)"; then
    log_step "BACKEND" "${C_GREEN}" "API healthy in $((i / 2)).$(((i % 2) * 5))s -> ${health_json}"
    break
  fi
  sleep 0.5
done

if [[ -z "${health_json}" ]]; then
  log_err "BACKEND" "Backend failed /health probe after 22s."
  tail -n 25 "${BACKEND_LOG}" >&2 || true
  exit 1
fi

# --- Start Frontend (Process Group + Highlighted Log Adapter) -----------------
if [[ "${PROD_MODE}" -eq 1 ]]; then
  log_step "FRONTEND" "${C_MAGENTA}" "Building production Next.js bundle..."
  (cd "${FRONTEND_DIR}" && pnpm run build >> "${FRONTEND_LOG}" 2>&1)
  NEXT_CMD=(pnpm start -p "${FRONTEND_PORT}")
  log_step "FRONTEND" "${C_MAGENTA}" "Launching Next.js Production Server on port ${FRONTEND_PORT}..."
else
  NEXT_CMD=(pnpm dev -p "${FRONTEND_PORT}")
  log_step "FRONTEND" "${C_MAGENTA}" "Launching Next.js Turbopack Dev Server on port ${FRONTEND_PORT}..."
fi

(
  cd "${FRONTEND_DIR}"
  exec setsid "${NEXT_CMD[@]}" > "${FRONTEND_LOG}" 2>&1
) &
FRONTEND_PID=$!

# Stream frontend logs with subsystem tag & error/ready highlighting
(
  tail -n +1 -F "${FRONTEND_LOG}" 2>/dev/null | while IFS= read -r line; do
    ts="$(now_ist)"
    plain="$(printf "%s" "${line}" | sed -E 's/\x1B\[[0-9;]*[A-Za-z]//g')"
    printf "%s [FRONTEND] %s\n" "${ts}" "${plain}" >> "${COMBINED_LOG}"

    if [[ -z "${plain// }" ]]; then
      continue
    fi
    if [[ "${plain}" =~ (Error|ERROR|error:|TypeError|Failed|failed|ERR!) ]]; then
      printf "%b%s%b %b%b[FRONTEND]%b %bERROR%b | %s\n" \
        "${C_DIM}" "${ts}" "${C_RESET}" "${C_MAGENTA}" "${C_BOLD}" "${C_RESET}" "${C_BG_RED}${C_BOLD}" "${C_RESET}" "${plain}"
    elif [[ "${plain}" =~ (Warning|warn|WARN) ]]; then
      printf "%b%s%b %b%b[FRONTEND]%b %bWARN %b | %s\n" \
        "${C_DIM}" "${ts}" "${C_RESET}" "${C_MAGENTA}" "${C_BOLD}" "${C_RESET}" "${C_YELLOW}" "${C_RESET}" "${plain}"
    elif [[ "${plain}" =~ (Ready|Compiled|compiled|✓) ]]; then
      printf "%b%s%b %b%b[FRONTEND]%b %bREADY%b | %s\n" \
        "${C_DIM}" "${ts}" "${C_RESET}" "${C_MAGENTA}" "${C_BOLD}" "${C_RESET}" "${C_GREEN}" "${C_RESET}" "${plain}"
    else
      printf "%b%s%b %b%b[FRONTEND]%b %bINFO %b | %s\n" \
        "${C_DIM}" "${ts}" "${C_RESET}" "${C_MAGENTA}" "${C_BOLD}" "${C_RESET}" "${C_CYAN}" "${C_RESET}" "${plain}"
    fi
  done
) &
TAIL_PIDS+=($!)

# Wait for Frontend HTTP readiness
ui_ready=0
for i in {1..60}; do
  if ! kill -0 "${FRONTEND_PID}" 2>/dev/null; then
    log_err "FRONTEND" "Next.js process exited unexpectedly! Last 25 lines:"
    tail -n 25 "${FRONTEND_LOG}" >&2 || true
    exit 1
  fi
  if curl -fsS -o /dev/null "http://127.0.0.1:${FRONTEND_PORT}/" 2>/dev/null; then
    ui_ready=1
    log_step "FRONTEND" "${C_GREEN}" "Next.js UI responding HTTP 200 on http://localhost:${FRONTEND_PORT}"
    break
  fi
  sleep 0.5
done

if [[ "${ui_ready}" -ne 1 ]]; then
  log_err "FRONTEND" "Next.js failed readiness check on port ${FRONTEND_PORT}."
  tail -n 25 "${FRONTEND_LOG}" >&2 || true
  exit 1
fi

# --- Summary Banner -----------------------------------------------------------
echo ""
printf "%b%b================================================================================%b\n" "${C_BOLD}" "${C_GREEN}" "${C_RESET}"
printf "%b%b  StockMock F&O Terminal — Full Local Stack LIVE                              %b\n" "${C_BOLD}" "${C_GREEN}" "${C_RESET}"
printf "%b%b================================================================================%b\n" "${C_BOLD}" "${C_GREEN}" "${C_RESET}"
printf "  %bTrading Terminal UI :%b http://localhost:%s\n" "${C_BOLD}" "${C_RESET}" "${FRONTEND_PORT}"
printf "  %bBackend API Docs    :%b http://localhost:%s/docs\n" "${C_BOLD}" "${C_RESET}" "${BACKEND_PORT}"
printf "  %bWebSocket Stream    :%b ws://localhost:%s/api/v1/ws/stream\n" "${C_BOLD}" "${C_RESET}" "${BACKEND_PORT}"
printf "  %bHealth Probe        :%b %s\n" "${C_BOLD}" "${C_RESET}" "${health_json}"
printf "  %bLog Files           :%b logs/backend.log | logs/frontend.log | logs/combined.log\n" "${C_BOLD}" "${C_RESET}"
printf "  %bFlags Active        :%b debug=%s prod=%s jitter=%s\n" "${C_BOLD}" "${C_RESET}" "${DEBUG_MODE}" "${PROD_MODE}" "${MOCK_LIVE_JITTER}"
printf "%b  Press Ctrl+C to stop backend & frontend cleanly.%b\n" "${C_DIM}" "${C_RESET}"
printf "%b%b================================================================================%b\n" "${C_BOLD}" "${C_GREEN}" "${C_RESET}"
echo ""

if [[ "${CHECK_ONLY}" -eq 1 ]]; then
  log_step "CHECK" "${C_GREEN}" "Self-check passed (--check mode); shutting down test instance cleanly."
  exit 0
fi

# --- Supervisor Loop (fail fast & surface logs if any service dies) -----------
while true; do
  if ! kill -0 "${BACKEND_PID}" 2>/dev/null; then
    log_err "SUPERVISOR" "Backend process (PID ${BACKEND_PID}) terminated unexpectedly! Tail:"
    tail -n 25 "${BACKEND_LOG}" >&2 || true
    exit 1
  fi
  if ! kill -0 "${FRONTEND_PID}" 2>/dev/null; then
    log_err "SUPERVISOR" "Frontend process (PID ${FRONTEND_PID}) terminated unexpectedly! Tail:"
    tail -n 25 "${FRONTEND_LOG}" >&2 || true
    exit 1
  fi
  sleep 1
done
