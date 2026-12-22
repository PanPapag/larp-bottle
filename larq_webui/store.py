"""Local history. The cap only keeps a limited log, so everything it reports is saved."""

import sqlite3
from pathlib import Path


class Store:
    def __init__(self, path: Path | str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS tof (
                bottle TEXT, ts INTEGER, trigger INTEGER, distance_mm INTEGER, kcps INTEGER,
                PRIMARY KEY (bottle, ts, trigger, distance_mm));
            CREATE TABLE IF NOT EXISTS uv (
                bottle TEXT, ts INTEGER, mode TEXT, battery INTEGER,
                PRIMARY KEY (bottle, ts, mode));
            CREATE TABLE IF NOT EXISTS chosen (id INTEGER PRIMARY KEY CHECK (id = 1), bottle TEXT);
        """)

    def add(self, table: str, bottle: str, rows: list[dict]):
        columns = {"tof": ("ts", "trigger", "distance_mm", "kcps"), "uv": ("ts", "mode", "battery")}[table]
        marks = ",".join("?" * (len(columns) + 1))
        with self.db:
            self.db.executemany(f"INSERT OR IGNORE INTO {table} VALUES ({marks})",
                                [(bottle, *(r[c] for c in columns)) for r in rows])

    def latest(self, table: str, bottle: str) -> int:
        assert table in ("tof", "uv")
        return self.db.execute(f"SELECT max(ts) FROM {table} WHERE bottle = ?", (bottle,)).fetchone()[0] or 0

    def rows(self, table: str, bottle: str, since: int = 0) -> list[dict]:
        assert table in ("tof", "uv")
        return [dict(r) for r in self.db.execute(
            f"SELECT * FROM {table} WHERE bottle = ? AND ts >= ? ORDER BY ts", (bottle, since))]

    def chosen(self) -> str | None:
        row = self.db.execute("SELECT bottle FROM chosen").fetchone()
        return row[0] if row else None

    def choose(self, bottle: str | None):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO chosen VALUES (1, ?)", (bottle,))
