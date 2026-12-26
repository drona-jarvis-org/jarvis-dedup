"""The local filesystem - the default source, and the reference one.

Deliberately reproduces `pipeline.discover_files` exactly: the same sorted
walk, the same skip rules, the same refusal to follow symlinks. If the two
ever disagree, a scan through a source would differ from a scan through the
CLI for no reason a user could see.
"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import IO

from ..pipeline import SKIP_NAMES
from .base import Source, SourceItem


class LocalSource(Source):
    """Files under a directory on a filesystem this process can see.

    That includes anything the operating system has already mounted - an
    SMB share, an NFS export, an sshfs mount, a mapped network drive. Those
    need no connector: mount them and point here.
    """

    scheme = "local"

    def __init__(self, root: str | Path, *, follow_symlinks: bool = False) -> None:
        self.root = Path(root)
        self.follow_symlinks = follow_symlinks

    def list(self) -> Iterator[SourceItem]:
        if not self.root.exists():
            raise FileNotFoundError(f"input directory not found: {self.root}")
        for path in sorted(self.root.rglob("*")):
            if path.name in SKIP_NAMES or path.name.startswith("."):
                continue
            if path.is_symlink() and not self.follow_symlinks:
                continue
            if not path.is_file():
                continue
            stat = path.stat()
            yield SourceItem(
                key=path.relative_to(self.root).as_posix(),
                name=path.name,
                size=stat.st_size,
                # mtime_ns, not mtime: a 1-second-resolution mtime misses a
                # file rewritten twice within the same second.
                version=str(stat.st_mtime_ns),
                extra={"path": str(path)},
            )

    def open(self, item: SourceItem) -> IO[bytes]:
        return open(self.path_of(item), "rb")

    def path_of(self, item: SourceItem) -> Path:
        """The real path, so callers can avoid a copy where one exists."""
        return Path(item.extra.get("path") or (self.root / item.key))

    def __repr__(self) -> str:
        return f"LocalSource({str(self.root)!r})"
