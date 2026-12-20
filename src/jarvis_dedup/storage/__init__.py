"""Pluggable fingerprint storage.

A store is addressed by a DSN, which selects a backend by scheme:

    db/fingerprints.json          bare path, inferred from the extension
    json:///abs/path.json         the single-file backend, explicit
    sqlite:///abs/path.db         the indexed backend
    sqlite:///abs/path.db?bands=16&rows=8

Registering your own
--------------------
Either in-process::

    from jarvis_dedup.storage import FingerprintBackend, register_backend

    class PostgresBackend(FingerprintBackend):
        scheme = "postgresql"
        ...

    register_backend("postgresql", PostgresBackend)

or from another installed package, via an entry point in its pyproject.toml::

    [project.entry-points."jarvis_dedup.storage"]
    postgresql = "my_package.backend:PostgresBackend"

Entry points are discovered lazily on first lookup, so an installed plugin
works with no code change here. See docs/storage.md for the contract and for
notes on what a large-scale backend should implement.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl, urlsplit

from .base import SCHEMA_VERSION, FingerprintBackend, StoreIncompatible
from .json_backend import JsonBackend
from .sqlite_backend import SqliteBackend

__all__ = [
    "FingerprintBackend", "JsonBackend", "SqliteBackend", "SCHEMA_VERSION",
    "StoreIncompatible", "register_backend", "open_backend",
    "available_backends", "parse_dsn",
]

_REGISTRY: dict[str, type[FingerprintBackend]] = {
    "json": JsonBackend,
    "sqlite": SqliteBackend,
    "sqlite3": SqliteBackend,
}
_ENTRY_POINTS_LOADED = False

# Bare paths map to a backend by extension.
_BY_SUFFIX = {
    ".json": "json",
    ".sqlite": "sqlite", ".sqlite3": "sqlite", ".db": "sqlite",
}


def register_backend(scheme: str, backend: type[FingerprintBackend]) -> None:
    """Make `backend` resolvable as ``<scheme>://...``."""
    if not issubclass(backend, FingerprintBackend):
        raise TypeError(f"{backend!r} does not subclass FingerprintBackend")
    _REGISTRY[scheme.lower()] = backend


def _load_entry_points() -> None:
    """Discover backends published by other installed packages."""
    global _ENTRY_POINTS_LOADED
    if _ENTRY_POINTS_LOADED:
        return
    _ENTRY_POINTS_LOADED = True
    try:
        from importlib.metadata import entry_points
        for ep in entry_points(group="jarvis_dedup.storage"):
            try:
                register_backend(ep.name, ep.load())
            except Exception:  # noqa: BLE001 - a broken plugin must not be fatal
                continue
    except Exception:  # noqa: BLE001 - older/newer stdlib shapes
        pass


def available_backends() -> list[str]:
    _load_entry_points()
    return sorted(_REGISTRY)


def parse_dsn(dsn: str) -> tuple[str, str, dict[str, str]]:
    """Split a DSN into (scheme, dsn-without-query, options).

    A bare filesystem path is resolved by extension, defaulting to json.
    """
    text = str(dsn)
    split = urlsplit(text)
    if split.scheme and len(split.scheme) > 1:   # len>1 skips Windows "C:"
        options = dict(parse_qsl(split.query))
        base = text.split("?", 1)[0]
        return split.scheme.lower(), base, options

    suffix = ("." + text.rsplit(".", 1)[-1].lower()) if "." in text else ""
    return _BY_SUFFIX.get(suffix, "json"), text, {}


def open_backend(dsn: str, **options: Any) -> FingerprintBackend:
    """Resolve a DSN to an *opened* backend instance."""
    _load_entry_points()
    scheme, base, dsn_options = parse_dsn(dsn)
    backend_cls = _REGISTRY.get(scheme)
    if backend_cls is None:
        raise ValueError(
            f"no storage backend registered for {scheme!r} (from {dsn!r}). "
            f"Available: {', '.join(available_backends())}. "
            "Register one with jarvis_dedup.storage.register_backend(), or "
            "install a package that publishes a 'jarvis_dedup.storage' "
            "entry point."
        )
    merged: dict[str, Any] = {**_coerce(dsn_options), **options}
    return backend_cls(base, **merged).open()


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
