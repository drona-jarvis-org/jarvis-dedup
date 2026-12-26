"""The contract a text-store backend implements.

THIS SUBSYSTEM HOLDS PLAINTEXT. Everything else in jarvis-dedup is built so
that document text never reaches disk; this is the one deliberate exception,
written only when the user passes ``--with-text``, and only so the HTML
report can answer "why did these two not match?".

A backend implementing this contract therefore carries an obligation the
fingerprint backends do not: **it is storing readable documents.** Anything
written here should be treated as being as sensitive as the input corpus.
See the notes on each method, and docs/storage.md.

The facade (``TextStore``) keeps the whole mapping in memory and owns all the
logic — truncation, digest binding, reconciliation. A backend is responsible
for persistence only: load the mapping, save the mapping, delete it. That
split is deliberate. It keeps a new backend small enough to get right, and it
means the privacy-relevant behaviour lives in one place rather than being
re-implemented, slightly differently, by every backend.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

#: Bumped when the stored shape changes. A backend that reads a payload with
#: a different version must return an empty mapping rather than guess.
SCHEMA_VERSION = 1

#: Written into file-based payloads so that anyone who opens one by accident
#: knows immediately what they are looking at.
WARNING = "This file contains extracted document text in cleartext."


def path_from_dsn(dsn: str) -> str:
    """Strip a file-backend scheme, leaving the filesystem path.

    ``sqlite:///var/texts.db`` -> ``/var/texts.db``. A bare path is returned
    unchanged. Without this a backend ends up treating the whole DSN as a
    relative path and silently writes to a directory literally named
    ``sqlite:`` - which is exactly what happened before this existed.
    """
    for scheme in ("json://", "sqlite://", "sqlite3://"):
        if dsn.startswith(scheme):
            rest = dsn[len(scheme):]
            return rest or dsn
    return dsn


class TextBackend(ABC):
    """Persistence for the opt-in extracted-text store.

    Implementations are constructed with the DSN's base (a path, a URL, a
    connection string) plus any query-string options, and must tolerate being
    constructed for a store that does not exist yet.
    """

    #: Scheme this backend is registered under, for diagnostics.
    scheme: str = ""

    def __init__(self, base: str, **options: Any) -> None:
        self.base = base
        self.options = options

    def open(self) -> TextBackend:
        """Prepare the backend for use. Returns self so calls can chain."""
        return self

    def close(self) -> None:  # noqa: B027 - optional on purpose
        """Release any handle. Called even when nothing was written.

        Not abstract: a file-based backend holds nothing open between calls
        and has genuinely nothing to do here. Forcing every implementation
        to write an empty override would be noise.
        """

    @abstractmethod
    def load(self) -> dict[str, dict]:
        """Return the stored ``{file_id: entry}`` mapping.

        Must return an empty dict - never raise - when the store does not
        exist yet or was written under a different SCHEMA_VERSION.
        """

    @abstractmethod
    def save(self, data: dict[str, dict]) -> None:
        """Persist the mapping, replacing whatever was there.

        Implementations must write so that an interrupted save cannot leave a
        half-written store behind, and must restrict access to the owner as
        far as the platform allows.
        """

    @abstractmethod
    def delete(self) -> bool:
        """Remove the store entirely. True if something was deleted.

        This backs ``jarvis-dedup purge-text``, so it is a privacy control,
        not a convenience: it must genuinely remove the text, not merely
        forget a pointer to it.
        """

    @abstractmethod
    def exists(self) -> bool:
        """True when a store is already present."""

    def describe(self) -> str:
        """One line naming what and where this is, for logs and `stats`."""
        return f"{self.scheme or type(self).__name__}:{self.base}"
