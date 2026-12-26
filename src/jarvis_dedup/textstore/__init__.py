"""Opt-in, pluggable store for the text Tika extracted.

THIS SUBSYSTEM HOLDS PLAINTEXT - the only part of jarvis-dedup that does.

Everything else is built so document text never reaches disk: it exists as a
local variable inside the fingerprinting step and is discarded as soon as the
hashes are computed. This store is the one deliberate exception. It is
written only when you pass ``--with-text``, and only so the HTML report can
show what was actually extracted from a document, which is by far the most
useful thing to see when asking "why did these two not match?".

The fingerprint database never contains text either way, so you can ship that
to someone and delete this entirely. ``jarvis-dedup purge-text`` does so. If
you are running against sensitive documents, leave it off: the dedup engine
never reads from here, so nothing about matching changes.

Addressing
----------
Like the fingerprint store, this is addressed by a DSN that selects a backend
by scheme::

    db/extracted_text.json        bare path, inferred from the extension
    json:///abs/path.json         single file, explicit
    sqlite:///abs/path.db         one row per document

Registering your own
--------------------
In-process::

    from jarvis_dedup.textstore import TextBackend, register_text_backend

    class VaultTextBackend(TextBackend):
        scheme = "vault"
        ...

    register_text_backend("vault", VaultTextBackend)

or from another installed package, via an entry point::

    [project.entry-points."jarvis_dedup.textstore"]
    vault = "my_package.backend:VaultTextBackend"

A backend here stores readable documents. If you write one that sends text
anywhere off the machine, that is a decision to make deliberately and
document loudly - it inverts the property the rest of this project is built
around.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from .base import SCHEMA_VERSION, WARNING, TextBackend, path_from_dsn
from .json_backend import JsonTextBackend
from .sqlite_backend import SqliteTextBackend

__all__ = [
    "TextStore", "TextBackend", "JsonTextBackend", "SqliteTextBackend",
    "SCHEMA_VERSION", "WARNING", "DEFAULT_MAX_CHARS",
    "register_text_backend", "available_text_backends", "open_text_backend",
    "parse_text_dsn", "path_from_dsn",
]

#: Guard against a single huge document making the HTML report unopenable.
#: Configurable: ``JARVIS_DEDUP_TEXT_MAX_CHARS`` / ``Config.text_max_chars``.
DEFAULT_MAX_CHARS = 200_000

_REGISTRY: dict[str, type[TextBackend]] = {
    "json": JsonTextBackend,
    "sqlite": SqliteTextBackend,
    "sqlite3": SqliteTextBackend,
}
_ENTRY_POINTS_LOADED = False

_BY_SUFFIX = {
    ".json": "json",
    ".sqlite": "sqlite", ".sqlite3": "sqlite", ".db": "sqlite",
}


def register_text_backend(scheme: str, backend: type[TextBackend]) -> None:
    """Make `backend` resolvable as ``<scheme>://...``."""
    if not issubclass(backend, TextBackend):
        raise TypeError(f"{backend!r} does not subclass TextBackend")
    _REGISTRY[scheme.lower()] = backend


def _load_entry_points() -> None:
    """Discover text backends published by other installed packages."""
    global _ENTRY_POINTS_LOADED
    if _ENTRY_POINTS_LOADED:
        return
    _ENTRY_POINTS_LOADED = True
    try:
        from importlib.metadata import entry_points
        for ep in entry_points(group="jarvis_dedup.textstore"):
            try:
                register_text_backend(ep.name, ep.load())
            except Exception:  # noqa: BLE001 - a broken plugin must not be fatal
                continue
    except Exception:  # noqa: BLE001 - older/newer stdlib shapes
        pass


def available_text_backends() -> list[str]:
    _load_entry_points()
    return sorted(_REGISTRY)


def parse_text_dsn(dsn: str) -> tuple[str, str, dict[str, str]]:
    """Split a DSN into (scheme, dsn-without-query, options)."""
    text = str(dsn)
    split = urlsplit(text)
    if split.scheme and len(split.scheme) > 1:   # len>1 skips Windows "C:"
        return split.scheme.lower(), text.split("?", 1)[0], dict(parse_qsl(split.query))
    suffix = ("." + text.rsplit(".", 1)[-1].lower()) if "." in text else ""
    return _BY_SUFFIX.get(suffix, "json"), text, {}


