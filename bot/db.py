"""SQLite storage: listings already seen, and each item's baseline price."""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (
    source TEXT NOT NULL, listing_id TEXT NOT NULL, first_seen REAL NOT NULL,
    PRIMARY KEY (source, listing_id));
CREATE TABLE IF NOT EXISTS baseline (
    source TEXT NOT NULL, item TEXT NOT NULL, median REAL NOT NULL, samples INTEGER NOT NULL,
    updated_at REAL NOT NULL, PRIMARY KEY (source, item));
CREATE TABLE IF NOT EXISTS history (
    source TEXT NOT NULL, listing_id TEXT NOT NULL, item TEXT NOT NULL, price REAL NOT NULL,
    seen_at REAL NOT NULL, PRIMARY KEY (source, listing_id));
CREATE INDEX IF NOT EXISTS history_item ON history (source, item, seen_at);
CREATE TABLE IF NOT EXISTS catalog (
    key TEXT PRIMARY KEY, kind TEXT NOT NULL, category TEXT NOT NULL, item TEXT NOT NULL,
    product TEXT NOT NULL, condition TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
    count INTEGER NOT NULL, min_price REAL NOT NULL, max_price REAL NOT NULL, total REAL NOT NULL,
    first_seen REAL NOT NULL, last_seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)

    def unseen(self, source: str, ids: list[str]) -> set[str]:
        ids = list(dict.fromkeys(ids))
        seen: set[str] = set()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            rows = self.conn.execute(
                f"SELECT listing_id FROM seen WHERE source=? AND listing_id IN ({marks})", [source, *chunk])
            seen.update(r[0] for r in rows)
        return set(ids) - seen

    def mark_seen(self, source: str, ids, now: float) -> None:
        with self.conn:
            self.conn.executemany(
                "INSERT OR IGNORE INTO seen VALUES (?, ?, ?)", [(source, i, now) for i in ids])

    def has_seen_any(self, source: str) -> bool:
        return self.conn.execute("SELECT 1 FROM seen WHERE source=? LIMIT 1", (source,)).fetchone() is not None

    def prune_seen(self, older_than: float) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM seen WHERE first_seen < ?", (older_than,))

    def add_history(self, source: str, rows, now: float) -> set[str]:
        """rows: (listing_id, price key, price) for listings matched to an item.
        Returns the listing ids that weren't recorded before."""
        added = set()
        with self.conn:
            for lid, item, price in rows:
                cur = self.conn.execute("INSERT OR IGNORE INTO history VALUES (?, ?, ?, ?, ?)",
                                        (source, lid, item, price, now))
                if cur.rowcount:
                    added.add(lid)
        return added

    def add_to_catalog(self, key: str, kind: str, category: str, item: str, product: str, condition: str,
                       title: str, url: str, price: float, now: float) -> None:
        """Products are only ever added or updated, never removed."""
        with self.conn:
            self.conn.execute(
                "INSERT INTO catalog VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                "count=count+1, min_price=MIN(min_price, excluded.min_price), "
                "max_price=MAX(max_price, excluded.max_price), total=total+excluded.total, "
                "last_seen=excluded.last_seen, title=excluded.title, url=excluded.url",
                (key, kind, category, item, product, condition, title, url, price, price, price, now, now))

    def restore_catalog(self, rows: list[dict]) -> int:
        """Adds saved rows (e.g. from the product list on GitHub) that aren't in the database yet.
        Rows already here are kept as they are. Returns how many were added."""
        added = 0
        with self.conn:
            for r in rows:
                cur = self.conn.execute(
                    "INSERT INTO catalog VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(key) DO NOTHING",
                    (r["key"], r["kind"], r["category"], r["item"], r["product"], r["condition"], r["title"],
                     r["url"], r["count"], r["min_price"], r["max_price"], r["total"], r["first_seen"],
                     r["last_seen"]))
                added += cur.rowcount
        return added

    def catalog_size(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM catalog").fetchone()[0]

    def catalog_rows(self) -> list[dict]:
        cur = self.conn.execute(
            "SELECT * FROM catalog ORDER BY category, item, kind, condition, count DESC, product")
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur]

    def history_prices(self, source: str, since: float) -> dict[str, list[float]]:
        out: dict[str, list[float]] = {}
        for item, price in self.conn.execute(
                "SELECT item, price FROM history WHERE source=? AND seen_at >= ?", (source, since)):
            out.setdefault(item, []).append(price)
        return out

    def prune_history(self, older_than: float) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM history WHERE seen_at < ?", (older_than,))

    def set_baseline(self, source: str, item: str, median: float, samples: int, now: float) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO baseline VALUES (?, ?, ?, ?, ?)",
                              (source, item, median, samples, now))

    def get_baseline(self, source: str, item: str) -> tuple[float, int] | None:
        row = self.conn.execute(
            "SELECT median, samples FROM baseline WHERE source=? AND item=?", (source, item)).fetchone()
        return (row[0], row[1]) if row else None

    def get_baselines(self, item: str) -> dict[str, tuple[float, int]]:
        rows = self.conn.execute("SELECT source, median, samples FROM baseline WHERE item=?", (item,))
        return {r[0]: (r[1], r[2]) for r in rows}

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
