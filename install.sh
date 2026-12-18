#!/usr/bin/env bash
# whatsapp-agent-bridge installer (idempotent).
#   curl -fsSL https://raw.githubusercontent.com/marcosjunca06/whatsapp-agent-bridge/main/install.sh | bash
# Options (environment):
#   WHATSAPP_DIR=/path     install directory (default: /home/box/whatsapp if /home/box exists, else ~/whatsapp)
#   WACLI_VERSION=0.28.0   pin a wacli version (default: latest GitHub release)
#   WA_NO_START=1          install but do not start the supervisor
#   WA_REPO_RAW=URL        base URL for the scripts (default: this repo's raw main)
# Never touches an existing store/ (your WhatsApp session and message DB).
set -euo pipefail

RAW="${WA_REPO_RAW:-https://raw.githubusercontent.com/marcosjunca06/whatsapp-agent-bridge/main}"
if [ -n "${WHATSAPP_DIR:-}" ]; then D="$WHATSAPP_DIR"
elif [ -d /home/box ]; then D=/home/box/whatsapp
else D="$HOME/whatsapp"; fi

say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

for c in curl tar python3 sha256sum; do command -v "$c" >/dev/null 2>&1 || die "missing required command: $c"; done
case "$(uname -s)" in Linux) ;; *) die "only Linux is supported by this installer";; esac
case "$(uname -m)" in x86_64|amd64) ARCH=amd64;; aarch64|arm64) ARCH=arm64;; *) die "unsupported CPU architecture: $(uname -m)";; esac

say "==> Installing WhatsApp agent bridge into $D (linux/$ARCH)"
mkdir -p "$D/bin" "$D/logs" "$D/store"
chmod 700 "$D/store"

# --- wacli ---
VER="${WACLI_VERSION:-}"
if [ -z "$VER" ]; then
  VER=$(curl -fsSL https://api.github.com/repos/openclaw/wacli/releases/latest | python3 -c 'import json,sys;print(json.load(sys.stdin)["tag_name"])') || die "could not query latest wacli release"
fi
VER="${VER#v}"
CUR=$("$D/bin/wacli" --version 2>/dev/null | awk '{print $2}' || true)
if [ "$CUR" = "$VER" ]; then
  say "==> wacli $VER already installed"
else
  T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
  NAME="wacli_${VER}_linux_${ARCH}.tar.gz"
  BASE="https://github.com/openclaw/wacli/releases/download/v${VER}"
  say "==> Downloading wacli $VER"
  curl -fsSL -o "$T/$NAME" "$BASE/$NAME" || die "download failed: $BASE/$NAME"
  curl -fsSL -o "$T/checksums.txt" "$BASE/checksums.txt" || die "could not download checksums.txt"
  (cd "$T" && grep " $NAME\$" checksums.txt | sha256sum -c - >/dev/null) || die "SHA256 verification failed for $NAME"
  say "==> SHA256 OK"
  tar -xzf "$T/$NAME" -C "$T" ./wacli
  "$T/wacli" --version >/dev/null || die "downloaded wacli does not run on this machine"
  if [ -x "$D/restart.sh" ]; then "$D/restart.sh" --stop >/dev/null 2>&1 || true; fi
  install -m 755 "$T/wacli" "$D/bin/wacli.new" && mv -f "$D/bin/wacli.new" "$D/bin/wacli"
  rm -rf "$T"; trap - EXIT
fi

# --- scripts ---
SRC=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "$(dirname "${BASH_SOURCE[0]}")/scripts/supervisor.py" ]; then
  SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts"
fi
for f in supervisor.py wa ensure-running.sh restart.sh pair-phone.sh store_db.py mcp_server.py webhooks.py; do
  if [ -n "$SRC" ]; then cp "$SRC/$f" "$D/$f.new"
  else curl -fsSL -o "$D/$f.new" "$RAW/scripts/$f" || die "could not download scripts/$f"; fi
  case "$f" in
    *.py) head -3 "$D/$f.new" | grep -q '"""' || die "scripts/$f looks invalid";;
    *)    head -1 "$D/$f.new" | grep -q '^#!' || die "scripts/$f looks invalid";;
  esac
  chmod 755 "$D/$f.new"; mv -f "$D/$f.new" "$D/$f"
done
say "==> Scripts installed"
if [ -n "$SRC" ]; then cp "$(dirname "$SRC")/SKILL.md" "$D/SKILL.md.new"
else curl -fsSL -o "$D/SKILL.md.new" "$RAW/SKILL.md" || die "could not download SKILL.md"; fi
mv -f "$D/SKILL.md.new" "$D/SKILL.md"

# If the supervisor is already running, restart it so updated code takes effect (session is kept).
if [ "${WA_NO_START:-0}" != 1 ] && [ -x "$D/restart.sh" ] && pgrep -f "$D/supervisor.py" >/dev/null 2>&1; then
  "$D/restart.sh" >/dev/null 2>&1 || true
fi

# --- python venv with segno (QR images) ---
if [ ! -x "$D/venv/bin/python" ]; then
  python3 -m venv "$D/venv" || die "python3 -m venv failed (install python3-venv)"
fi
"$D/venv/bin/python" -c 'import segno' 2>/dev/null || "$D/venv/bin/pip" install -q segno || say "WARN: could not install segno; QR images will not be generated (qr.txt still works)"

# --- auto-start ---
if command -v crontab >/dev/null 2>&1 && crontab -l >/dev/null 2>&1 || { command -v crontab >/dev/null 2>&1 && pgrep -x cron >/dev/null 2>&1; }; then
  LINE="@reboot $D/ensure-running.sh >/dev/null 2>&1"
  (crontab -l 2>/dev/null | grep -vF "$D/ensure-running.sh"; echo "$LINE") | crontab - && say "==> cron @reboot entry configured"
elif command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  U="$HOME/.config/systemd/user"; mkdir -p "$U"
  cat > "$U/whatsapp-bridge.service" <<EOF
[Unit]
Description=WhatsApp agent bridge (wacli supervisor)
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$D/ensure-running.sh
[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload && systemctl --user enable whatsapp-bridge.service >/dev/null 2>&1 && say "==> systemd --user service enabled"
else
  say "==> No cron/systemd user session found: run $D/ensure-running.sh after each reboot (the 'wa' wrapper also auto-starts it)."
fi

# --- start ---
if [ "${WA_NO_START:-0}" != 1 ]; then
  if [ -x "$D/restart.sh" ] && [ -n "$CUR" ] && [ "$CUR" != "$VER" ]; then "$D/restart.sh"; else "$D/ensure-running.sh"; fi
  sleep 5
fi

cat <<EOF

Done. Bridge directory: $D
  $D/wa status            check supervisor + login state
  $D/wa pair +<E164>      link with an 8-character phone code (e.g. $D/wa pair +34600000000)
  $D/wa pair-qr           link by QR (images: $D/qr.png, $D/qr_camera.png)
  $D/wa chats list        list chats        $D/wa help   all wrapper commands
  $D/wa fast chats        instant read-only queries (also: messages, search, contacts, stats)
Status file: $D/status.txt   Log: $D/logs/supervisor.log
Agent guide: $D/SKILL.md

MCP client config (Claude Code, Cursor, Codex, ...):
  {"mcpServers": {"whatsapp": {"command": "$D/wa", "args": ["mcp"]}}}
EOF
if [ "${WA_NO_START:-0}" != 1 ]; then "$D/wa" status || true; fi
