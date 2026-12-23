"""The database: everything the bottle reports, plus drinks, settings and logs of our own."""

import json
import logging
import sqlite3
import time
from pathlib import Path

LOG_DAYS = 30


class Store:
    def __init__(self, path: Path | str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS tof (
                bottle TEXT, ts INTEGER, trigger INTEGER, distance_mm INTEGER, kcps INTEGER,
                PRIMARY KEY (bottle, ts, trigger, distance_mm));
            CREATE TABLE IF NOT EXISTS uv (
                bottle TEXT, ts INTEGER, mode TEXT, battery INTEGER,
                PRIMARY KEY (bottle, ts, mode));
            CREATE TABLE IF NOT EXISTS chosen (id INTEGER PRIMARY KEY CHECK (id = 1), bottle TEXT);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS drinks (id INTEGER PRIMARY KEY, ts INTEGER, ml INTEGER);
            CREATE TABLE IF NOT EXISTS ignored (bottle TEXT, ts INTEGER, PRIMARY KEY (bottle, ts));
            CREATE TABLE IF NOT EXISTS battery (bottle TEXT, ts INTEGER, percent INTEGER);
            CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, ts REAL, level TEXT, message TEXT);
        """)
        self.version = int(time.time() * 1000)  # changes whenever the drinking record does

    def _write(self, sql: str, args=()) -> sqlite3.Cursor:
        with self.db:
            return self.db.execute(sql, args)

    # What the bottle reported

    def add(self, table: str, bottle: str, rows: list[dict]):
        columns = {"tof": ("ts", "trigger", "distance_mm", "kcps"), "uv": ("ts", "mode", "battery")}[table]
        marks = ",".join("?" * (len(columns) + 1))
        if rows:
            with self.db:
                self.db.executemany(f"INSERT OR IGNORE INTO {table} VALUES ({marks})",
                                    [(bottle, *(r[c] for c in columns)) for r in rows])
            self.version += 1

    def latest(self, table: str, bottle: str) -> int:
        assert table in ("tof", "uv")
        return self.db.execute(f"SELECT max(ts) FROM {table} WHERE bottle = ?", (bottle,)).fetchone()[0] or 0

    def rows(self, table: str, bottle: str, since: int = 0) -> list[dict]:
        assert table in ("tof", "uv", "battery")
        return [dict(r) for r in self.db.execute(
            f"SELECT * FROM {table} WHERE bottle = ? AND ts >= ? ORDER BY ts", (bottle, since))]

    def add_battery(self, bottle: str, percent: int):
        """Keep a sample when the level changes, or hourly."""
        last = self.db.execute("SELECT ts, percent FROM battery WHERE bottle = ? ORDER BY ts DESC LIMIT 1",
                               (bottle,)).fetchone()
        if not last or last["percent"] != percent or time.time() - last["ts"] > 3600:
            self._write("INSERT INTO battery VALUES (?, ?, ?)", (bottle, int(time.time()), percent))

    # What the user chose or entered

    def chosen(self) -> str | None:
        row = self.db.execute("SELECT bottle FROM chosen").fetchone()
        return row[0] if row else None

    def choose(self, bottle: str | None):
        self._write("INSERT OR REPLACE INTO chosen VALUES (1, ?)", (bottle,))
        self.version += 1

    def setting(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key: str, value):
        self._write("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))
        self.version += 1

    def refilled(self, bottle: str) -> list[int]:
        """The readings from which the user vouched for a refill."""
        seen = self.setting(f"refilled:{bottle}") or []
        return seen if isinstance(seen, list) else [seen]  # it used to keep only the latest

    def add_refilled(self, bottle: str, ts: int):
        self.set_setting(f"refilled:{bottle}", sorted({*self.refilled(bottle), ts}))

    def drinks(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM drinks ORDER BY ts")]

    def add_drink(self, ts: int, ml: int) -> int:
        self.version += 1
        return self._write("INSERT INTO drinks (ts, ml) VALUES (?, ?)", (ts, ml)).lastrowid

    def remove_drink(self, drink_id: int) -> bool:
        self.version += 1
        return self._write("DELETE FROM drinks WHERE id = ?", (drink_id,)).rowcount > 0

    def ignored(self, bottle: str) -> set[int]:
        return {r[0] for r in self.db.execute("SELECT ts FROM ignored WHERE bottle = ?", (bottle,))}

    def set_ignored(self, bottle: str, ts: int, on: bool):
        self._write("INSERT OR IGNORE INTO ignored VALUES (?, ?)" if on else
                    "DELETE FROM ignored WHERE bottle = ? AND ts = ?", (bottle, ts))
        self.version += 1

    # Logs

    def add_log(self, ts: float, level: str, message: str):
        row = self._write("INSERT INTO log (ts, level, message) VALUES (?, ?, ?)", (ts, level, message)).lastrowid
        if row % 500 == 0:
            self._write("DELETE FROM log WHERE ts < ?", (ts - LOG_DAYS * 86400,))

    def logs(self, before: int | None = None, routine: bool = False, limit: int = 200) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM log WHERE id < ? AND (? OR level != 'DEBUG') ORDER BY id DESC LIMIT ?",
            (before or 2**62, routine, limit))]


class DatabaseLog(logging.Handler):
    """Sends log messages to the database, so the page can show them."""

    def __init__(self, store: Store):
        super().__init__()
        self.store = store

    def emit(self, record: logging.LogRecord):
        try:
            self.store.add_log(record.created, record.levelname, record.getMessage())
        except Exception:
            self.handleError(record)