def open_text_backend(dsn: str, **options: Any) -> TextBackend:
    """Resolve a DSN to an *opened* text backend instance."""
    _load_entry_points()
    scheme, base, dsn_options = parse_text_dsn(dsn)
    backend_cls = _REGISTRY.get(scheme)
    if backend_cls is None:
        raise ValueError(
            f"no text-store backend registered for {scheme!r} (from {dsn!r}). "
            f"Available: {', '.join(available_text_backends())}. "
            "Register one with jarvis_dedup.textstore.register_text_backend(), "
            "or install a package publishing a 'jarvis_dedup.textstore' "
            "entry point."
        )
    return backend_cls(base, **{**_coerce(dsn_options), **options}).open()


def _coerce(options: dict[str, str]) -> dict[str, Any]:
    """Query-string values arrive as text; make ints and bools usable."""
    out: dict[str, Any] = {}
    for key, value in options.items():
        low = value.lower()
        if low in ("true", "yes", "1"):
            out[key] = True
        elif low in ("false", "no", "0"):
            out[key] = False
        else:
            try:
                out[key] = int(value)
            except ValueError:
                out[key] = value
    return out


class TextStore:
    """In-memory mapping of file_id -> captured text, persisted by a backend.

    The facade owns every decision that matters — truncation, binding text to
    the digest of the bytes it came from, and reconciliation — so that those
    behave identically no matter which backend is underneath. A backend only
    loads, saves and deletes.
    """

    def __init__(
        self,
        dsn: str | Path,
        max_chars: int = DEFAULT_MAX_CHARS,
        **backend_options: Any,
    ) -> None:
        self.dsn = str(dsn)
        self.max_chars = max_chars
        self.data: dict[str, dict] = {}
        self.enabled = False
        self._backend_options = backend_options
        self._backend: TextBackend | None = None

    # -- backend ----------------------------------------------------------
    @property
    def backend(self) -> TextBackend:
        """Opened lazily: constructing a TextStore must touch no storage."""
        if self._backend is None:
            self._backend = open_text_backend(self.dsn, **self._backend_options)
        return self._backend

    @property
    def path(self) -> Path:
        """The store as a filesystem path, when the backend is file-backed.

        Retained because earlier versions took a path directly, and because
        the CLI reports a location to the user.
        """
        _, base, _ = parse_text_dsn(self.dsn)
        return Path(path_from_dsn(base))

    def describe(self) -> str:
        return self.backend.describe()

    def close(self) -> None:
        if self._backend is not None:
            self._backend.close()
            self._backend = None

    def exists(self) -> bool:
        return self.backend.exists()

    # -- contents ---------------------------------------------------------
    def load(self) -> TextStore:
        self.data = self.backend.load()
        return self

    def put(
        self, file_id: str, raw_text: str, normalized_text: str, file_sha256: str = ""
    ) -> None:
        """Record the extracted text for one file (truncated if very long).

        ``file_sha256`` binds the text to the exact bytes it came from, so a
        later report can tell that a file has changed since its text was
        captured instead of silently showing the old text.
        """
        self.data[file_id] = {
            "raw": raw_text[: self.max_chars],
            "normalized": normalized_text[: self.max_chars],
            "raw_chars": len(raw_text),
            "truncated": len(raw_text) > self.max_chars,
            "file_sha256": file_sha256,
        }

    def reconcile(self, records: dict[str, dict]) -> tuple[dict, dict]:
        """Split stored text into (fresh, stale) against the current DB.

        Fresh means the stored digest matches the file's current digest. An
        entry captured before digests were recorded (no ``file_sha256``) counts
        as stale, because we cannot prove it is current.
        """
        fresh, stale = {}, {}
        for file_id, entry in self.data.items():
            record = records.get(file_id)
            if record and entry.get("file_sha256") and \
                    entry["file_sha256"] == record.get("file_sha256"):
                fresh[file_id] = entry
            else:
                stale[file_id] = entry
        return fresh, stale

    def get(self, file_id: str) -> dict | None:
        return self.data.get(file_id)

    def drop(self, file_ids: set[str]) -> None:
        for file_id in file_ids:
            self.data.pop(file_id, None)

    def save(self) -> None:
        self.backend.save(self.data)

    def delete(self) -> bool:
        """Remove the store. Returns True if something was deleted."""
        deleted = self.backend.delete()
        self.data = {}
        self._backend = None
        return deleted

    def __len__(self) -> int:
        return len(self.data)
