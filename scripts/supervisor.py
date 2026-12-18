#!/usr/bin/env python3
"""WhatsApp bridge supervisor (wacli).

Keeps "wacli sync --follow" alive while the account is paired. When it is not
paired, offers QR pairing (qr.png / qr_camera.png) or phone-code pairing
(write the +E164 number to pair_phone.txt, e.g. via "wa pair +...").

Files written next to this script (the bridge directory):
  status.txt         LOGGED_IN_SYNCING | STARTING | RECONNECTING | WAITING_FOR_QR_SCAN |
                     WAITING_FOR_PHONE_CODE | LOGGED_OUT | STOPPED   (+ timestamp)
  health.json        machine-readable health: pids, uptime, last connect, reconnects...
  supervisor.pid     pid of this supervisor
  qr.png, qr_camera.png, qr.txt, pairing_code.txt   only while pairing
Environment override: WHATSAPP_DIR (bridge dir). The store is always <dir>/store.
"""
import datetime, fcntl, json, os, re, signal, subprocess, sys, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import webhooks
except Exception:  # optional component
    webhooks = None

D = os.environ.get("WHATSAPP_DIR") or os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(D, "store")  # always the bridge store; never inherit a stray WACLI_STORE_DIR
WACLI = os.path.join(D, "bin", "wacli")
LOG = os.path.join(D, "logs", "supervisor.log")
LOG_MAX = int(os.environ.get("WA_LOG_MAX_BYTES", 2 * 1024 * 1024))
LOG_KEEP = 2
ENV = dict(os.environ, WACLI_STORE_DIR=STORE)
BACKOFF_MIN, BACKOFF_MAX, STABLE_RUN = 3, 300, 120

state = {
    "state": "STARTING", "supervisor_pid": os.getpid(), "child_pid": None, "mode": None,
    "started_at": None, "last_connected_at": None, "last_disconnected_at": None,
    "last_exit_at": None, "last_exit_code": None, "reconnect_count": 0,
    "consecutive_failures": 0, "next_retry_in_s": 0, "authenticated": None,
}
child = None
stopping = False
started_mono = time.monotonic()
_version = None


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def rotate_log():
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > LOG_MAX:
            for i in range(LOG_KEEP, 0, -1):
                src = LOG if i == 1 else "%s.%d" % (LOG, i - 1)
                if os.path.exists(src):
                    os.replace(src, "%s.%d" % (LOG, i))
    except Exception:
        pass


def log(msg):
    rotate_log()
    line = "%s %s\n" % (now(), msg)
    try:
        with open(LOG, "a") as f:
            f.write(line)
    except Exception:
        pass
    if sys.stdout.isatty():
        sys.stdout.write(line); sys.stdout.flush()


