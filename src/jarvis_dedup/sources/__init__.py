"""Sources: where documents are read from.

    from jarvis_dedup.sources import open_source

    with open_source("smb://fileserver/legal") as src:
        for item in src.list():
            ...

Resolution order for a target string:

1. An explicitly registered scheme (``sharepoint://``, or your own).
2. Anything that looks like a URI -> fsspec, which covers smb, sftp, s3,
   gcs, az, http and whatever else it has a driver for.
3. Otherwise a local path.

Third parties register their own the same way storage backends do, through
the ``jarvis_dedup.sources`` entry-point group:

    [project.entry-points."jarvis_dedup.sources"]
    myproto = "mypkg.source:MySource"
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from .base import Source, SourceItem
from .fsspec_source import FsspecSource, is_remote_uri
from .local import LocalSource

__all__ = [
    "FsspecSource",
    "LocalSource",
    "Source",
    "SourceItem",
    "available_sources",
    "open_source",
    "register_source",
]

def _graph_source(uri: str, **options: Any) -> Source:
    """Lazy: importing msal at module load would make it a hard dependency."""
    from .graph import GraphSource

    return GraphSource(uri, **options)


_REGISTRY: dict[str, Callable[..., Source]] = {
    "onedrive": _graph_source,
    "sharepoint": _graph_source,
}
_ENTRY_POINTS_LOADED = False


def register_source(scheme: str, factory: Callable[..., Source]) -> None:
    """Register a factory for ``scheme://`` targets."""
    _REGISTRY[scheme.lower().rstrip(":/")] = factory


def _load_entry_points() -> None:
    global _ENTRY_POINTS_LOADED
    if _ENTRY_POINTS_LOADED:
        return
    _ENTRY_POINTS_LOADED = True
    from importlib.metadata import entry_points

    for entry in entry_points(group="jarvis_dedup.sources"):
        if entry.name.lower() not in _REGISTRY:
            try:
                register_source(entry.name, entry.load())
            except Exception:  # pragma: no cover - a bad plugin must not break us
                continue


def available_sources() -> list[str]:
    """Registered schemes, plus the always-present built-ins."""
    _load_entry_points()
    return sorted({*_REGISTRY, "local", *_fsspec_protocols()})


def _fsspec_protocols() -> tuple[str, ...]:
    try:
        import fsspec  # noqa: F401
    except ImportError:
        return ()
    from .fsspec_source import KNOWN_PROTOCOLS

    return KNOWN_PROTOCOLS


def open_source(target: str | Path, **options: Any) -> Source:
    """Resolve a target to a Source. The one function callers need."""
    _load_entry_points()
    text = str(target)

    scheme = text.partition("://")[0].lower() if "://" in text else ""
    if scheme and scheme in _REGISTRY:
        return _REGISTRY[scheme](text, **options)
    if is_remote_uri(text):
        return FsspecSource(text, **options)
    return LocalSource(text, **options)
