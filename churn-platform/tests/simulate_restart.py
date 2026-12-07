"""Simulates Render wiping the disk: register -> wipe local files -> restart -> login must still work.
Run with:  python tests/simulate_restart.py   (needs no database and no internet; a fake store stands in for Postgres)"""
import os, sys, shutil, tempfile, importlib, pathlib, types
BACKEND = str(pathlib.Path(__file__).resolve().parents[1] / "backend"); sys.path.insert(0, BACKEND)

class FakeStore:                      # stands in for Postgres
    def __init__(self): self.d = {}
    def keys(self): return list(self.d)
    def get(self, k): return self.d.get(k)
    def put(self, k, v): self.d[k] = v

remote = FakeStore()
def boot(data_dir):
    os.environ["DATA_DIR"] = str(data_dir)
    for m in [m for m in sys.modules if m == "app" or m.startswith("app.")]: del sys.modules[m]
    pkg = types.ModuleType("app"); pkg.__path__ = [BACKEND + "/app"]; sys.modules["app"] = pkg
    from app import persist
    orig = persist.init
    persist.init = lambda d, store=None: orig(d, store=remote)      # inject fake remote
    from app import db
    return db, persist

d1 = pathlib.Path(tempfile.mkdtemp()); db, persist = boot(d1)
assert persist.ENABLED
cid = db.register("Acme Corp", "alice", "Passw0rd!x")
mp = d1 / "clients" / str(cid) / "models"; mp.mkdir(parents=True); f = mp / "v1.joblib"; f.write_bytes(b"MODEL-BYTES"); persist.mark_file(f)
db.add_model(cid, "v1", str(f), {"best": "svm"})
tok, _ = db.login("Acme Corp", "alice", "Passw0rd!x")
persist.flush(); print("remote keys:", sorted(remote.keys()))

# ---- "Render restarts with a blank disk" ----
db._C.close(); shutil.rmtree(d1); d2 = pathlib.Path(tempfile.mkdtemp())
db2, persist2 = boot(d2)
tok2, info = db2.login("acme corp", "ALICE", "Passw0rd!x"); print("login after wipe OK:", info)
assert db2.user_from_token(tok)["username"] == "alice"            # old session token still valid too
m = db2.active_model(cid); assert m["version"] == "v1"
assert (d2 / "clients" / str(cid) / "models" / "v1.joblib").read_bytes() == b"MODEL-BYTES"
try: db2.login("Acme Corp", "alice", "wrong"); raise SystemExit("bad password accepted!")
except PermissionError: pass
print("ALL GOOD: account, session, model file and active-model record survived a disk wipe")
