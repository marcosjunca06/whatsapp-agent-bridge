#!/usr/bin/env python3
"""Fast read-only access to the wacli message database (store/wacli.db).

Opens SQLite in read-only URI mode with query_only, so reads never take or wait
for wacli's store lock and finish in milliseconds.

CLI:  store_db.py <chats|messages|search|contacts|stats|resolve> [options] [--json]
"""
import datetime, json, os, sqlite3, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE_DIR = os.environ.get("WHATSAPP_DIR") or HERE
DB_PATH = os.path.join(BRIDGE_DIR, "store", "wacli.db")


class StoreError(Exception):
    pass


def connect(path=None):
    path = path or DB_PATH
    if not os.path.exists(path):
        raise StoreError("message database not found (is the account paired yet?)")
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=2.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout = 2000")
    con.execute("PRAGMA query_only = ON")
    return con


def iso(ts):
    if ts in (None, 0):
        return None
    try:
        return datetime.datetime.fromtimestamp(int(ts)).astimezone().isoformat(timespec="seconds")
    except Exception:
        return None


def parse_time(value):
    """Accept unix seconds, YYYY-MM-DD, or ISO datetime. Returns unix seconds or None."""
    if value in (None, ""):
        return None
    s = str(value).strip()
    if s.isdigit():
        v = int(s)
        return v // 1000 if v > 10**11 else v
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise StoreError("invalid time %r (use YYYY-MM-DD, ISO datetime, or unix seconds)" % value)
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return int(dt.timestamp())


def _tables(con):
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _has_fts(con):
    return "messages_fts" in _tables(con)


CONTACT_NAME = "COALESCE(NULLIF(a.alias,''), NULLIF(c.full_name,''), NULLIF(c.business_name,''), NULLIF(c.push_name,''), NULLIF(c.first_name,''), NULLIF(c.system_name,''))"


def _chat_name_expr(con):
    if "contact_aliases" in _tables(con):
        return "COALESCE(NULLIF(ch.name,''), %s, NULLIF(c.phone,''))" % CONTACT_NAME, True
    return "COALESCE(NULLIF(ch.name,''), COALESCE(NULLIF(c.full_name,''), NULLIF(c.push_name,'')), NULLIF(c.phone,''))", False


def chats(con, query=None, limit=30, include_archived=True):
    name_expr, aliases = _chat_name_expr(con)
    alias_join = "LEFT JOIN contact_aliases a ON a.jid = ch.jid" if aliases else ""
    sql = f"""
    SELECT ch.jid, ch.kind, {name_expr} AS name, ch.last_message_ts, ch.unread_count, ch.archived, ch.pinned,
           (SELECT COALESCE(NULLIF(m.display_text,''), NULLIF(m.text,''), NULLIF(m.media_caption,''),
                            CASE WHEN m.media_type IS NOT NULL THEN '[' || m.media_type || ']' END)
              FROM messages m WHERE m.chat_jid = ch.jid AND m.deleted_at IS NULL
              ORDER BY m.ts DESC, m.rowid DESC LIMIT 1) AS last_message,
           (SELECT m.from_me FROM messages m WHERE m.chat_jid = ch.jid AND m.deleted_at IS NULL
              ORDER BY m.ts DESC, m.rowid DESC LIMIT 1) AS last_from_me
      FROM chats ch
      LEFT JOIN contacts c ON c.jid = ch.jid
      {alias_join}
     WHERE 1=1
    """
    args = []
    if not include_archived:
        sql += " AND ch.archived = 0"
    if query:
        q = "%" + query.strip().lstrip("+") + "%"
        sql += f" AND ({name_expr} LIKE ? OR ch.jid LIKE ? OR c.phone LIKE ? OR c.push_name LIKE ? OR c.full_name LIKE ?)"
        args += [q, q, q, q, q]
    sql += " AND EXISTS (SELECT 1 FROM messages mx WHERE mx.chat_jid = ch.jid)"
    sql += " ORDER BY ch.pinned DESC, ch.last_message_ts DESC LIMIT ?"
    args.append(int(limit))
    out = []
    for r in con.execute(sql, args):
        lm = r["last_message"]
        out.append({
            "jid": r["jid"], "name": r["name"], "kind": r["kind"],
            "last_message_at": iso(r["last_message_ts"]), "last_message_ts": r["last_message_ts"],
            "last_message": (lm[:160] if isinstance(lm, str) else lm),
            "last_from_me": bool(r["last_from_me"]) if r["last_from_me"] is not None else None,
            "unread_count": r["unread_count"], "archived": bool(r["archived"]), "pinned": bool(r["pinned"]),
        })
    return out


