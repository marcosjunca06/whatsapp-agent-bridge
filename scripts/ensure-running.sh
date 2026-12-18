#!/usr/bin/env bash
# Idempotent: starts the supervisor if it is not running (use after box/machine restarts too).
D="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
running() {
  local p
  if [ -s "$D/supervisor.pid" ]; then
    p=$(cat "$D/supervisor.pid" 2>/dev/null)
    [ -n "$p" ] && kill -0 "$p" 2>/dev/null && tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | grep -q supervisor.py && return 0
  fi
  pgrep -f "$D/supervisor.py" >/dev/null 2>&1
}
if running; then
  echo "supervisor already running"
else
  mkdir -p "$D/logs"
  PY="$D/venv/bin/python"; [ -x "$PY" ] || PY=python3
  # The supervisor writes and rotates logs/supervisor.log itself.
  WHATSAPP_DIR="$D" nohup setsid "$PY" "$D/supervisor.py" >/dev/null 2>>"$D/logs/supervisor.err" </dev/null &
  for i in $(seq 1 20); do running && break; sleep 0.25; done
  sleep 1
  echo "started supervisor"
fi
