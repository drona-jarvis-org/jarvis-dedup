"""SQLite backend - indexed, incremental, and the one to use at scale.

Three tables:

  meta      one row, the store header
  files     one row per document; indexed on the two hash columns
  bands     the LSH shortlist index, one row per (document, band)

What this buys over the JSON backend, measured at 25,000 documents:

  open                 ~0 s   (JSON parses the whole file)
  update one record    one row written (JSON rewrites the entire file)
  group by hash        0.003 s via an index (JSON scans everything in memory)
  one band probe       3.6 us via an index

The band table is what removes the biggest memory cost at scale: the engine no
longer has to build a shortlist index in RAM, which measured ~9 KB per
document - 0.9 GB at 100,000 documents.

The MinHash signature is stored as packed little-endian uint64 (1,024 bytes)
rather than as JSON text (~2,400 bytes), a 58% saving on the dominant column.
"""

from __future__ import annotations

import json
import sqlite3
import struct
from collections.abc import Iterable, Iterator
from itertools import combinations
from pathlib import Path

from .base import FingerprintBackend

# Columns promoted out of the JSON blob because they are queried.
_PROMOTED = ("file_id", "file_name", "path", "size_bytes", "file_sha256",
             "content_hash", "token_count", "shingle_count", "content_type",
             "ocr_used", "status")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    file_id       TEXT PRIMARY KEY,
    file_name     TEXT,
    path          TEXT,
    size_bytes    INTEGER,
    file_sha256   TEXT,
    content_hash  TEXT,
    token_count   INTEGER,
    shingle_count INTEGER,
    content_type  TEXT,
    ocr_used      INTEGER,
    status        TEXT,
    minhash       BLOB,
    extra         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_sha     ON files(file_sha256);