def resolve_chat(con, chat):
    """Resolve a JID, phone number, or chat/contact name to candidate chats (best first)."""
    if not chat:
        raise StoreError("chat is required")
    s = chat.strip()
    if "@" in s:
        rows = con.execute("SELECT jid, name, kind FROM chats WHERE jid = ?", (s,)).fetchall()
        return [{"jid": s, "name": rows[0]["name"] if rows else None, "kind": rows[0]["kind"] if rows else None, "match": "jid"}]
    digits = s.lstrip("+").replace(" ", "").replace("-", "")
    cands = []
    if digits.isdigit() and len(digits) >= 6:
        for r in con.execute("SELECT jid, name, kind FROM chats WHERE jid LIKE ?", (digits + "@%",)):
            cands.append({"jid": r["jid"], "name": r["name"], "kind": r["kind"], "match": "phone"})
        for r in con.execute("SELECT jid FROM contacts WHERE phone = ?", (digits,)):
            if not any(c["jid"] == r["jid"] for c in cands):
                cands.append({"jid": r["jid"], "name": None, "kind": None, "match": "phone"})
        if cands:
            return cands
    name_expr, aliases = _chat_name_expr(con)
    alias_join = "LEFT JOIN contact_aliases a ON a.jid = ch.jid" if aliases else ""
    rows = con.execute(f"""SELECT ch.jid, {name_expr} AS name, ch.kind, ch.last_message_ts FROM chats ch
                           LEFT JOIN contacts c ON c.jid = ch.jid {alias_join}
                           WHERE {name_expr} = ? COLLATE NOCASE ORDER BY ch.last_message_ts DESC""", (s,)).fetchall()
    match = "exact_name"
    if not rows:
        rows = con.execute(f"""SELECT ch.jid, {name_expr} AS name, ch.kind, ch.last_message_ts FROM chats ch
                               LEFT JOIN contacts c ON c.jid = ch.jid {alias_join}
                               WHERE {name_expr} LIKE ? ORDER BY ch.last_message_ts DESC LIMIT 20""", ("%" + s + "%",)).fetchall()
        match = "partial_name"
    return [{"jid": r["jid"], "name": r["name"], "kind": r["kind"], "match": match} for r in rows]


def _msg_row(r):
    text = r["display_text"] or r["text"] or r["media_caption"]
    return {
        "id": r["msg_id"], "chat_jid": r["chat_jid"], "chat_name": r["chat_name"],
        "timestamp": iso(r["ts"]), "ts": r["ts"],
        "from_me": bool(r["from_me"]),
        "sender_jid": r["sender_jid"], "sender_name": r["sender_name"],
        "text": text,
        "media_type": r["media_type"], "filename": r["filename"],
        "media_downloaded": bool(r["local_path"]) if r["media_type"] else None,
        "quoted_msg_id": r["quoted_msg_id"],
        "edited": bool(r["edited"]), "revoked": bool(r["revoked"]),
    }


MSG_COLS = """m.msg_id, m.chat_jid, m.chat_name, m.ts, m.from_me, m.sender_jid, m.sender_name, m.text, m.display_text,
              m.media_caption, m.media_type, m.filename, m.local_path, m.quoted_msg_id, m.edited, m.revoked"""


def messages(con, chat, limit=30, before=None, after=None, include_deleted=False):
    cands = resolve_chat(con, chat)
    if not cands:
        raise StoreError("no chat matches %r" % chat)
    jids = [cands[0]["jid"]]
    ambiguous = len(cands) > 1 and cands[0]["match"] == "partial_name"
    sql = f"SELECT {MSG_COLS} FROM messages m WHERE m.chat_jid = ?"
    args = [jids[0]]
    if not include_deleted:
        sql += " AND m.deleted_at IS NULL"
    b, a = parse_time(before), parse_time(after)
    if b is not None:
        sql += " AND m.ts < ?"; args.append(b)
    if a is not None:
        sql += " AND m.ts >= ?"; args.append(a)
    sql += " ORDER BY m.ts DESC, m.rowid DESC LIMIT ?"
    args.append(int(limit))
    rows = [_msg_row(r) for r in con.execute(sql, args)]
    rows.reverse()  # chronological order
    res = {"chat": cands[0], "messages": rows}
    if ambiguous:
        res["note"] = "several chats partially match; showing the most recent one. Use a JID to be exact."
        res["other_matches"] = cands[1:10]
    return res


