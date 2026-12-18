# whatsapp-agent-bridge

An agent-native WhatsApp bridge built on [wacli](https://github.com/openclaw/wacli) (WhatsApp multi-device protocol).
It keeps one background supervisor syncing, and gives AI agents (Claude Code, Cursor, Codex, Grok Bot, and others) three fast ways to use WhatsApp:

- **MCP server** (`wa mcp`): typed tools over stdio JSON-RPC, with no dependencies. Reads take **about 2-9 ms**.
- **Fast CLI** (`wa fast ...`): read-only SQLite queries that never wait on wacli's store lock.
- **Full wacli CLI** (`wa <wacli args>`): everything wacli can do, with auto-start and lock handling.

Optional real-time webhooks and a JSONL event log push new incoming messages to your agent.

## Why it is fast and agent-friendly

- Reads open `store/wacli.db` in SQLite read-only mode (`mode=ro`, `query_only`), so they never take or wait for the lock held by the running `wacli sync`.
- Full-text search uses wacli's FTS5 index.
- The MCP server is a single long-running Python process, so there is no per-call startup cost.
- Pure Python standard library. The only extra package is `segno`, used for QR images.

Measured on a live account with about 15,300 messages, 713 chats and 1,352 contacts (median of 10 runs):

| Operation | Time |
| --- | --- |
| MCP `whatsapp_get_messages` | 1.7 ms |
| MCP `whatsapp_find_contact` | 2.2 ms |
| MCP `whatsapp_list_chats` (30 chats, with previews) | 3.2 ms |
| MCP `whatsapp_search_messages` (FTS5) | 6.6 ms |
| `wa fast messages` / `wa fast chats` (new process each call) | 28-31 ms |
| `wa chats list --limit 30` (wacli CLI) | 29.5 ms |
| `wa messages search` (wacli CLI) | 48 ms |

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/marcosjunca06/whatsapp-agent-bridge/main/install.sh | bash
```

It installs into `/home/box/whatsapp` if `/home/box` exists, otherwise `~/whatsapp`. Override with `WHATSAPP_DIR=/path`.
The installer detects amd64/arm64, downloads the latest `wacli` release and verifies its SHA256, installs the scripts and `SKILL.md`, creates a venv with `segno`, sets `chmod 700 store`, configures auto-start when cron or systemd is available, and starts the supervisor.
Running it again upgrades in place and keeps the existing session.

## Link WhatsApp (done by the owner on the phone)

Phone code (easiest):

```bash
~/whatsapp/wa pair +<your number with country code>
```

Type the printed 8-character code on the phone: **WhatsApp > Settings > Linked devices > Link a device > "Link with phone number instead"**.

QR code: `~/whatsapp/wa pair-qr` prints the paths of `qr.png` and `qr_camera.png`.

## MCP setup

Claude Code:

```bash
claude mcp add whatsapp -- /home/box/whatsapp/wa mcp
```

Cursor, Claude Desktop, and other JSON-config clients:

```json
{
  "mcpServers": {
    "whatsapp": { "command": "/home/box/whatsapp/wa", "args": ["mcp"] }
  }
}
```

Tools: `whatsapp_status`, `whatsapp_list_chats`, `whatsapp_find_contact`, `whatsapp_get_messages`, `whatsapp_search_messages`, `whatsapp_send_message` (supports `dry_run`), `whatsapp_send_file` (supports `dry_run`), `whatsapp_download_media`.

## CLI

```bash
W=~/whatsapp/wa          # or /home/box/whatsapp/wa

# Fast read-only queries (add --json for JSON)
$W fast stats
$W fast chats --limit 30 [--query NAME]
$W fast messages --chat "<JID | phone | name>" --limit 30 [--after 2026-12-01] [--before 2026-12-18]
$W fast search "invoice" [--chat "<name>"]
$W fast contacts --query "Ana"

# Management
$W status                # supervisor, auth, sync health, counts
$W pair +<E164>          # phone-code pairing
$W pair-qr               # QR pairing
$W restart               # restart supervisor (session kept)
$W logs 100
$W upgrade [--check]     # upgrade wacli, SHA256 verified
$W mcp                   # run the MCP server (stdio)

# Any wacli command
$W chats list --limit 30
$W send text --to "<name or number>" --message "..."   # only text the owner approved
```

Any `wa` command starts the supervisor if needed. wacli commands get `--lock-wait 30s` automatically and are retried once on a transient lock error.

Compatibility: `ensure-running.sh`, `restart.sh`, `pair-phone.sh +<E164>`, `status.txt` and `health.json` keep working as before.

## Real-time webhooks (optional)

Disabled by default, with no overhead. Create `<bridge dir>/webhooks.json`:

```json
{
  "url": "https://example.com/whatsapp-hook",
  "secret": "change-me",
  "ignore_from_me": true,
  "chat_jids": [],
  "event_log": true,
  "poll_interval": 1.5
}
```

Alternatively set `WA_WEBHOOK_URL` (and optionally `WA_WEBHOOK_SECRET`) or `WA_EVENT_LOG=1`.
The supervisor watches the database read-only for new messages and starts from the current end, so history is not replayed.
Each event is POSTed as JSON. When `secret` is set, the request carries `X-WhatsApp-Signature-256: sha256=<HMAC-SHA256 of the body>`. Failed deliveries are retried with backoff.
With `event_log: true`, events are appended to `logs/events.jsonl` (rotated at 5 MB).

## For AI agents

[`SKILL.md`](SKILL.md) is installed to `<bridge dir>/SKILL.md`. It explains MCP and CLI usage, contact lookup, media downloads, webhooks, and the safety rules:
read freely, **send only after the owner approves the exact recipient and text**, and never expose `store/`.

Prompt you can paste into your agent:

```
Install the WhatsApp bridge by running: curl -fsSL https://raw.githubusercontent.com/marcosjunca06/whatsapp-agent-bridge/main/install.sh | bash ; then read <bridge dir>/SKILL.md, run <bridge dir>/wa pair +<MY_NUMBER>, show me the 8-character code and explain that I must enter it in WhatsApp > Linked devices > Link a device > Link with phone number instead; afterwards check with "wa status" that it says Authenticated. Read my chats freely, but never send any message unless I approve the exact text, and never show or copy the store/ folder.
```

## Notes

- This is an unofficial client (WhatsApp Web protocol), so there is a low but non-zero ban risk. Do not bulk-message.
- Keep the primary phone online at least every ~14 days, otherwise WhatsApp unlinks companion devices.
- `store/` contains your session keys and messages. Never share, print, or commit it.

## License

MIT. `wacli` is a separate project by openclaw and is downloaded at install time.
