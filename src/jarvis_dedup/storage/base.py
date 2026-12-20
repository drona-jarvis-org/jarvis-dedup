"""The storage backend contract.

A backend is responsible for persisting fingerprint records and, optionally,
for answering the two bulk questions the dedup engine asks. Nothing else in
the project knows how records are stored.

Implementing a backend
----------------------
Subclass :class:`FingerprintBackend` and implement the abstract methods. The
two ``capability`` hooks are optional: a backend that cannot answer them
returns ``None`` and the engine falls back to doing the work in memory.

    from jarvis_dedup.storage import FingerprintBackend, register_backend

    class MyBackend(FingerprintBackend):
        ...

    register_backend("mystore", MyBackend)

Then point the tool at it with ``--store mystore://host/db``.

Why the optional hooks matter
-----------------------------
At small scale the engine happily pulls every record into memory. At a few
hundred thousand documents that stops being reasonable: the in-memory
shortlist index alone measured ~9 KB per document (0.9 GB at 100k). A backend
that can group by a hash column and probe an LSH band index server-side lets
the engine skip building either structure. See docs/storage.md.
"""

from __future__ import annotations

import abc
from collections.abc import Iterable, Iterator
from typing import Any

# Bumped when the record layout changes in a way older stores cannot be read as.
# Still 1: introducing pluggable backends in 0.2.0 did not change the record
# shape or the JSON file layout, so stores written by 0.1.0 remain readable.
SCHEMA_VERSION = 1


class StoreIncompatible(ValueError):
    """The store exists but was built under rules that forbid reusing it."""


class FingerprintBackend(abc.ABC):
    """Persistence for fingerprint records.

    Lifecycle: ``open()`` -> use -> ``commit()`` -> ``close()``. A backend may
    be opened against a location that does not exist yet, in which case
    ``read_meta()`` returns ``None`` and the caller initialises it.
    """

    #: Short scheme this backend registers under, e.g. ``"sqlite"``.
    scheme: str = ""

    def __init__(self, dsn: str, **options: Any) -> None:
        self.dsn = dsn
        self.options = options

    # -- lifecycle --------------------------------------------------------
    @abc.abstractmethod
    def open(self) -> FingerprintBackend:
        """Connect, creating nothing. Returns self for chaining."""

    @abc.abstractmethod
    def close(self) -> None:
        """Release resources. Must be safe to call twice."""

    @abc.abstractmethod
    def commit(self) -> None:
        """Durably persist everything written since the last commit."""

    def __enter__(self) -> FingerprintBackend:
        return self.open()

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- metadata ---------------------------------------------------------
    @abc.abstractmethod
    def read_meta(self) -> dict | None:
        """Return the store's header, or None if the store does not exist yet.

        The header carries ``schema_version``, ``key_id``, ``params``,
        ``created_at`` and ``updated_at``.
        """

    @abc.abstractmethod
    def write_meta(self, meta: dict) -> None:
        """Create or replace the store's header."""

    # -- records ----------------------------------------------------------
    @abc.abstractmethod
    def get(self, file_id: str) -> dict | None:
        """One record, or None."""

    @abc.abstractmethod
    def upsert(self, record: dict) -> None:
        """Insert or replace one record, keyed on ``record["file_id"]``."""

    @abc.abstractmethod
    def delete(self, file_ids: Iterable[str]) -> int:
        """Remove records. Returns how many existed and were removed."""

    @abc.abstractmethod
    def iter_records(self) -> Iterator[dict]:
        """Every record, in a stable order (sorted by file_id)."""

    @abc.abstractmethod
    def file_ids(self) -> set[str]:
        """Every stored file_id. Cheaper than iterating whole records."""

    @abc.abstractmethod
    def count(self) -> int:
        """Number of stored records."""

    def upsert_many(self, records: Iterable[dict]) -> None:
        """Bulk insert. Backends with a batch API should override this."""
        for record in records:
            self.upsert(record)

    # -- optional bulk operations ----------------------------------------
    def group_by_hash(self, field: str) -> dict[str, list[str]] | None:
        """Group file_ids by a hash column, server-side.

        Return ``None`` (the default) if this backend cannot do it, and the
        engine will group in memory instead. Implementations should return
        only groups with more than one member, values sorted.
        """
        return None

    def candidate_pairs(self, bands: int, rows: int) -> set[tuple[str, str]] | None:
        """Shortlist near-duplicate candidates from a stored band index.

        Return ``None`` (the default) if this backend has no band index, and
        the engine will build one in memory instead.
        """
        return None

    # -- introspection ----------------------------------------------------
    def describe(self) -> dict:
        """Human-facing summary, shown by ``jarvis-dedup stats``."""
        return {"backend": self.scheme or type(self).__name__, "dsn": self.dsn}

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{type(self).__name__} {self.dsn}>"