def _fts_query(q):
    toks = [t.replace('"', '') for t in q.split() if t.replace('"', '')]
    return " ".join('"%s"' % t for t in toks) if toks else None


def search(con, query, chat=None, limit=30, after=None, before=None):
    if not query or not query.strip():
        raise StoreError("query is required")
    where, args = [], []
    if chat:
        cands = resolve_chat(con, chat)
        if not cands:
            raise StoreError("no chat matches %r" % chat)
        where.append("m.chat_jid = ?"); args.append(cands[0]["jid"])
    a, b = parse_time(after), parse_time(before)
    if a is not None:
        where.append("m.ts >= ?"); args.append(a)
    if b is not None:
        where.append("m.ts < ?"); args.append(b)
    where.append("m.deleted_at IS NULL")
    engine = "like"
    rows = []
    fq = _fts_query(query)
    if _has_fts(con) and fq:
        try:
            sql = f"""SELECT {MSG_COLS} FROM messages_fts f JOIN messages m ON m.rowid = f.rowid
                      WHERE messages_fts MATCH ? AND {' AND '.join(where)}
                      ORDER BY m.ts DESC LIMIT ?"""
            rows = con.execute(sql, [fq] + args + [int(limit)]).fetchall()
            engine = "fts5"
        except sqlite3.OperationalError:
            rows = []
    if engine == "like":
        like = "%" + query.strip() + "%"
        sql = f"""SELECT {MSG_COLS} FROM messages m
                  WHERE (m.text LIKE ? OR m.display_text LIKE ? OR m.media_caption LIKE ? OR m.filename LIKE ?)
                  AND {' AND '.join(where)} ORDER BY m.ts DESC LIMIT ?"""
        rows = con.execute(sql, [like, like, like, like] + args + [int(limit)]).fetchall()
    return {"engine": engine, "results": [_msg_row(r) for r in rows]}


def contacts(con, query=None, limit=30):
    aliases = "contact_aliases" in _tables(con)
    alias_join = "LEFT JOIN contact_aliases a ON a.jid = c.jid" if aliases else ""
    name_expr = CONTACT_NAME if aliases else "COALESCE(NULLIF(c.full_name,''), NULLIF(c.business_name,''), NULLIF(c.push_name,''), NULLIF(c.first_name,''), NULLIF(c.system_name,''))"
    sql = f"""SELECT c.jid, c.phone, {name_expr} AS name, c.push_name, c.full_name, c.business_name
              FROM contacts c {alias_join} WHERE 1=1"""
    args = []
    if query:
        q = query.strip()
        digits = q.lstrip("+").replace(" ", "").replace("-", "")
        sql += f" AND ({name_expr} LIKE ? OR c.push_name LIKE ? OR c.full_name LIKE ? OR c.jid LIKE ?"
        args += ["%" + q + "%"] * 4
        if digits.isdigit():
            sql += " OR c.phone LIKE ?"; args.append("%" + digits + "%")
        sql += ")"
    sql += " ORDER BY name IS NULL, name COLLATE NOCASE LIMIT ?"
    args.append(int(limit))
    return [{"jid": r["jid"], "name": r["name"], "phone": r["phone"], "push_name": r["push_name"],
             "full_name": r["full_name"], "business_name": r["business_name"]} for r in con.execute(sql, args)]


def stats(con):
    s = {
        "messages": con.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
        "chats": con.execute("SELECT COUNT(*) FROM chats").fetchone()[0],
        "contacts": con.execute("SELECT COUNT(*) FROM contacts").fetchone()[0],
        "groups": con.execute("SELECT COUNT(*) FROM chats WHERE kind='group'").fetchone()[0],
        "fts5": _has_fts(con),
    }
    last = con.execute("SELECT MAX(ts) FROM messages").fetchone()[0]
    s["latest_message_ts"] = last
    s["latest_message_at"] = iso(last)
    return s


