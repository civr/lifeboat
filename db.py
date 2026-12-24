import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DATA = Path(os.environ.get("LIFEBOAT_DATA", "/data"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS servers (  -- the Proxmox hosts in Nimbus, with their ID there
  id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  server_id INTEGER NOT NULL REFERENCES servers(id),
  storage TEXT NOT NULL, storage_ref TEXT NOT NULL,
  vmids TEXT,                       -- JSON list, NULL = every VM on the server
  days TEXT NOT NULL, time TEXT NOT NULL,
  keep TEXT NOT NULL, mode TEXT NOT NULL, compress TEXT NOT NULL,
  test_storage TEXT,                -- NULL = no restore test after the job
  enabled INTEGER NOT NULL, next_run REAL);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
  job_id INTEGER, server_id INTEGER NOT NULL, status TEXT NOT NULL,
  queued REAL NOT NULL, started REAL, finished REAL, log TEXT NOT NULL DEFAULT '',
  test_vm TEXT);                    -- JSON, set while a temporary test VM exists
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, server_id INTEGER NOT NULL, vmid INTEGER NOT NULL, name TEXT NOT NULL,
  status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', started REAL, finished REAL);
CREATE INDEX IF NOT EXISTS items_vm ON items (server_id, vmid, kind);
CREATE INDEX IF NOT EXISTS items_run ON items (run_id);
"""


@contextmanager
def db():
    """One connection per use; commits on success, rolls back on error."""
    con = sqlite3.connect(DATA / "lifeboat.db", timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        with con:
            yield con
    finally:
        con.close()


def rows(sql, *args):
    with db() as con:
        return [dict(r) for r in con.execute(sql, args)]


def row(sql, *args):
    found = rows(sql, *args)
    return found[0] if found else None


def run(sql, *args):
    with db() as con:
        return con.execute(sql, args).lastrowid


def setting(key, default=""):
    found = row("SELECT value FROM settings WHERE key=?", key)
    return found["value"] if found else default


def set_setting(key, value):
    run("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, value)


def init():
    DATA.mkdir(parents=True, exist_ok=True)
    os.umask(0o077)  # the database holds the Nimbus token
    with db() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
