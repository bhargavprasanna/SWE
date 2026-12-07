"""Durable storage so nothing is lost when the host restarts.

WHY THIS EXISTS
Render's free web services have a temporary disk: every restart, redeploy or "spin down after
15 minutes idle" wipes it. The app keeps accounts, trained models and results on that disk, so a
user could register, close the page, come back later and find the account gone.

HOW IT WORKS
The app still works on fast local files (SQLite + model files). When the environment variable
DATABASE_URL points to a free Postgres database (Neon, Supabase, ...), every change is also copied
to that database, and on start-up everything is restored from it before the app serves a request.
Without DATABASE_URL the app behaves exactly as before (local files only), which is fine for
running on your own computer or on a server with a permanent disk.

The copy is deliberately NOT written into the GitHub repository: it holds password hashes and
company data, and committing that to a repo (especially a public one) would expose it.
"""
import os, sys, time, zlib, sqlite3, tempfile, threading
from pathlib import Path


class Store:
    """Tiny key -> bytes store on Postgres. One connection, reconnects when the host drops it."""
    def __init__(self, url):
        import psycopg2                                            # imported lazily: only needed when DATABASE_URL is set
        self._pg, self.url, self._c, self._lk = psycopg2, url, None, threading.RLock()
        self._run(lambda c: c.execute("CREATE TABLE IF NOT EXISTS churn_store(key TEXT PRIMARY KEY, data BYTEA NOT NULL, updated TIMESTAMPTZ DEFAULT now())"))

    def _run(self, fn):
        with self._lk:
            for attempt in (1, 2, 3):
                try:
                    if self._c is None or self._c.closed:
                        self._c = self._pg.connect(self.url, connect_timeout=15); self._c.autocommit = True
                    with self._c.cursor() as cur: return fn(cur)
                except (self._pg.OperationalError, self._pg.InterfaceError):
                    try: self._c and self._c.close()
                    except Exception: pass
                    self._c = None
                    if attempt == 3: raise
                    time.sleep(0.5 * attempt)

    def keys(self): return self._run(lambda c: (c.execute("SELECT key FROM churn_store"), [r[0] for r in c.fetchall()])[1])
    def get(self, key):
        def f(c): c.execute("SELECT data FROM churn_store WHERE key=%s", (key,)); r = c.fetchone(); return bytes(r[0]) if r else None
        d = self._run(f); return zlib.decompress(d) if d is not None else None
    def put(self, key, data):
        z = zlib.compress(data, 6)
        self._run(lambda c: c.execute("INSERT INTO churn_store(key,data,updated) VALUES(%s,%s,now()) ON CONFLICT (key) DO UPDATE SET data=EXCLUDED.data, updated=now()", (key, self._pg.Binary(z))))


STORE = None; ENABLED = False; DATA = None; _SNAP = None            # _SNAP: callable that returns the current SQLite file as bytes
_PENDING: dict = {}; _PL = threading.Lock(); _DRAIN = threading.Lock(); _WAKE = threading.Event()


def init(data_dir: Path, store=None):
    """Called once before the database opens. Restores everything from the remote store (if configured)."""
    global STORE, ENABLED, DATA
    DATA = Path(data_dir); url = os.getenv("DATABASE_URL", "").strip()
    if store is None and url:
        if url.startswith("postgres://"): url = "postgresql://" + url[len("postgres://"):]
        try: store = Store(url)
        except Exception as e:
            print(f"[persist] WARNING: cannot reach DATABASE_URL ({type(e).__name__}: {e}). Running on temporary disk only.", file=sys.stderr, flush=True); store = None
    STORE, ENABLED = store, store is not None
    if not ENABLED:
        print("[persist] No DATABASE_URL: data lives only on this machine's disk. On Render's free plan it is erased on every restart.", flush=True); return False
    restored = restore()
    print(f"[persist] Permanent storage ON. Restored {restored} item(s) from the database.", flush=True)
    threading.Thread(target=_loop, daemon=True, name="persist-flush").start()
    return True


def restore():
    """Remote copy is the source of truth. If it is empty but a local database exists (first time enabling), upload that instead."""
    keys = STORE.keys(); n = 0
    if "app.db" not in keys and (DATA / "app.db").exists():
        push_local_tree(); return 0
    for k in keys:
        d = STORE.get(k)
        if d is None: continue
        p = DATA / k; p.parent.mkdir(parents=True, exist_ok=True); tmp = p.with_name(p.name + ".part"); tmp.write_bytes(d); os.replace(tmp, p); n += 1
    return n


def push_local_tree():
    for p in DATA.rglob("*"):
        if p.is_file() and p.suffix in (".joblib", ".pkl"): STORE.put(p.relative_to(DATA).as_posix(), p.read_bytes())
    mark_db(); flush()


def set_snapshotter(fn):
    global _SNAP; _SNAP = fn


def _queue(key, supplier):
    if not ENABLED: return
    with _PL: _PENDING[key] = supplier
    _WAKE.set()


def mark_db(): _queue("app.db", lambda: _SNAP() if _SNAP else None)
def mark_file(path):
    """Schedule a model/job file for upload (read at upload time, so rapid rewrites collapse into one upload)."""
    if not ENABLED: return
    path = Path(path); key = path.resolve().relative_to(DATA.resolve()).as_posix(); _queue(key, lambda: path.read_bytes() if path.exists() else None)


def flush():
    """Upload everything queued, right now, in the calling thread. Call after changes that must not be lost."""
    if not ENABLED: return
    with _DRAIN:
        while True:
            with _PL:
                if not _PENDING: return
                key, supplier = _PENDING.popitem()
            try:
                data = supplier()
                if data is not None: STORE.put(key, data)
            except Exception as e:
                print(f"[persist] upload of {key} failed: {type(e).__name__}: {e}; will retry", file=sys.stderr, flush=True)
                with _PL: _PENDING.setdefault(key, supplier)
                return


def _loop():
    while True:
        _WAKE.wait(); _WAKE.clear(); time.sleep(0.4)                     # short pause lets bursts of writes collapse into one upload
        flush()
        with _PL: retry = bool(_PENDING)
        if retry: time.sleep(3); _WAKE.set()


def sqlite_snapshot(conn, lock):
    """Consistent copy of the live SQLite database as bytes."""
    with lock:
        fd, tmp = tempfile.mkstemp(suffix=".db"); os.close(fd)
        try:
            dst = sqlite3.connect(tmp)
            try: conn.backup(dst)
            finally: dst.close()
            return Path(tmp).read_bytes()
        finally:
            try: os.unlink(tmp)
            except OSError: pass
