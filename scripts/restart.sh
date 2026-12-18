#!/usr/bin/env bash
# Stops supervisor + wacli gracefully, starts again (unless --stop). Session data in store/ is kept.
D="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
pkill -TERM -f "$D/supervisor.py" 2>/dev/null
for i in $(seq 1 40); do pgrep -f "$D/supervisor.py" >/dev/null || break; sleep 0.5; done
pkill -f "$D/supervisor.py" 2>/dev/null
# leftover wacli children of this bridge only
for p in $(pgrep -f "$D/bin/wacli" 2>/dev/null); do kill -TERM "$p" 2>/dev/null; done
sleep 1
for p in $(pgrep -f "$D/bin/wacli" 2>/dev/null); do kill -KILL "$p" 2>/dev/null; done
[ "${1:-}" = "--stop" ] && { echo "stopped"; exit 0; }
exec "$D/ensure-running.sh"
