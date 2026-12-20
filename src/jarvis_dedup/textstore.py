"""Opt-in store for the text Tika extracted.

THIS FILE HOLDS PLAINTEXT. It exists only so the HTML report can show you what
was actually extracted from each document, which is the single most useful
thing when you are asking "why did these two not match?".

It is deliberately separate from ``db/fingerprints.json``:

  * it is only written when you pass ``--with-text``
  * it lives in its own file (``db/extracted_text.json``, mode 0600)
  * the fingerprint DB never contains text either way, so you can ship the
    fingerprint DB to someone and delete this file

If you are running against sensitive documents, leave it off. The dedup engine
never reads from here - it is purely for human inspection.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

SCHEMA_VERSION = 1
# Guard against a single huge document making the HTML report unopenable.
DEFAULT_MAX_CHARS = 200_000


class TextStore:
    def __init__(self, path: Path, max_chars: int = DEFAULT_MAX_CHARS) -> None:
        self.path = Path(path)
        self.max_chars = max_chars
        self.data: dict[str, dict] = {}
        self.enabled = False

    def load(self) -> TextStore:
        if self.path.exists():
            with open(self.path, encoding="utf-8") as handle:
                payload = json.load(handle)
            if payload.get("schema_version") == SCHEMA_VERSION:
                self.data = payload.get("texts", {})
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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = {
            "schema_version": SCHEMA_VERSION,
            "WARNING": "This file contains extracted document text in cleartext.",
            "texts": self.data,
        }
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp, self.path)
        # POSIX only: Windows ignores these bits, so on Windows the file is
        # protected by directory ACLs alone. Noted in SECURITY.md.
        self.path.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 0600

    def delete(self) -> bool:
        """Remove the store from disk. Returns True if a file was deleted."""
        if self.path.exists():
            self.path.unlink()
            self.data = {}
            return True
        return False

    def __len__(self) -> int:
        return len(self.data)
