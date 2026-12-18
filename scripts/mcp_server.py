#!/usr/bin/env python3
"""Zero-dependency MCP server (stdio, JSON-RPC 2.0) for the WhatsApp bridge.

Reads come straight from the local SQLite DB (read-only, milliseconds).
Sends and media downloads go through the 'wa' wrapper around wacli.
Never write anything except JSON-RPC frames to stdout.
"""
import json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE_DIR = os.environ.get("WHATSAPP_DIR") or HERE
os.environ["WHATSAPP_DIR"] = BRIDGE_DIR
sys.path.insert(0, HERE)
import store_db  # noqa: E402

SERVER_NAME = "whatsapp-agent-bridge"
SERVER_VERSION = "2.0.0"
SUPPORTED_PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"]
WA = os.path.join(BRIDGE_DIR, "wa")

INSTRUCTIONS = (
    "WhatsApp bridge. Read freely with the read tools. Before any send (whatsapp_send_message / "
    "whatsapp_send_file), show the exact recipient and content to the account owner and send only after "
    "explicit approval; use dry_run=true to preview. Never read, print, or share the store/ directory."
)

TOOLS = [
    {"name": "whatsapp_status",
     "description": "Bridge health: supervisor state, authentication, sync state, message/chat counts.",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True}},
    {"name": "whatsapp_list_chats",
     "description": "List recent chats (name, JID, last message time and preview, unread count). Instant read-only DB query.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Optional filter by chat/contact name, phone or JID"},
         "limit": {"type": "integer", "default": 30}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "whatsapp_find_contact",
     "description": "Find contacts by name, phone number or JID. Instant read-only DB query.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string"}, "limit": {"type": "integer", "default": 30}}, "required": ["query"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "whatsapp_get_messages",
     "description": "Get messages of one chat, by chat JID, phone number, or chat/contact name (fuzzy). Chronological order. Instant read-only DB query.",
     "inputSchema": {"type": "object", "properties": {
         "chat": {"type": "string", "description": "Chat JID, phone number, or chat/contact name"},
         "limit": {"type": "integer", "default": 30},
         "after": {"type": "string", "description": "Only messages at/after this time (YYYY-MM-DD, ISO datetime, or unix seconds)"},
         "before": {"type": "string", "description": "Only messages before this time"}}, "required": ["chat"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "whatsapp_search_messages",
     "description": "Full-text search across messages (FTS5), optionally restricted to one chat and time range.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string"},
         "chat": {"type": "string", "description": "Optional chat JID, phone or name"},
         "limit": {"type": "integer", "default": 30},
         "after": {"type": "string"}, "before": {"type": "string"}}, "required": ["query"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "whatsapp_send_message",
     "description": "Send a text message. ONLY after the account owner approved the exact recipient and text. Set dry_run=true to preview without sending.",
     "inputSchema": {"type": "object", "properties": {
         "to": {"type": "string", "description": "Recipient JID, phone number, or contact/group/chat name"},
         "message": {"type": "string"},
         "reply_to": {"type": "string", "description": "Optional message ID to quote"},
         "dry_run": {"type": "boolean", "default": False}}, "required": ["to", "message"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "whatsapp_send_file",
     "description": "Send a local file (image, video, audio, document). ONLY after the account owner approved it. Set dry_run=true to preview.",
     "inputSchema": {"type": "object", "properties": {
         "to": {"type": "string"}, "file": {"type": "string", "description": "Absolute path to the file"},
         "caption": {"type": "string"}, "dry_run": {"type": "boolean", "default": False}}, "required": ["to", "file"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "whatsapp_download_media",
     "description": "Download media of a message and return the local file path.",
     "inputSchema": {"type": "object", "properties": {
         "chat": {"type": "string", "description": "Chat JID (preferred), phone, or chat name"},
         "message_id": {"type": "string"}}, "required": ["chat", "message_id"]},
     "annotations": {"readOnlyHint": False}},
]


def run_wa(args, timeout=180):
    p = subprocess.run([WA] + args, capture_output=True, text=True, timeout=timeout,
                       env=dict(os.environ, WHATSAPP_DIR=BRIDGE_DIR))
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def tool_status(_):
    out = {}
    try:
        out["status"] = open(os.path.join(BRIDGE_DIR, "status.txt")).read().split("\n")[0]
    except Exception:
        out["status"] = None
    try:
        out["health"] = json.load(open(os.path.join(BRIDGE_DIR, "health.json")))
    except Exception:
        out["health"] = None
    running = False
    try:
        pid = int(open(os.path.join(BRIDGE_DIR, "supervisor.pid")).read().strip())
        os.kill(pid, 0); running = True
        out["supervisor_pid"] = pid
    except Exception:
        pass
    out["supervisor_running"] = running
    env_ro = None
    rc, so, se = run_wa(["--read-only", "auth", "status", "--json"], timeout=60)
    try:
        d = json.loads(so).get("data", {})
        out["authenticated"] = bool(d.get("authenticated"))
    except Exception:
        out["authenticated"] = None
    try:
        out["store"] = store_db.stats(store_db.connect())
    except Exception as e:
        out["store_error"] = str(e)
    return out


def _int(v, default):
    try:
        return max(1, min(int(v), 1000))
    except Exception:
        return default


def tool_list_chats(a):
    return store_db.chats(store_db.connect(), a.get("query"), _int(a.get("limit"), 30))


def tool_find_contact(a):
    if not a.get("query"):
        raise store_db.StoreError("query is required")
    return store_db.contacts(store_db.connect(), a.get("query"), _int(a.get("limit"), 30))


def tool_get_messages(a):
    return store_db.messages(store_db.connect(), a.get("chat"), _int(a.get("limit"), 30), a.get("before"), a.get("after"))


def tool_search(a):
    return store_db.search(store_db.connect(), a.get("query"), a.get("chat"), _int(a.get("limit"), 30),
                           a.get("after"), a.get("before"))


def _resolve_for_send(to):
    try:
        return store_db.resolve_chat(store_db.connect(), to)[:5]
    except Exception:
        return []


def tool_send_message(a):
    to, msg = a.get("to"), a.get("message")
    if not to or msg in (None, ""):
        raise store_db.StoreError("to and message are required")
    if a.get("dry_run"):
        return {"dry_run": True, "would_send": {"to": to, "message": msg, "reply_to": a.get("reply_to")},
                "resolved_candidates": _resolve_for_send(to)}
    args = ["send", "text", "--to", to, "--message", msg, "--json"]
    if a.get("reply_to"):
        args += ["--reply-to", a["reply_to"]]
    rc, so, se = run_wa(args)
    return _cmd_result(rc, so, se)


def tool_send_file(a):
    to, f = a.get("to"), a.get("file")
    if not to or not f:
        raise store_db.StoreError("to and file are required")
    if not os.path.isfile(f):
        raise store_db.StoreError("file not found: %s" % f)
    if a.get("dry_run"):
        return {"dry_run": True, "would_send": {"to": to, "file": f, "caption": a.get("caption")},
                "resolved_candidates": _resolve_for_send(to)}
    args = ["send", "file", "--to", to, "--file", f, "--json"]
    if a.get("caption"):
        args += ["--caption", a["caption"]]
    rc, so, se = run_wa(args, timeout=600)
    return _cmd_result(rc, so, se)


def tool_download_media(a):
    chat, mid = a.get("chat"), a.get("message_id")
    if not chat or not mid:
        raise store_db.StoreError("chat and message_id are required")
    cands = store_db.resolve_chat(store_db.connect(), chat)
    if not cands:
        raise store_db.StoreError("no chat matches %r" % chat)
    jid = cands[0]["jid"]
    outdir = os.path.join(BRIDGE_DIR, "downloads")
    os.makedirs(outdir, exist_ok=True)
    rc, so, se = run_wa(["media", "download", "--chat", jid, "--id", mid, "--output", outdir, "--json"], timeout=600)
    res = _cmd_result(rc, so, se)
    res["chat_jid"] = jid
    data = res.get("result")
    if isinstance(data, dict):
        d = data.get("data", data)
        if isinstance(d, dict):
            for k in ("path", "file", "local_path", "output"):
                if d.get(k):
                    res["path"] = d[k]; break
    if "path" not in res:
        try:
            row = store_db.connect().execute("SELECT local_path FROM messages WHERE chat_jid=? AND msg_id=?", (jid, mid)).fetchone()
            if row and row[0]:
                res["path"] = row[0]
        except Exception:
            pass
    return res


def _cmd_result(rc, so, se):
    res = {"ok": rc == 0}
    try:
        res["result"] = json.loads(so)
    except Exception:
        if so:
            res["output"] = so[:4000]
    if rc != 0 and se:
        res["error"] = se[:4000]
    return res


HANDLERS = {
    "whatsapp_status": tool_status,
    "whatsapp_list_chats": tool_list_chats,
    "whatsapp_find_contact": tool_find_contact,
    "whatsapp_get_messages": tool_get_messages,
    "whatsapp_search_messages": tool_search,
    "whatsapp_send_message": tool_send_message,
    "whatsapp_send_file": tool_send_file,
    "whatsapp_download_media": tool_download_media,
}


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def reply(id_, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": id_}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    send(msg)


def handle(req):
    method = req.get("method")
    id_ = req.get("id")
    is_notification = "id" not in req
    params = req.get("params") or {}
    if method == "initialize":
        want = params.get("protocolVersion")
        ver = want if want in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[-1]
        return reply(id_, {"protocolVersion": ver, "capabilities": {"tools": {"listChanged": False}},
                           "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                           "instructions": INSTRUCTIONS})
    if is_notification:
        return
    if method == "ping":
        return reply(id_, {})
    if method == "tools/list":
        return reply(id_, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        fn = HANDLERS.get(name)
        if not fn:
            return reply(id_, error={"code": -32602, "message": "unknown tool: %s" % name})
        t0 = time.perf_counter()
        try:
            result = fn(args)
            payload = {"result": result, "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)}
            is_err = isinstance(result, dict) and result.get("ok") is False
        except Exception as e:
            payload = {"error": str(e)}
            is_err = True
        return reply(id_, {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                           "isError": bool(is_err)})
    return reply(id_, error={"code": -32601, "message": "method not found: %s" % method})


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        if isinstance(req, list):
            for r in req:
                handle(r)
        else:
            try:
                handle(req)
            except Exception as e:
                if "id" in req:
                    reply(req.get("id"), error={"code": -32603, "message": str(e)})


if __name__ == "__main__":
    main()
