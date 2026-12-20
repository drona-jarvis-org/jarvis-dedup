"""The fingerprint store.

Holds one record per file:

    file name + file SHA-256 + content HMAC + MinHash signature

and nothing else. No extracted text, no snippets. Where those records live is
decided by a storage backend (see :mod:`jarvis_dedup.storage`); this module
owns the rules that apply whatever the backend is:

  * a store built with a different HMAC key cannot be reused
  * a store built under different fingerprint rules cannot be reused
  * a store written by a different schema version cannot be read

Each of those refuses loudly rather than silently producing wrong groups.

The HMAC key lives outside the store, so the store itself is safe to copy:
without the key, nobody can test a guessed document against the hashes.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import stat
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from .config import FingerprintParams
from .storage import SCHEMA_VERSION, FingerprintBackend, open_backend

__all__ = ["FingerprintStore", "SCHEMA_VERSION", "load_or_create_key", "key_id",
           "make_record", "utc_now"]


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------
# key management
# --------------------------------------------------------------------------
def load_or_create_key(path: Path) -> bytes:
    """Load the 32-byte HMAC key, creating it on first run.

    ``JARVIS_DEDUP_KEY`` (hex) overrides the file. That is how one key is
    shared across machines so their stores stay comparable, and how the key is
    supplied from a secrets manager without ever touching disk.
    """
    env_key = os.environ.get("JARVIS_DEDUP_KEY")
    if env_key:
        try:
            key = bytes.fromhex(env_key.strip())
        except ValueError as exc:
            raise ValueError("JARVIS_DEDUP_KEY must be hex-encoded") from exc
        if len(key) < 32:
            raise ValueError("JARVIS_DEDUP_KEY must be at least 32 bytes (64 hex chars)")
        return key

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        key = bytes.fromhex(path.read_text(encoding="utf-8").strip())
        if len(key) < 32:
            raise ValueError(f"key file {path} is too short; delete it to regenerate")
        return key

    key = secrets.token_bytes(32)
    path.write_text(key.hex(), encoding="utf-8")
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 0600
    return key


def key_id(key: bytes) -> str:
    """Non-secret identifier for a key, so a key swap is detectable."""
    return hashlib.sha256(b"jarvis-dedup-key-id" + key).hexdigest()[:16]


# --------------------------------------------------------------------------
# the store
# --------------------------------------------------------------------------
class FingerprintStore:
    """Backend-agnostic view of the fingerprint records."""

    def __init__(
        self,
        dsn: str | Path,
        params: FingerprintParams,
        key: bytes,
        backend: FingerprintBackend | None = None,
        **backend_options,
    ) -> None:
        self.dsn = str(dsn)
        self.params = params
        self.key_id = key_id(key)
        self._backend = backend
        self._backend_options = backend_options
        self._meta: dict | None = None

    # -- lifecycle --------------------------------------------------------
    @property
    def backend(self) -> FingerprintBackend:
        if self._backend is None:
            self._backend = open_backend(self.dsn, **self._backend_options)
        return self._backend

    def load(self) -> FingerprintStore:
        """Open the store, refusing one built under incompatible rules."""
        meta = self.backend.read_meta()
        if meta is None:
            self._meta = self._fresh_meta()
            return self

        if meta.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(
                f"{self.dsn} has schema_version {meta.get('schema_version')}, "
                f"expected {SCHEMA_VERSION}. Rebuild with --rebuild."
            )
        if meta.get("key_id") != self.key_id:
            raise ValueError(
                f"{self.dsn} was built with a different HMAC key "
                f"({meta.get('key_id')} != {self.key_id}). Its hashes cannot be "
                "compared with new ones. Restore the original key, or rebuild "
                "with --rebuild."
            )
        drift = self.params.incompatible_with(meta.get("params", {}))
        if drift:
            raise ValueError(
                f"{self.dsn} was built with different fingerprint params "
                f"({', '.join(drift)}). Rebuild with --rebuild."
            )
        self._meta = meta
        return self

    def _fresh_meta(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "created_at": utc_now(),
            "updated_at": None,
            "key_id": self.key_id,
            "params": self.params.to_dict(),
        }

    def save(self) -> None:
        meta = dict(self._meta or self._fresh_meta())
        meta["updated_at"] = utc_now()
        meta["params"] = self.params.to_dict()
        self._meta = meta
        self.backend.write_meta(meta)
        self.backend.commit()

    def close(self) -> None:
        if self._backend is not None:
            self._backend.close()
            self._backend = None

    def __enter__(self) -> FingerprintStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- metadata ---------------------------------------------------------
    @property
    def meta(self) -> dict:
        if self._meta is None:
            self._meta = self.backend.read_meta() or self._fresh_meta()
        return self._meta

    # Backwards-compatible alias: callers used to read store.data["params"].
    @property
    def data(self) -> dict:
        return self.meta

    def describe(self) -> dict:
        return self.backend.describe()

    # -- records ----------------------------------------------------------
    @property
    def files(self) -> dict[str, dict]:
        """Every record as a mapping.

        Convenient and used by the reporter. On a very large store prefer
        :meth:`iter_records`, which does not materialise everything at once.
        """
        return {r["file_id"]: r for r in self.backend.iter_records()}

    def iter_records(self) -> Iterator[dict]:
        return self.backend.iter_records()

    def get(self, file_id: str) -> dict | None:
        return self.backend.get(file_id)

    def upsert(self, record: dict) -> None:
        self.backend.upsert(record)

    def prune_missing(self, present_ids: set[str]) -> list[str]:
        """Drop records whose file is no longer in the input tree."""
        removed = sorted(self.backend.file_ids() - present_ids)
        if removed:
            self.backend.delete(removed)
        return removed

    def ok_records(self) -> Iterator[dict]:
        """Records that carry a usable fingerprint."""
        for record in self.backend.iter_records():
            if record.get("status") == "ok" and record.get("content_hash"):
                yield record

    def __len__(self) -> int:
        return self.backend.count()


# --------------------------------------------------------------------------
def make_record(
    *,
    file_id: str,
    relative_path: str,
    file_name: str,
    size_bytes: int,
    mtime: float,
    file_sha256: str,
    status: str,
    content_hash: str | None = None,
    minhash: list[int] | None = None,
    shingle_hashes: list[int] | None = None,
    token_count: int = 0,
    shingle_count: int = 0,
    content_type: str = "",
    parsers: list[str] | None = None,
    ocr_used: bool = False,
    note: str | None = None,
) -> dict:
    """Build the one record shape the store holds. Text never enters here."""
    record = {
        "file_id": file_id,
        "file_name": file_name,
        "path": relative_path,
        "size_bytes": size_bytes,
        "mtime": round(mtime, 3),
        "file_sha256": file_sha256,
        "content_hash": content_hash,
        "minhash": minhash,
        "token_count": token_count,
        # DISTINCT shingles: repeated windows collapse, since Jaccard is
        # defined over sets. Always <= token_count - shingle_size + 1.
        "shingle_count": shingle_count,
        "content_type": content_type,
        "parsers": parsers or [],
        "ocr_used": ocr_used,
        "status": status,
        "note": note,
        "fingerprinted_at": utc_now(),
    }
    if shingle_hashes is not None:
        record["shingle_hashes"] = shingle_hashes
    return record
