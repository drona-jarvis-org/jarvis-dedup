"""Remote filesystems, by way of fsspec.

One adapter instead of one connector per protocol. fsspec already implements
SMB, SFTP, S3, Azure Blob, GCS, HTTP and more, and the projects that maintain
those implementations do it better than this one would.

    jarvis-dedup run --input smb://fileserver/legal
    jarvis-dedup run --input sftp://host/srv/archive
    jarvis-dedup run --input s3://bucket/prefix

fsspec is an optional dependency, as is each protocol's own driver:

    pip install "jarvis-dedup[remote]"       # fsspec + smb + sftp
    pip install "jarvis-dedup[s3]"           # fsspec + s3fs

Credentials are never read from, or written to, this project's config. They
come from the environment the protocol's own driver already uses - an
AWS profile, an SSH agent, a keyring entry, a kerberos ticket. This project
holds no secrets it does not have to.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import IO, Any

from .base import Source, SourceItem

#: Protocols worth naming in an error message. Not a limit - fsspec resolves
#: whatever it has a driver for, and that set grows without changes here.
KNOWN_PROTOCOLS = (
    "smb", "sftp", "ssh", "ftp", "s3", "gcs", "gs", "az", "abfs", "adl",
    "http", "https", "hdfs", "file",
)


def is_remote_uri(target: str) -> bool:
    """True for something fsspec should handle rather than the local walk.

    Two traps here, both found by tests rather than by reasoning:

    - A scheme may contain digits. ``s3``, ``gs`` and ``abfs`` are real
      protocols, so an ``isalpha()`` check silently routes every S3 URI to
      the local filesystem walk.
    - A Windows drive letter looks like a scheme. ``C:\\docs`` must stay
      local, which is why a single character is not enough to qualify.
    """
    head, sep, _ = target.partition("://")
    return (
        bool(sep)
        and len(head) > 1
        and head[0].isalpha()
        and head.isalnum()
    )


class FsspecSource(Source):
    """Any filesystem fsspec can mount, addressed by URI."""

    def __init__(
        self,
        uri: str,
        *,
        filesystem: Any = None,
        **storage_options: Any,
    ) -> None:
        self.uri = uri
        protocol, _, path = uri.partition("://")
        self.scheme = protocol or "file"
        self._path = path or uri

        if filesystem is not None:
            self.fs = filesystem
        else:
            try:
                import fsspec
            except ImportError as exc:  # pragma: no cover - import guard
                raise ImportError(
                    f"reading {uri!r} needs fsspec, which is an optional "
                    f"dependency.\n"
                    f"  pip install 'jarvis-dedup[remote]'   # smb, sftp\n"
                    f"  pip install 'jarvis-dedup[s3]'       # s3\n"
                    f"Alternatively, mount the share with your operating "
                    f"system and point --input at the mount path; that needs "
                    f"nothing extra."
                ) from exc
            self.fs = fsspec.filesystem(self.scheme, **storage_options)

    def list(self) -> Iterator[SourceItem]:
        entries = self.fs.find(self._path, detail=True)
        # fsspec does not promise an order; the determinism guarantee does.
        for key in sorted(entries):
            info = entries[key]
            if info.get("type") not in (None, "file"):
                continue
            name = key.rsplit("/", 1)[-1]
            if name.startswith(".") or not name:
                continue
            yield SourceItem(
                key=self._relative(key),
                name=name,
                size=int(info.get("size") or 0),
                version=_version_of(info),
                content_hash=_hash_of(info),
                extra={"uri": f"{self.scheme}://{key}"},
            )

    def open(self, item: SourceItem) -> IO[bytes]:
        return self.fs.open(self._absolute(item.key), "rb")

    def _relative(self, key: str) -> str:
        base = self._path.rstrip("/")
        return key[len(base):].lstrip("/") if base and key.startswith(base) else key

    def _absolute(self, key: str) -> str:
        base = self._path.rstrip("/")
        return f"{base}/{key}" if base else key

    def close(self) -> None:
        closer = getattr(self.fs, "close", None)
        if callable(closer):  # most fsspec filesystems have none
            closer()

    def __repr__(self) -> str:
        return f"FsspecSource({self.uri!r})"


def _version_of(info: dict) -> str:
    """Whatever this backend offers as a change token, in preference order."""
    for field_name in ("ETag", "etag", "mtime", "LastModified", "last_modified"):
        value = info.get(field_name)
        if value:
            return str(value).strip('"')
    return ""


def _hash_of(info: dict) -> str:
    """A digest the backend already knows, normalised to ``algorithm:value``.

    S3's ETag is an MD5 only for single-part uploads; a multipart ETag ends
    in ``-<partcount>`` and is a digest of digests, which is not comparable
    with anything. Returning it would silently declare unrelated objects
    identical, so it is dropped.
    """
    etag = str(info.get("ETag") or info.get("etag") or "").strip('"')
    if etag and "-" not in etag and len(etag) == 32:
        return f"md5:{etag}"
    return ""
