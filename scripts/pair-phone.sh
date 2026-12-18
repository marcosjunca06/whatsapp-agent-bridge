#!/usr/bin/env bash
# Usage: pair-phone.sh +<E164 number>  -> prints the 8-char pairing code (valid a few minutes).
# Does not link by itself; the account owner types the code in WhatsApp > Linked devices >
# Link a device > "Link with phone number instead".
D="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
[ -n "${1:-}" ] || { echo "usage: $0 +E164number"; exit 1; }
"$D/ensure-running.sh" >/dev/null
rm -f "$D/pairing_code.txt"; echo "$1" > "$D/pair_phone.txt"
for i in $(seq 1 45); do [ -s "$D/pairing_code.txt" ] && { cat "$D/pairing_code.txt"; exit 0; }; sleep 1; done
echo "no code yet; check $D/logs/supervisor.log"; exit 1
