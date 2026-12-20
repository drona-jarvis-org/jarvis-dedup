"""Single-file JSON backend - the default, and the simplest thing that works.

Everything lives in one human-readable file that is rewritten atomically on
commit. Good up to roughly ten thousand documents: inspectable, diffable, no
dependencies. Beyond that the whole-file rewrite and the full parse on open
start to dominate, and the SQLite backend is the better choice - see
docs/storage.md for measured numbers.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Iterator
from pathlib import Path

from .base import FingerprintBackend


class JsonBackend(FingerprintBackend):
    scheme = "json"

    def __init__(self, dsn: str, **options) -> None:
        super().__init__(dsn, **options)
        self.path = Path(_path_from_dsn(dsn))
        self._meta: dict | None = None
        self._files: dict[str, dict] = {}
        self._dirty = False

    # -- lifecycle --------------------------------------------------------
    def open(self) -> JsonBackend:
        if self.path.exists():
            with open(self.path, encoding="utf-8") as handle:
                payload = json.load(handle)
            self._files = payload.pop("files", {})
            self._meta = payload
        else:
            self._meta = None
            self._files = {}
        return self

    def close(self) -> None:
        self._files = {}
        self._meta = None

    def commit(self) -> None:
        if self._meta is None:
            raise RuntimeError("write_meta() must be called before commit()")
        if not self._dirty:
            return
        payload = dict(self._meta)
        payload["files"] = self._files
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp, self.path)   # atomic: an interrupted run cannot corrupt
        self._dirty = False

    # -- metadata ---------------------------------------------------------
    def read_meta(self) -> dict | None:
        return dict(self._meta) if self._meta else None

    def write_meta(self, meta: dict) -> None:
        self._meta = dict(meta)
        self._dirty = True

    # -- records ----------------------------------------------------------
    def get(self, file_id: str) -> dict | None:
        return self._files.get(file_id)

    def upsert(self, record: dict) -> None:
        self._files[record["file_id"]] = record
        self._dirty = True

    def delete(self, file_ids: Iterable[str]) -> int:
        removed = 0
        for file_id in list(file_ids):
            if self._files.pop(file_id, None) is not None:
                removed += 1
        if removed:
            self._dirty = True
        return removed

    def iter_records(self) -> Iterator[dict]:
        for file_id in sorted(self._files):
            yield self._files[file_id]

    def file_ids(self) -> set[str]:
        return set(self._files)

    def count(self) -> int:
        return len(self._files)

    def describe(self) -> dict:
        size = self.path.stat().st_size if self.path.exists() else 0
        return {"backend": "json", "path": str(self.path), "size_bytes": size,
                "records": self.count()}


def _path_from_dsn(dsn: str) -> str:
    """Accept both ``json:///abs/path.json`` and a bare filesystem path."""
    if dsn.startswith("json://"):
        rest = dsn[len("json://"):]
        # json:///abs/path keeps the leading slash; json://relative/path does not
        return rest if rest else dsn
    return dsn
