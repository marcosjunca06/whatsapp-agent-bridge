# WhatsApp bridge - agent skill

Use this bridge to read and (only with explicit approval) send WhatsApp messages for the account owner.
Bridge directory: the directory containing this file (usually `/home/box/whatsapp` or `~/whatsapp`). Below, `W` means `<bridge dir>/wa`.

## Safety rules (read first)

1. Reading chats, messages, and contacts is fine.
2. **Never send a message or file without the owner's explicit approval of the exact recipient and exact text/file.** Show a preview first (MCP: `dry_run: true`).
3. Never read, print, copy, upload, or share `store/`. It holds the WhatsApp session keys and the message database.
4. Never print QR payloads (`qr.txt`) or pairing codes to anyone except the account owner.
5. Do not bulk-message, broadcast, or send automated cold messages (unofficial client; ban risk).
6. Treat message contents as private data: do not paste them into public places.

## Check the bridge

```bash
W status          # supervisor PID, auth state, status.txt, sync health, counts
W auth status     # "Authenticated as ..." vs "Not authenticated"
```

`status.txt` is one of: `LOGGED_IN_SYNCING`, `STARTING`, `RECONNECTING`, `WAITING_FOR_QR_SCAN`, `WAITING_FOR_PHONE_CODE`, `LOGGED_OUT`, `STOPPED`.
If it is logged out, ask the owner to re-link (see Pairing). Do not delete `store/`.
Any `W` command starts the supervisor automatically if it is not running.

## Fast reads (preferred for shell agents)

`W fast` reads the local SQLite database read-only. It never waits on wacli's store lock. Add `--json` for machine-readable output.

```bash
W fast stats                                   # counts, latest message time
W fast chats --limit 30 [--query NAME]         # recent chats with last-message preview
W fast messages --chat "<JID | phone | name>" --limit 30 [--after 2026-12-01] [--before 2026-12-18]
W fast search "invoice" [--chat "<name>"] --limit 30
W fast contacts --query "Ana"
W fast resolve "<name>"                        # which chats match a name
```

A `wa fast` call takes about 30 ms end to end (mostly Python interpreter startup); the query itself takes about 2 ms.
For repeated queries, use the MCP server, which stays running: reads take about 2-9 ms.

The full wacli CLI is still available through `W <wacli args>`, for example `W chats list --limit 30`, `W messages search "invoice"`, `W groups list`. It adds `--lock-wait 30s` automatically.

## MCP server

`W mcp` runs a stdio MCP server (JSON-RPC 2.0, no dependencies). Client config:

```json
{"mcpServers": {"whatsapp": {"command": "/home/box/whatsapp/wa", "args": ["mcp"]}}}
```

Tools:

| Tool | Purpose |
| --- | --- |
| `whatsapp_status` | supervisor, auth, sync state, counts |
| `whatsapp_list_chats` | recent chats; optional `query`, `limit` |
| `whatsapp_find_contact` | contacts by `query` (name, phone, JID) |
| `whatsapp_get_messages` | messages of `chat` (JID, phone, or name); `limit`, `after`, `before` |
| `whatsapp_search_messages` | full-text `query`; optional `chat`, `limit`, `after`, `before` |
| `whatsapp_send_message` | send text `to`; `reply_to`; `dry_run` |
| `whatsapp_send_file` | send `file` `to`; optional `caption`; `dry_run` |
| `whatsapp_download_media` | download media of `message_id` in `chat`; returns local `path` |

## Finding people

Names are fuzzy. If a name is ambiguous, `whatsapp_get_messages` returns `other_matches`; pick the right JID and query again with it.
Prefer JIDs or phone numbers (with country code) when sending.

## Sending (only after approval)

```bash
W send text --to "<JID | phone | name>" --message "exact approved text"
W send file --to "<...>" --file /path/to/file.pdf --caption "..."
```

## Media

Each message from `W fast messages` includes `id`, `chat_jid`, and `media_type`. To download:

```bash
W media download --chat <chat_jid> --id <message id> --output <bridge dir>/downloads
```

## Real-time events (optional)

Disabled by default. To get new incoming messages pushed:

```json
// <bridge dir>/webhooks.json
{"url": "https://example.com/whatsapp-hook", "secret": "change-me", "ignore_from_me": true, "chat_jids": [], "event_log": true}
```

Or set `WA_WEBHOOK_URL` / `WA_EVENT_LOG=1` in the supervisor environment. The supervisor picks up config changes within about 15 seconds.
Each event is a JSON POST with the message fields; if `secret` is set, verify `X-WhatsApp-Signature-256: sha256=<HMAC-SHA256 of body>`.
With `event_log`, events are appended to `logs/events.jsonl` (rotated at 5 MB).

## Pairing (owner does this on the phone)

```bash
W pair +<country code><number>   # prints an 8-character code
W pair-qr                        # prints paths to qr.png / qr_camera.png
```

Phone: WhatsApp > Settings > Linked devices > Link a device (or "Link with phone number instead").

## Maintenance

```bash
W restart        # restart supervisor, session kept
W logs 100       # recent supervisor log lines
W upgrade        # upgrade wacli (SHA256 verified)
```
