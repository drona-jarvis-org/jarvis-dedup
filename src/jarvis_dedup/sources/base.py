"""Where documents come from.

A source answers two questions: what is in it, and how do I read one item.
Everything else - extraction, fingerprinting, grouping - is unchanged
regardless of whether the bytes arrived from a local disk, an SMB share or
Microsoft Graph.

Three things in this interface are not obvious, and each is here because
leaving it out would have had to be retrofitted later:

``SourceItem.content_hash``
    Some sources already know a digest of the content and will tell you
    without transferring it. SharePoint and OneDrive do, via Graph. When a
    source can supply one, byte-identical detection costs no egress at all -
    which is the difference between "scan our 2 TB tenant" being a sentence
    someone says and a sentence someone means.

``SourceItem.version``
    An opaque per-item change token - an mtime, an ETag, a Graph eTag. The
    incremental scan needs *some* cheap way to ask "is this the same item I
    already fingerprinted", and mtime is only the local answer.

``Source.delta()``
    Optional. A source that can report just what changed should not be made
    to enumerate everything. Graph has delta queries; object stores have
    change feeds. The default implementation falls back to a full listing,
    so a backend need not implement it.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import IO


@dataclass(frozen=True)
class SourceItem:
    """One document in a source, described without reading it."""

    #: Stable identity within the source. Used as the store's file_id, so it
    #: must not change between runs for the same document.
    key: str
    #: What a human should see in a report.
    name: str
    size: int = 0
    #: Opaque change token: mtime, ETag, Graph eTag. Compared, never parsed.
    version: str = ""
    #: A digest the source already knows, if any. ``algorithm:hex``, e.g.
    #: ``sha256:ab12...`` or ``quickxor:...``. Only usable for
    #: byte-identical detection when two items report the *same* algorithm.
    content_hash: str = ""
    #: Anything backend-specific a caller might want in a report.
    extra: dict = field(default_factory=dict, compare=False)

    @property
    def hash_algorithm(self) -> str:
        return self.content_hash.split(":", 1)[0] if ":" in self.content_hash else ""


class Source(ABC):
    """A readable collection of documents."""

    #: Short name for reports and error messages, e.g. "local", "smb".
    scheme: str = "source"

    @abstractmethod
    def list(self) -> Iterator[SourceItem]:
        """Every item, in a deterministic order.

        Deterministic because the whole project's reproducibility claim
        rests on it: two runs over an unchanged source must see the same
        items in the same order.
        """

    @abstractmethod
    def open(self, item: SourceItem) -> IO[bytes]:
        """A binary stream for one item. The caller closes it."""

    def read(self, item: SourceItem) -> bytes:
        """The whole item in memory. Override where a source can do better."""
        with self.open(item) as handle:
            return handle.read()

    def delta(self, since: str | None = None) -> tuple[Iterator[SourceItem], str]:
        """Items changed since a token, plus a token for next time.

        The default is an honest full listing with no token, so callers can
        always use this path and simply get no speed-up from sources that
        cannot do better.
        """
        return self.list(), ""

    def close(self) -> None:  # noqa: B027 - optional on purpose
        """Release connections. Safe to call more than once.

        Not abstract: a local source has nothing to close, and forcing every
        backend to write an empty method to say so is noise.
        """

    def __enter__(self) -> Source:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
