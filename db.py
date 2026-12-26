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
  status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', started REAL, finished REAL,
  stats TEXT NOT NULL DEFAULT '{}');  -- JSON: volid, size, read, zero, seconds
CREATE TABLE IF NOT EXISTS clouds (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, type TEXT NOT NULL,
  settings TEXT NOT NULL, key TEXT NOT NULL, upload_limit INTEGER NOT NULL DEFAULT 0, synced REAL);
CREATE TABLE IF NOT EXISTS cloud_files (
  cloud_id INTEGER NOT NULL REFERENCES clouds(id) ON DELETE CASCADE, path TEXT NOT NULL,
  host TEXT NOT NULL, vmid INTEGER NOT NULL, name TEXT NOT NULL, type TEXT NOT NULL,
  time REAL NOT NULL, size INTEGER NOT NULL, PRIMARY KEY (cloud_id, path));
CREATE TABLE IF NOT EXISTS shares (  -- how Lifeboat itself reaches a backup storage, for cloud copies
  server_id INTEGER NOT NULL, storage TEXT NOT NULL, host TEXT NOT NULL, share TEXT NOT NULL,
  folder TEXT NOT NULL, username TEXT NOT NULL, password TEXT NOT NULL, domain TEXT NOT NULL,
  PRIMARY KEY (server_id, storage));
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
        have = {r["name"] for r in con.execute("PRAGMA table_info(jobs)")}
        for column in ("cloud_id INTEGER REFERENCES clouds(id)", "cloud_keep INTEGER"):  # added after the first version
            if column.split()[0] not in have:
                con.execute(f"ALTER TABLE jobs ADD COLUMN {column}")
        if "stats" not in {r["name"] for r in con.execute("PRAGMA table_info(items)")}:
            con.execute("ALTER TABLE items ADD COLUMN stats TEXT NOT NULL DEFAULT '{}'")