def _print_table(rows, cols):
    if not rows:
        print("(no results)"); return
    widths = {c: max(len(c), *(min(len(str(r.get(c) if r.get(c) is not None else "")), 60) for r in rows)) for c in cols}
    print("  ".join(c.upper().ljust(widths[c]) for c in cols))
    for r in rows:
        vals = []
        for c in cols:
            v = r.get(c); v = "" if v is None else str(v).replace("\n", " ")
            vals.append((v[:57] + "..." if len(v) > 60 else v).ljust(widths[c]))
        print("  ".join(vals))


class _Args:
    pass


def parse_args(argv):
    """Minimal argparse-free parser (argparse costs ~8 ms of startup)."""
    a = _Args()
    a.cmd = None; a.rest = []; a.query = None; a.chat = None; a.limit = 30
    a.before = None; a.after = None; a.json = False; a.db = None
    opts = {"--query": "query", "-q": "query", "--chat": "chat", "-c": "chat", "--limit": "limit",
            "-n": "limit", "--before": "before", "--after": "after", "--db": "db"}
    i = 0
    while i < len(argv):
        x = argv[i]
        if x in ("-h", "--help"):
            print(__doc__.strip())
            print("commands: chats [--query Q] | messages --chat C [--before T] [--after T] | search Q [--chat C] | contacts [--query Q] | stats | resolve C\noptions: --limit N, --json")
            sys.exit(0)
        if x == "--json":
            a.json = True
        elif x in opts:
            if i + 1 >= len(argv):
                raise StoreError("%s needs a value" % x)
            setattr(a, opts[x], argv[i + 1]); i += 1
        elif x.startswith("--") and "=" in x and x.split("=", 1)[0] in opts:
            k, v = x.split("=", 1); setattr(a, opts[k], v)
        elif x.startswith("-") and len(x) > 1 and not x[1:].isdigit():
            raise StoreError("unknown option %s" % x)
        elif a.cmd is None:
            a.cmd = x
        else:
            a.rest.append(x)
        i += 1
    if a.cmd not in ("chats", "messages", "search", "contacts", "stats", "resolve"):
        raise StoreError("usage: wa fast <chats|messages|search|contacts|stats|resolve> [options]")
    try:
        a.limit = int(a.limit)
    except ValueError:
        raise StoreError("--limit must be an integer")
    return a


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        a = parse_args(argv)
    except StoreError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    t0 = time.perf_counter()
    try:
        con = connect(a.db)
        positional = " ".join(a.rest).strip() or None
        if a.cmd == "chats":
            res = chats(con, a.query or positional, a.limit)
        elif a.cmd == "messages":
            chat = a.chat or positional
            res = messages(con, chat, a.limit, a.before, a.after)
        elif a.cmd == "search":
            res = search(con, a.query or positional, a.chat, a.limit, a.after, a.before)
        elif a.cmd == "contacts":
            res = contacts(con, a.query or positional, a.limit)
        elif a.cmd == "resolve":
            res = resolve_chat(con, a.chat or positional)
        else:
            res = stats(con)
    except (StoreError, sqlite3.Error) as e:
        err = {"error": str(e)}
        print(json.dumps(err) if a.json else "error: %s" % e, file=sys.stdout if a.json else sys.stderr)
        return 1
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if a.cmd == "chats":
        _print_table(res, ["last_message_at", "kind", "name", "jid", "unread_count", "last_message"])
    elif a.cmd == "messages":
        c = res["chat"]
        print("# %s (%s)" % (c.get("name") or "", c["jid"]))
        _print_table([dict(m, who=("me" if m["from_me"] else (m["sender_name"] or m["sender_jid"]))) for m in res["messages"]],
                     ["timestamp", "who", "text", "media_type", "id"])
        if res.get("note"):
            print("note: " + res["note"])
    elif a.cmd == "search":
        _print_table([dict(m, who=("me" if m["from_me"] else (m["sender_name"] or m["sender_jid"]))) for m in res["results"]],
                     ["timestamp", "chat_name", "who", "text", "id"])
    elif a.cmd in ("contacts", "resolve"):
        _print_table(res, ["name", "phone", "jid"] if a.cmd == "contacts" else ["name", "jid", "kind", "match"])
    else:
        for k, v in res.items():
            print("%-18s %s" % (k, v))
    if os.environ.get("WA_TIMING"):
        print("(%.1f ms)" % ((time.perf_counter() - t0) * 1000), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
