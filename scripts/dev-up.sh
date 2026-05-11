#!/usr/bin/env bash
# Start the CommOs dev stack (relay + backend + frontend) in the
# background and write per-process logs and pids under `dev/`.
#
#   ./scripts/dev-up.sh           # boot device 1 (5173 → 8000)
#   ./scripts/dev-up.sh d2        # boot device 2 (5174 → 8001) too
#   ./scripts/dev-up.sh stop      # kill everything
#   ./scripts/dev-up.sh logs      # tail -f all logs
#
# Logs go to <repo>/dev/{relay,d1-backend,d1-frontend,...}.log
# Pidfiles to     <repo>/dev/*.pid
#
# Requires: uv, npm, tmux is NOT required (we use background processes
# so this works in any shell).
set -euo pipefail

# Resolve the comm-os repo root (this file lives in scripts/).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMMOS_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
WORKSPACE_DIR="$(cd "$COMMOS_DIR/../.." && pwd)"      # workspace/
FORGER_ROOT="$(cd "$WORKSPACE_DIR/.." && pwd)"        # Forger/
RELAY_DIR="$FORGER_ROOT/comm-os-relay"

DEV_DIR="$COMMOS_DIR/dev"
mkdir -p "$DEV_DIR"

# ── Process registry ───────────────────────────────────────────────────────

start_bg() {
    local name="$1"
    local cwd="$2"
    local log="$DEV_DIR/$name.log"
    local pidfile="$DEV_DIR/$name.pid"
    shift 2

    if [[ -f "$pidfile" ]] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
        echo "[$name] already running (pid $(cat "$pidfile"))"
        return 0
    fi

    echo "[$name] starting → $log"
    (
        cd "$cwd"
        # `exec` so the wrapped process gets the bash PID directly,
        # making the pidfile usable for kill.
        exec "$@"
    ) >"$log" 2>&1 &
    echo $! >"$pidfile"
    echo "[$name] pid $(cat "$pidfile")"
}

stop_one() {
    local name="$1"
    local pidfile="$DEV_DIR/$name.pid"
    if [[ ! -f "$pidfile" ]]; then
        return 0
    fi
    local pid
    pid="$(cat "$pidfile")"
    if kill -0 "$pid" 2>/dev/null; then
        echo "[$name] stopping pid $pid"
        # Negate the pid to kill the whole process group (uvicorn + workers).
        kill -- -"$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
    fi
    rm -f "$pidfile"
}

# ── Commands ───────────────────────────────────────────────────────────────

cmd_up() {
    local with_d2="${1:-}"

    if [[ ! -d "$RELAY_DIR" ]]; then
        echo "ERROR: relay repo not found at $RELAY_DIR" >&2
        exit 1
    fi

    start_bg relay "$RELAY_DIR" setsid uv run uvicorn relay.main:app \
        --host 127.0.0.1 --port 8766

    start_bg d1-backend "$COMMOS_DIR/backend" setsid env \
        DATABASE_URL="sqlite:///$DEV_DIR/d1.sqlite" \
        RELAY_URL="http://127.0.0.1:8766" \
        uv run fastapi dev src/app/main.py --port 8000

    start_bg d1-frontend "$COMMOS_DIR/frontend" setsid env \
        VITE_API_BASE_URL="http://localhost:8000" \
        npm run dev -- --host 127.0.0.1 --port 5173

    if [[ "$with_d2" == "d2" ]]; then
        start_bg d2-backend "$COMMOS_DIR/backend" setsid env \
            DATABASE_URL="sqlite:///$DEV_DIR/d2.sqlite" \
            RELAY_URL="http://127.0.0.1:8766" \
            uv run fastapi dev src/app/main.py --port 8001

        start_bg d2-frontend "$COMMOS_DIR/frontend" setsid env \
            VITE_API_BASE_URL="http://localhost:8001" \
            npm run dev -- --host 127.0.0.1 --port 5174
    fi

    cat <<EOF

CommOs dev stack ready.
  Device 1: http://localhost:5173  (backend :8000, db dev/d1.sqlite)
EOF
    if [[ "$with_d2" == "d2" ]]; then
        cat <<EOF
  Device 2: http://localhost:5174  (backend :8001, db dev/d2.sqlite)
EOF
    fi
    cat <<EOF
  Relay:    http://127.0.0.1:8766  (data in $RELAY_DIR/data/)

Logs:  $COMMOS_DIR/scripts/dev-up.sh logs
Stop:  $COMMOS_DIR/scripts/dev-up.sh stop
EOF
}

cmd_stop() {
    for name in d2-frontend d2-backend d1-frontend d1-backend relay; do
        stop_one "$name"
    done
    echo "All stopped."
}

cmd_logs() {
    local files=()
    for log in "$DEV_DIR"/*.log; do
        [[ -f "$log" ]] && files+=("$log")
    done
    if [[ ${#files[@]} -eq 0 ]]; then
        echo "No logs in $DEV_DIR yet. Run dev-up.sh first."
        exit 0
    fi
    tail -F "${files[@]}"
}

cmd_status() {
    for name in relay d1-backend d1-frontend d2-backend d2-frontend; do
        local pidfile="$DEV_DIR/$name.pid"
        if [[ -f "$pidfile" ]] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
            printf "  %-12s pid %s\n" "$name" "$(cat "$pidfile")"
        else
            printf "  %-12s -\n" "$name"
        fi
    done
}

case "${1:-up}" in
    up)     shift || true; cmd_up "${1:-}" ;;
    stop)   cmd_stop ;;
    logs)   cmd_logs ;;
    status) cmd_status ;;
    *)
        echo "Usage: $0 [up [d2] | stop | logs | status]" >&2
        exit 1
        ;;
esac
