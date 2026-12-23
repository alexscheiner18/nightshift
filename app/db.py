"""SQLite storage. One file, WAL mode, plain SQL. Every step of every run is saved,
so the UI can always replay exactly what happened."""
import json
import sqlite3
import threading
import time
from pathlib import Path

DATA = Path("/data")
DB_PATH = DATA / "rebench.db"
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, created REAL NOT NULL,
  model TEXT, num_ctx INTEGER NOT NULL DEFAULT 65536);
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, name TEXT NOT NULL,
  size INTEGER NOT NULL, sha256 TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, prompt TEXT NOT NULL,
  model TEXT NOT NULL, num_ctx INTEGER NOT NULL, status TEXT NOT NULL,
  error TEXT, answer TEXT, created REAL NOT NULL, started REAL, finished REAL,
  ctx_used INTEGER DEFAULT 0, gen_tokens INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS steps(
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, kind TEXT NOT NULL,
  tool TEXT, args TEXT, content TEXT, full TEXT, meta TEXT, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS steps_run ON steps(run_id, id);
CREATE TABLE IF NOT EXISTS findings(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, run_id INTEGER NOT NULL,
  title TEXT NOT NULL, detail TEXT NOT NULL, confidence TEXT NOT NULL,
  evidence TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hw_allowed(
  project_id INTEGER NOT NULL, device TEXT NOT NULL, label TEXT, kind TEXT, PRIMARY KEY(project_id, device));
CREATE TABLE IF NOT EXISTS approvals(
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, project_id INTEGER NOT NULL, op TEXT NOT NULL,
  device TEXT NOT NULL, params TEXT, risk TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT 'once', created REAL NOT NULL, decided REAL);
CREATE TABLE IF NOT EXISTS hw_audit(
  id INTEGER PRIMARY KEY, project_id INTEGER, run_id INTEGER, op TEXT, device TEXT, params TEXT, job TEXT,
  status TEXT, detail TEXT, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS talk(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, who TEXT NOT NULL, text TEXT NOT NULL, asked TEXT, plan TEXT,
  raw TEXT, facts TEXT, state TEXT NOT NULL DEFAULT 'done', created REAL NOT NULL, seconds REAL);
CREATE INDEX IF NOT EXISTS talk_project ON talk(project_id, id);
CREATE TABLE IF NOT EXISTS plans(project_id INTEGER PRIMARY KEY, plan TEXT NOT NULL, changed REAL NOT NULL);
"""


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


_conn = connect()
_conn.executescript(SCHEMA)
# Migrations for columns added after the first deploy.
for _sql in ("ALTER TABLE projects ADD COLUMN num_gpu INTEGER",
             "ALTER TABLE runs ADD COLUMN num_gpu INTEGER",
             "ALTER TABLE projects ADD COLUMN hw_auto_approve INTEGER NOT NULL DEFAULT 0",
             "ALTER TABLE projects ADD COLUMN web_enabled INTEGER NOT NULL DEFAULT 1",
             "ALTER TABLE projects ADD COLUMN kind TEXT NOT NULL DEFAULT 're'",
             "ALTER TABLE projects ADD COLUMN platform TEXT",
             "ALTER TABLE projects ADD COLUMN trashed REAL",        # when it was put in the trash
             "ALTER TABLE projects ADD COLUMN undecided INTEGER NOT NULL DEFAULT 0",       # planned first: building or taking apart comes out of that
             "ALTER TABLE runs ADD COLUMN talk INTEGER",    # this run is not a job, it gives the answer in that row of talk
             "ALTER TABLE runs ADD COLUMN step INTEGER",    # this run does that step of the project's plan, counted from 0
             "ALTER TABLE runs ADD COLUMN title TEXT"):     # what the pages call it when its prompt comes from a plan
    try:
        _conn.execute(_sql)
    except sqlite3.OperationalError:
        pass  # already there
try:   # whether the user has looked at a finished run; the runs from before this column count as seen
    _conn.execute("ALTER TABLE runs ADD COLUMN seen INTEGER NOT NULL DEFAULT 0")
    _conn.execute("UPDATE runs SET seen=1")
except sqlite3.OperationalError:
    pass


def q(sql: str, *args) -> list[dict]:
    with _lock:
        return [dict(r) for r in _conn.execute(sql, args).fetchall()]


def one(sql: str, *args) -> dict | None:
    rows = q(sql, *args)
    return rows[0] if rows else None


def ex(sql: str, *args) -> int:
    with _lock:
        cur = _conn.execute(sql, args)
        return cur.lastrowid


def add_step(run_id: int, kind: str, content: str = "", tool: str | None = None,
             args: dict | None = None, full: str | None = None, meta: dict | None = None) -> int:
    return ex(
        "INSERT INTO steps(run_id,kind,tool,args,content,full,meta,created) VALUES(?,?,?,?,?,?,?,?)",
        run_id, kind, tool, json.dumps(args) if args is not None else None, content, full,
        json.dumps(meta) if meta is not None else None, time.time())


def steps_after(run_id: int, after_id: int) -> list[dict]:
    rows = q("SELECT id,run_id,kind,tool,args,content,meta,created, "
             "length(coalesce(full,'')) AS full_len FROM steps WHERE run_id=? AND id>? ORDER BY id",
             run_id, after_id)
    for r in rows:
        r["args"] = json.loads(r["args"]) if r["args"] else None
        r["meta"] = json.loads(r["meta"]) if r["meta"] else None
    return rows


def project_dir(pid: int) -> Path:
    d = DATA / "projects" / str(pid)
    d.mkdir(parents=True, exist_ok=True)
    return d