def write_atomic(path, text):
    tmp = "%s.tmp%d" % (path, os.getpid())
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def health():
    global _version
    if _version is None:
        try:
            _version = subprocess.run([WACLI, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:
            _version = "unknown"
    h = dict(state)
    h["updated_at"] = now()
    h["uptime_s"] = int(time.monotonic() - started_mono)
    h["wacli_version"] = _version
    try:
        write_atomic(os.path.join(D, "health.json"), json.dumps(h, indent=2) + "\n")
    except Exception as e:
        log("health write error: %s" % e)


def set_state(s):
    if state["state"] != s:
        state["state"] = s
        write_atomic(os.path.join(D, "status.txt"),
                     "%s\n%s\n" % (s, datetime.datetime.now().isoformat(timespec="seconds")))
    health()


def authed():
    try:
        r = subprocess.run([WACLI, "auth", "status", "--json", "--lock-wait", "30s"], env=ENV,
                           capture_output=True, text=True, timeout=60)
        ok = bool(json.loads(r.stdout)["data"]["authenticated"])
        state["authenticated"] = ok
        return ok
    except Exception as e:
        log("auth status error: %s" % e)
        return None


def phone_req():
    p = os.path.join(D, "pair_phone.txt")
    try:
        if os.path.exists(p) and time.time() - os.path.getmtime(p) < 600:
            return open(p).read().strip() or None
    except Exception:
        pass
    return None


def write_qr(payload):
    try:
        import segno
        segno.make(payload, error="m").save(os.path.join(D, "qr.png"), scale=10, border=4)
        segno.make("https://wa.me/settings/linked_devices#" + payload, error="m").save(
            os.path.join(D, "qr_camera.png"), scale=10, border=4)
    except Exception as e:
        log("qr image error: %s" % e)
    write_atomic(os.path.join(D, "qr.txt"), payload)
    log("new QR written")


def cleanup_pairing_files():
    for f in ("qr.png", "qr_camera.png", "qr.txt", "pairing_code.txt"):
        try:
            os.remove(os.path.join(D, f))
        except FileNotFoundError:
            pass


def handle_line(line, mode):
    m = re.search(r"linked_devices#(2@\S+)", line) or re.match(r"^(2@\S+)$", line)
    if m:
        write_qr(m.group(1)); set_state("WAITING_FOR_QR_SCAN"); return
    m = re.search(r"Pairing code for \S+: (\S+)", line)
    if m:
        write_atomic(os.path.join(D, "pairing_code.txt"), m.group(1) + "\n")
        set_state("WAITING_FOR_PHONE_CODE"); log("pairing code generated"); return
    if re.search(r"(^|\s)Connected\.", line):
        state["last_connected_at"] = now()
        if mode == "sync":
            state["consecutive_failures"] = 0
            set_state("LOGGED_IN_SYNCING")
    elif re.search(r"(^|\s)Disconnected\.", line):
        state["last_disconnected_at"] = now()
        state["reconnect_count"] += 1
        if mode == "sync":
            set_state("RECONNECTING")
    if mode == "sync" or "uthenticated" in line or "paired" in line.lower() or "rror" in line:
        log("wacli: " + line[:300])


def run(args, mode):
    """Run wacli once; returns seconds it ran."""
    global child
    log("start " + mode)
    state["mode"] = mode
    t0 = time.monotonic()
    child = subprocess.Popen([WACLI] + args, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1)
    state["child_pid"] = child.pid
    health()

    def reader(p=child, m=mode):
        try:
            for line in p.stdout:
                handle_line(line.rstrip(), m)
        except Exception as e:
            log("reader error: %s" % e)
    threading.Thread(target=reader, daemon=True).start()

    want_phone = phone_req()
    last_health = time.monotonic()
    while child.poll() is None:
        time.sleep(1)
        if stopping:
            break
        if mode in ("qr", "phone"):
            if phone_req() != (want_phone if mode == "phone" else None):
                log("pairing request changed; switching mode")
                child.terminate(); break
        if time.monotonic() - last_health > 60:
            health(); last_health = time.monotonic()
    if child.poll() is None:
        try:
            child.terminate(); child.wait(timeout=15)
        except Exception:
            child.kill()
    try:
        child.wait(timeout=10)
    except Exception:
        child.kill()
    rc = child.returncode
    state["child_pid"] = None
    state["last_exit_at"] = now(); state["last_exit_code"] = rc
    child = None
    log("exit %s rc=%s" % (mode, rc))
    return time.monotonic() - t0


def on_term(signum, frame):
    global stopping
    stopping = True


def interruptible_sleep(secs):
    end = time.monotonic() + secs
    while not stopping and time.monotonic() < end:
        time.sleep(0.5)



def webhook_manager(stop_evt):
    """Start/stop the optional webhook watcher when configuration appears or disappears.
    Idle when unconfigured: only checks for webhooks.json / env vars every 15 s."""
    watcher = None
    snapshot = None
    while not stop_evt.is_set() and not stopping:
        try:
            cfg = webhooks.load_config(D)
            snap = json.dumps(cfg, sort_keys=True) if cfg else None
            if snap != snapshot:
                if watcher is not None:
                    watcher.stop_flag.set(); watcher = None
                    log("webhooks: configuration removed or changed")
                if cfg:
                    ev = threading.Event()
                    watcher = webhooks.Watcher(D, cfg, log=log, stop_event=ev)
                    watcher.stop_flag = ev
                    watcher.start()
                snapshot = snap
        except Exception as e:
            log("webhooks: manager error: %s" % e)
        stop_evt.wait(15)
    if watcher is not None:
        watcher.stop_flag.set()


def main():
    os.makedirs(os.path.join(D, "logs"), exist_ok=True)
    os.makedirs(STORE, exist_ok=True)
    try:
        os.chmod(STORE, 0o700)
    except Exception:
        pass
    lockf = open(os.path.join(D, ".supervisor.lock"), "w")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("supervisor already running", file=sys.stderr); sys.exit(0)
    write_atomic(os.path.join(D, "supervisor.pid"), "%d\n" % os.getpid())
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    state["started_at"] = now()
    log("supervisor started pid=%d" % os.getpid())
    wh_stop = threading.Event()
    if webhooks is not None:
        threading.Thread(target=webhook_manager, args=(wh_stop,), daemon=True, name="wa-webhook-manager").start()
    backoff = BACKOFF_MIN
    while not stopping:
        a = authed()
        if a is None:  # transient error checking auth: retry soon, don't switch to pairing
            interruptible_sleep(5); continue
        if a:
            cleanup_pairing_files()
            if state["state"] not in ("LOGGED_IN_SYNCING", "RECONNECTING"):
                set_state("STARTING")
            ran = run(["sync", "--follow", "--max-reconnect", "0", "--max-db-size", "5GB"], "sync")
            if stopping:
                break
            if ran >= STABLE_RUN:
                backoff = BACKOFF_MIN
                state["consecutive_failures"] = 0
            else:
                state["consecutive_failures"] += 1
            if authed() is False:
                set_state("LOGGED_OUT"); backoff = BACKOFF_MIN; continue
            state["next_retry_in_s"] = backoff
            set_state("RECONNECTING")
            log("sync stopped after %ds; restarting in %ds" % (int(ran), backoff))
            interruptible_sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)
        else:
            ph = phone_req()
            if ph:
                run(["auth", "--phone", ph, "--qr-format", "text", "--follow", "--idle-exit", "5m"], "phone")
            else:
                run(["auth", "--qr-format", "text", "--follow", "--idle-exit", "5m"], "qr")
            if not stopping:
                interruptible_sleep(3)
    wh_stop.set()
    log("supervisor stopping")
    set_state("STOPPED")
    try:
        os.remove(os.path.join(D, "supervisor.pid"))
    except FileNotFoundError:
        pass


if __name__ == "__main__":
    main()