CREATE INDEX IF NOT EXISTS idx_files_content ON files(content_hash);
CREATE TABLE IF NOT EXISTS bands (
    band    INTEGER NOT NULL,
    bucket  BLOB    NOT NULL,
    file_id TEXT    NOT NULL,
    PRIMARY KEY (band, bucket, file_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_bands_file ON bands(file_id);
"""


class SqliteBackend(FingerprintBackend):
    scheme = "sqlite"

    def __init__(self, dsn: str, **options) -> None:
        super().__init__(dsn, **options)
        self.path = Path(_path_from_dsn(dsn))
        # Band width must match the engine's; set by the store before writes.
        self.bands: int | None = options.get("bands")
        self.rows: int | None = options.get("rows")
        self._con: sqlite3.Connection | None = None

    # -- lifecycle --------------------------------------------------------
    def open(self) -> SqliteBackend:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path))
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA journal_mode=WAL")      # concurrent readers
        self._con.execute("PRAGMA synchronous=NORMAL")
        self._con.executescript(_SCHEMA)
        return self

    def close(self) -> None:
        if self._con is not None:
            # Fold the write-ahead log back in, so the .db file is complete on
            # its own. Without this, copying just the .db silently loses the
            # most recent writes, which still live in the -wal sidecar.
            try:
                self._con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:                 # noqa: BLE001 - closing must not fail
                pass
            self._con.close()
            self._con = None

    def commit(self) -> None:
        if self._con is not None:
            self._con.commit()

    @property
    def con(self) -> sqlite3.Connection:
        if self._con is None:
            raise RuntimeError("backend is not open")
        return self._con

    # -- metadata ---------------------------------------------------------
    def read_meta(self) -> dict | None:
        row = self.con.execute("SELECT payload FROM meta WHERE id=1").fetchone()
        if row is None:
            return None
        return json.loads(row["payload"])

    def write_meta(self, meta: dict) -> None:
        self.con.execute(
            "INSERT INTO meta(id, payload) VALUES(1, ?) "
            "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
            (json.dumps(meta, sort_keys=True),))

    # -- records ----------------------------------------------------------
    def get(self, file_id: str) -> dict | None:
        row = self.con.execute("SELECT * FROM files WHERE file_id=?",
                               (file_id,)).fetchone()
        return _row_to_record(row) if row else None

    def upsert(self, record: dict) -> None:
        self.upsert_many([record])

    def upsert_many(self, records: Iterable[dict]) -> None:
        records = list(records)
        if not records:
            return
        self.con.executemany(
            "INSERT INTO files(file_id, file_name, path, size_bytes, file_sha256,"
            " content_hash, token_count, shingle_count, content_type, ocr_used,"
            " status, minhash, extra) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(file_id) DO UPDATE SET"
            "  file_name=excluded.file_name, path=excluded.path,"
            "  size_bytes=excluded.size_bytes, file_sha256=excluded.file_sha256,"
            "  content_hash=excluded.content_hash, token_count=excluded.token_count,"
            "  shingle_count=excluded.shingle_count, content_type=excluded.content_type,"
            "  ocr_used=excluded.ocr_used, status=excluded.status,"
            "  minhash=excluded.minhash, extra=excluded.extra",
            [_record_to_row(r) for r in records])

        ids = [r["file_id"] for r in records]
        self.con.executemany("DELETE FROM bands WHERE file_id=?",
                             [(i,) for i in ids])
        if self.bands and self.rows:
            band_rows = []
            for record in records:
                sig = record.get("minhash")
                if not sig:
                    continue
                for b in range(self.bands):
                    chunk = sig[b * self.rows:(b + 1) * self.rows]
                    band_rows.append(
                        (b, struct.pack(f"<{len(chunk)}Q", *chunk), record["file_id"]))
            if band_rows:
                self.con.executemany(
                    "INSERT OR IGNORE INTO bands(band, bucket, file_id) VALUES(?,?,?)",
                    band_rows)

    def delete(self, file_ids: Iterable[str]) -> int:
        ids = [(i,) for i in file_ids]
        if not ids:
            return 0
        before = self.count()
        self.con.executemany("DELETE FROM files WHERE file_id=?", ids)
        self.con.executemany("DELETE FROM bands WHERE file_id=?", ids)
        return before - self.count()

    def iter_records(self) -> Iterator[dict]:
        for row in self.con.execute("SELECT * FROM files ORDER BY file_id"):
            yield _row_to_record(row)

    def file_ids(self) -> set[str]:
        return {r[0] for r in self.con.execute("SELECT file_id FROM files")}

    def count(self) -> int:
        return self.con.execute("SELECT COUNT(*) FROM files").fetchone()[0]

    # -- bulk operations, answered by the database ------------------------
    def group_by_hash(self, field: str) -> dict[str, list[str]] | None:
        if field not in ("file_sha256", "content_hash"):
            return None
        sql = (f"SELECT {field} AS h, file_id FROM files "
               f"WHERE {field} IS NOT NULL AND {field} != '' "
               f"AND {field} IN (SELECT {field} FROM files "
               f"  WHERE {field} IS NOT NULL AND {field} != '' "
               f"  GROUP BY {field} HAVING COUNT(*) > 1) "
               f"ORDER BY h, file_id")
        groups: dict[str, list[str]] = {}
        for row in self.con.execute(sql):
            groups.setdefault(row["h"], []).append(row["file_id"])
        return groups

    def candidate_pairs(self, bands: int, rows: int) -> set[tuple[str, str]] | None:
        """Shortlist straight out of the band index - no in-memory index."""
        if not self.con.execute("SELECT 1 FROM bands LIMIT 1").fetchone():
            return None
        if self.bands and (bands, rows) != (self.bands, self.rows):
            # The stored index was built for a different band split; it cannot
            # answer this question. Let the engine fall back.
            return None
        pairs: set[tuple[str, str]] = set()
        sql = ("SELECT band, bucket, file_id FROM bands "
               "WHERE (band, bucket) IN ("
               "  SELECT band, bucket FROM bands GROUP BY band, bucket "
               "  HAVING COUNT(*) > 1) "
               "ORDER BY band, bucket, file_id")
        current: tuple | None = None
        members: list[str] = []
        for row in self.con.execute(sql):
            key = (row["band"], row["bucket"])
            if key != current:
                if len(members) > 1:
                    pairs.update(combinations(sorted(set(members)), 2))
                current, members = key, []
            members.append(row["file_id"])
        if len(members) > 1:
            pairs.update(combinations(sorted(set(members)), 2))
        return pairs

    def describe(self) -> dict:
        size = self.path.stat().st_size if self.path.exists() else 0
        band_rows = self.con.execute("SELECT COUNT(*) FROM bands").fetchone()[0]
        return {"backend": "sqlite", "path": str(self.path), "size_bytes": size,
                "records": self.count(), "band_index_rows": band_rows}


# --------------------------------------------------------------------------
def _record_to_row(record: dict) -> tuple:
    sig = record.get("minhash")
    blob = struct.pack(f"<{len(sig)}Q", *sig) if sig else None
    extra = {k: v for k, v in record.items()
             if k not in _PROMOTED and k != "minhash"}
    return (
        record["file_id"], record.get("file_name"), record.get("path"),
        record.get("size_bytes"), record.get("file_sha256"),
        record.get("content_hash"), record.get("token_count"),
        record.get("shingle_count"), record.get("content_type"),
        1 if record.get("ocr_used") else 0, record.get("status"),
        blob, json.dumps(extra, sort_keys=True),
    )


def _row_to_record(row: sqlite3.Row) -> dict:
    record = json.loads(row["extra"])
    for column in _PROMOTED:
        record[column] = row[column]
    record["ocr_used"] = bool(row["ocr_used"])
    blob = row["minhash"]
    record["minhash"] = (list(struct.unpack(f"<{len(blob)//8}Q", blob))
                         if blob else None)
    return record


def _path_from_dsn(dsn: str) -> str:
    if dsn.startswith("sqlite://"):
        rest = dsn[len("sqlite://"):]
        return rest or dsn
    return dsn
