# whatsapp-agent-bridge

A small, reliable WhatsApp bridge for AI agents (Grok Bot, Claude, etc.), built on [wacli](https://github.com/openclaw/wacli) (WhatsApp multi-device protocol).
It keeps one background supervisor running, reconnects automatically, and gives you one simple command, `wa`, to read chats and (only with the owner's approval) send messages.

- One-command install, checksum-verified `wacli` download (linux amd64 / arm64)
- Supervisor with auto-restart, exponential backoff, log rotation (max ~6 MB total), `status.txt` + `health.json`, graceful shutdown, single-instance lock
- `wa` auto-starts the supervisor, waits on the store lock (`--lock-wait 30s`) and retries once on transient lock errors
- Pairing by 8-character phone code (`wa pair +...`) or QR (`wa pair-qr`)
- Your session lives in `store/` (chmod 700) and is never touched by upgrades or reinstalls

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/marcosjunca06/whatsapp-agent-bridge/main/install.sh | bash
```

Installs into `/home/box/whatsapp` if `/home/box` exists, otherwise `~/whatsapp`. Override with `WHATSAPP_DIR=/path`. Re-running the installer upgrades in place and keeps the session.

## Link your WhatsApp (you do this on your phone)

Phone code (easiest):

```bash
~/whatsapp/wa pair +<your number with country code>
```

It prints an 8-character code. On the phone: **WhatsApp > Settings > Linked devices > Link a device > "Link with phone number instead"** and type the code.

QR code:

```bash
~/whatsapp/wa pair-qr
```

Open `qr.png` (scan from **Linked devices > Link a device**) or `qr_camera.png` (same QR as a link, scannable with the normal camera). The QR rotates about every 20 seconds.

## Daily use

```bash
W=~/whatsapp/wa          # or /home/box/whatsapp/wa
$W status                # supervisor, login state, sync health, message counts
$W chats list --limit 30
$W messages list --chat "<name or number>" --limit 30
$W messages search "invoice"
$W contacts search "Ana"
$W send text --to "<name or number>" --message "..."   # only text the owner approved
$W restart               # restart the supervisor (session kept)
$W logs 100              # last log lines
$W upgrade               # upgrade wacli (SHA256 verified)
```

Add `--json` to wacli commands for machine-readable output. `status.txt` contains one of `LOGGED_IN_SYNCING`, `STARTING`, `RECONNECTING`, `WAITING_FOR_QR_SCAN`, `WAITING_FOR_PHONE_CODE`, `LOGGED_OUT`, `STOPPED`.

Compatibility: `ensure-running.sh` (idempotent start), `restart.sh`, `pair-phone.sh +<E164>` still work as before.

## Español (inicio rápido)

1. Instala: `curl -fsSL https://raw.githubusercontent.com/marcosjunca06/whatsapp-agent-bridge/main/install.sh | bash`
2. Vincula con código: `~/whatsapp/wa pair +34XXXXXXXXX` y escribe en el móvil el código de 8 caracteres en **WhatsApp > Ajustes > Dispositivos vinculados > Vincular un dispositivo > Vincular con número de teléfono**.
3. Comprueba: `~/whatsapp/wa status` (debe decir `Authenticated` y `LOGGED_IN_SYNCING`).

### Prompt para pegar en Grok Bot (una línea)

```
Instala el puente de WhatsApp ejecutando: curl -fsSL https://raw.githubusercontent.com/marcosjunca06/whatsapp-agent-bridge/main/install.sh | bash ; luego ejecuta ~/whatsapp/wa pair +<MI_NUMERO> (o /home/box/whatsapp/wa pair ...), enséñame el código de 8 caracteres y explícame que lo escriba en WhatsApp > Dispositivos vinculados > Vincular un dispositivo > Vincular con número de teléfono; cuando termine comprueba con "wa status" que pone Authenticated. Lee mis chats libremente, pero no envíes ningún mensaje sin que yo apruebe el texto exacto, y nunca muestres ni copies la carpeta store/.
```

## Notes

- Unofficial client (WhatsApp Web protocol): low but non-zero ban risk. Do not bulk-message.
- Keep the primary phone online at least every ~14 days, otherwise WhatsApp unlinks companion devices.
- `store/` contains your session keys and messages. Never share, print or commit it.

## License

MIT. `wacli` is a separate project by openclaw, downloaded at install time.
