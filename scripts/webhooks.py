"""Optional real-time webhooks and JSONL event log for the WhatsApp bridge.

Completely inactive (no thread, no DB access) unless one of these is set:
  <bridge dir>/webhooks.json   e.g. {"url": "https://example.com/hook", "secret": "...",
                                     "ignore_from_me": true, "chat_jids": [], "event_log": false,
                                     "poll_interval": 1.5}
  WA_WEBHOOK_URL               webhook URL (optional WA_WEBHOOK_SECRET)
  WA_EVENT_LOG=1               append events to <bridge dir>/logs/events.jsonl

New messages are detected by polling store/wacli.db read-only (rowid > last seen).
Webhook payloads are signed with HMAC-SHA256 in the X-WhatsApp-Signature-256 header
("sha256=<hex>") when a secret is configured. Failed POSTs are retried with backoff.
"""
import hashlib, hmac, json, os, sqlite3, threading, time, urllib.request, urllib.error

EVENT_LOG_MAX = 5 * 1024 * 1024


def load_config(bridge_dir):
    cfg = {}
    path = os.path.join(bridge_dir, "webhooks.json")
    if os.path.exists(path):
        try:
            with open(path) as f:
                cfg = json.load(f) or {}
        except Exception:
            cfg = {}
    if os.environ.get("WA_WEBHOOK_URL"):
        cfg.setdefault("url", os.environ["WA_WEBHOOK_URL"])
    if os.environ.get("WA_WEBHOOK_SECRET"):
        cfg.setdefault("secret", os.environ["WA_WEBHOOK_SECRET"])
    if os.environ.get("WA_EVENT_LOG", "").lower() in ("1", "true", "yes"):
        cfg["event_log"] = True
    if cfg.get("enabled") is False:
        return None
    if not cfg.get("url") and not cfg.get("event_log"):
        return None
    cfg.setdefault("ignore_from_me", True)
    cfg.setdefault("chat_jids", [])
    cfg.setdefault("poll_interval", 1.5)
    cfg.setdefault("max_retries", 4)
    return cfg


def sign(secret, body):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def post(url, payload, secret=None, timeout=10, max_retries=4, log=None):
    body = json.dumps(payload, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "whatsapp-agent-bridge/2"}
    if secret:
        headers["X-WhatsApp-Signature-256"] = sign(secret, body)
    delay = 1.0
    for attempt in range(max_retries + 1):
        try:
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if 200 <= r.status < 300:
                    return True
        except urllib.error.HTTPError as e:
            if 400 <= e.code < 500 and e.code != 429:
                if log:
                    log("webhook rejected: HTTP %s" % e.code)
                return False
        except Exception:
            pass
        if attempt < max_retries:
            time.sleep(delay)
            delay = min(delay * 2, 30)
    if log:
        log("webhook delivery failed after %d attempts" % (max_retries + 1))
    return False


def _iso(ts):
    try:
        import datetime
        return datetime.datetime.fromtimestamp(int(ts)).astimezone().isoformat(timespec="seconds")
    except Exception:
        return None


class Watcher(threading.Thread):
    def __init__(self, bridge_dir, cfg, log=None, stop_event=None, db_path=None):
        super().__init__(daemon=True, name="wa-webhooks")
        self.dir = bridge_dir
        self.cfg = cfg
        self.log = log or (lambda m: None)
        self.stop_event = stop_event or threading.Event()
        self.db_path = db_path or os.path.join(bridge_dir, "store", "wacli.db")
        self.state_path = os.path.join(bridge_dir, "logs", ".webhook_state.json")
        self.event_log = os.path.join(bridge_dir, "logs", "events.jsonl")
        self.last_rowid = None

    def _connect(self):
        con = sqlite3.connect("file:%s?mode=ro" % self.db_path, uri=True, timeout=2.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout = 2000")
        con.execute("PRAGMA query_only = ON")
        return con

    def _load_state(self, con):
        try:
            self.last_rowid = int(json.load(open(self.state_path))["last_rowid"])
            return
        except Exception:
            pass
        # First start: begin at the current end so history is not replayed.
        self.last_rowid = con.execute("SELECT COALESCE(MAX(rowid), 0) FROM messages").fetchone()[0]
        self._save_state()

    def _save_state(self):
        try:
            tmp = self.state_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"last_rowid": self.last_rowid}, f)
            os.replace(tmp, self.state_path)
        except Exception:
            pass

    def _append_event(self, ev):
        try:
            os.makedirs(os.path.dirname(self.event_log), exist_ok=True)
            if os.path.exists(self.event_log) and os.path.getsize(self.event_log) > EVENT_LOG_MAX:
                os.replace(self.event_log, self.event_log + ".1")
            with open(self.event_log, "a") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except Exception as e:
            self.log("event log error: %s" % e)

    def poll_once(self, con):
        rows = con.execute(
            """SELECT rowid, chat_jid, chat_name, msg_id, sender_jid, sender_name, ts, from_me, text, display_text,
                      media_caption, media_type, filename
                 FROM messages WHERE rowid > ? ORDER BY rowid ASC LIMIT 500""", (self.last_rowid,)).fetchall()
        n = 0
        for r in rows:
            self.last_rowid = r["rowid"]
            if self.cfg.get("ignore_from_me", True) and r["from_me"]:
                continue
            if self.cfg.get("chat_jids") and r["chat_jid"] not in self.cfg["chat_jids"]:
                continue
            ev = {
                "event": "message",
                "id": r["msg_id"], "chat_jid": r["chat_jid"], "chat_name": r["chat_name"],
                "sender_jid": r["sender_jid"], "sender_name": r["sender_name"],
                "timestamp": _iso(r["ts"]), "ts": r["ts"], "from_me": bool(r["from_me"]),
                "text": r["display_text"] or r["text"] or r["media_caption"],
                "media_type": r["media_type"], "filename": r["filename"],
            }
            n += 1
            if self.cfg.get("event_log"):
                self._append_event(ev)
            if self.cfg.get("url"):
                post(self.cfg["url"], ev, self.cfg.get("secret"), max_retries=int(self.cfg.get("max_retries", 4)), log=self.log)
        if rows:
            self._save_state()
        return n

    def run(self):
        self.log("webhooks: watcher started (url=%s, event_log=%s)" % ("set" if self.cfg.get("url") else "none", bool(self.cfg.get("event_log"))))
        con = None
        interval = float(self.cfg.get("poll_interval", 1.5))
        while not self.stop_event.is_set():
            try:
                if con is None:
                    if not os.path.exists(self.db_path):
                        self.stop_event.wait(interval); continue
                    con = self._connect()
                    self._load_state(con)
                self.poll_once(con)
            except sqlite3.Error as e:
                self.log("webhooks: db error: %s" % e)
                try:
                    con.close()
                except Exception:
                    pass
                con = None
            except Exception as e:
                self.log("webhooks: error: %s" % e)
            self.stop_event.wait(interval)
        try:
            if con:
                con.close()
        except Exception:
            pass


def start_if_configured(bridge_dir, log=None, stop_event=None):
    """Start the watcher thread only if configured; returns the thread or None."""
    cfg = load_config(bridge_dir)
    if not cfg:
        return None
    w = Watcher(bridge_dir, cfg, log=log, stop_event=stop_event)
    w.start()
    return w
