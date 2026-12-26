"""SQLite text store - for corpora where one JSON file stops being sensible.

Honest about what this does and does not buy you. The facade keeps the whole
mapping in memory regardless of backend, so this does **not** reduce peak
memory. What it does give you:

  * queryable storage - you can inspect one document's text with SQL rather
    than loading and parsing a multi-hundred-megabyte JSON file
  * a real transaction, so an interrupted save cannot leave a partial store
  * `purge-text` drops rows and sidecars outright

If you need the memory win too, that is a change to the facade (streaming
rather than loading the mapping), not to this backend, and it is not done.
"""

from __future__ import annotations

import sqlite3
import stat
from pathlib import Path
from typing import Any

from .base import SCHEMA_VERSION, TextBackend, path_from_dsn


class SqliteTextBackend(TextBackend):
    scheme = "sqlite"

    def __init__(self, base: str, **options: Any) -> None:
        super().__init__(base, **options)
        self.path = Path(path_from_dsn(base))
        self._conn: sqlite3.Connection | None = None

    # -- lifecycle --------------------------------------------------------
    def open(self) -> SqliteTextBackend:
        """Deliberately does NOT create the database.

        Opening must have no effect on storage. `exists()` and `purge-text`
        both construct a backend just to ask a question, and creating an
        empty database as a side effect of asking would leave stray files
        around - and, for a store that holds plaintext, imply text had been
        captured when none had. The connection is made on first real use.
        """
        return self

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not self.path.exists()
        conn = sqlite3.connect(self.path)
        if fresh:
            # Created by us, so tighten it before anything is written into it.
            _own_only(self.path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS texts (
                file_id     TEXT PRIMARY KEY,
                raw         TEXT NOT NULL,
                normalized  TEXT NOT NULL,
                raw_chars   INTEGER NOT NULL,
                truncated   INTEGER NOT NULL,
                file_sha256 TEXT NOT NULL DEFAULT ''
            );
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('WARNING', ?)",
            ("This database contains extracted document text in cleartext.",),
        )
        conn.commit()
        return conn

    def close(self) -> None:
        if self._conn is not None:
            # Fold the WAL back in so the .db file stands alone - otherwise
            # deleting it leaves readable text behind in the -wal sidecar.
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:        # pragma: no cover - already closing
                pass
            self._conn.close()
            self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = self._connect()
        return self._conn

    # -- contract ---------------------------------------------------------
    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> dict[str, dict]:
        if not self.path.exists():
            return {}
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        if row is None or int(row[0]) != SCHEMA_VERSION:
            return {}
        out: dict[str, dict] = {}
        for file_id, raw, norm, chars, trunc, digest in self.conn.execute(
            "SELECT file_id, raw, normalized, raw_chars, truncated, file_sha256 "
            "FROM texts"
        ):
            out[file_id] = {
                "raw": raw,
                "normalized": norm,
                "raw_chars": chars,
                "truncated": bool(trunc),
                "file_sha256": digest,
            }
        return out

    def save(self, data: dict[str, dict]) -> None:
        conn = self.conn
        with conn:                        # one transaction: all or nothing
            # Clear then re-insert, rather than diffing against the existing
            # rows. The facade already owns the whole mapping, so there is no
            # incremental saving to be had - and a `NOT IN (?, ?, ...)` over
            # every id would exceed SQLite's bound-parameter limit at exactly
            # the corpus size this backend exists for. Dropping everything
            # first also guarantees no row survives that the facade removed,
            # which for readable document text is the behaviour that matters.
            conn.execute("DELETE FROM texts")
            conn.executemany(
                "INSERT OR REPLACE INTO texts"
                "(file_id, raw, normalized, raw_chars, truncated, file_sha256) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        file_id,
                        entry.get("raw", ""),
                        entry.get("normalized", ""),
                        int(entry.get("raw_chars", 0)),
                        int(bool(entry.get("truncated", False))),
                        entry.get("file_sha256", ""),
                    )
                    for file_id, entry in data.items()
                ],
            )

    def delete(self) -> bool:
        existed = self.path.exists()
        self.close()
        for suffix in ("", "-wal", "-shm"):
            sidecar = Path(str(self.path) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        return existed

    def describe(self) -> str:
        return f"sqlite:{self.path}"


def _own_only(path: Path) -> None:
    """Restrict to the owner (0600); POSIX only, as for the JSON backend."""
    try:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except OSError:                      # pragma: no cover
        pass
