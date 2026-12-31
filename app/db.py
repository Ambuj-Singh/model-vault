import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def schema_version(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > 2:
        raise ValueError("This database requires a newer version of MODEL VAULT.")
    return version


@contextmanager
def connect(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


class State:
    def __init__(self, directory):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "state.db"
        with connect(self.path) as db:
            version = schema_version(db)
            if version == 0:
                db.executescript("""
            CREATE TABLE IF NOT EXISTS prefs(k TEXT PRIMARY KEY,v TEXT);
            CREATE TABLE IF NOT EXISTS cache(k TEXT PRIMARY KEY,v TEXT, updated REAL);
            CREATE TABLE IF NOT EXISTS logs(at TEXT,message TEXT);
            CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY,vault TEXT,url TEXT,dest TEXT COLLATE NOCASE,repo TEXT,revision TEXT,
            size INTEGER,sha TEXT,validator TEXT DEFAULT '',done INTEGER DEFAULT 0,status TEXT DEFAULT 'Queued',
            error TEXT DEFAULT '',retries INTEGER DEFAULT 0,wake REAL DEFAULT 0,priority INTEGER DEFAULT 0,
            digest TEXT DEFAULT '',stamp TEXT DEFAULT '',meta TEXT DEFAULT '{}',UNIQUE(vault,dest));
            PRAGMA user_version=1;
            """)
            if version < 2:
                db.executescript("""
                BEGIN IMMEDIATE;
                CREATE INDEX IF NOT EXISTS job_queue ON jobs(vault,status,priority);
                PRAGMA user_version=2;
                COMMIT;
                """)

    def rows(self, sql, args=()):
        with connect(self.path) as db:
            return [dict(r) for r in db.execute(sql, args)]

    def write(self, sql, args=()):
        with connect(self.path) as db:
            db.execute(sql, args)

    def get(self, key, default=None):
        rows = self.rows("SELECT v FROM prefs WHERE k=?", (key,))
        return json.loads(rows[0]["v"]) if rows else default

    def set(self, key, value):
        self.write(
            "INSERT OR REPLACE INTO prefs VALUES (?,?)", (key, json.dumps(value))
        )

    def log(self, message):
        self.write("INSERT INTO logs VALUES (?,?)", (now(), message))
