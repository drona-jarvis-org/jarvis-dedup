"""Single-file JSON text store - the default, and what 0.1.0 wrote.

One readable file. Easy to inspect, easy to diff, easy to delete, which for
a store holding plaintext is a feature rather than a limitation: you can see
exactly what is in it and remove it with one command.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

from .base import SCHEMA_VERSION, WARNING, TextBackend, path_from_dsn


class JsonTextBackend(TextBackend):
    scheme = "json"

    def __init__(self, base: str, **options: Any) -> None:
        super().__init__(base, **options)
        self.path = Path(path_from_dsn(base))

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> dict[str, dict]:
        if not self.path.exists():
            return {}
        try:
            with open(self.path, encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError):
            # A corrupt text store must not stop a scan: the text here is a
            # convenience for the report, never an input to matching.
            return {}
        if payload.get("schema_version") != SCHEMA_VERSION:
            return {}
        return payload.get("texts", {})

    def save(self, data: dict[str, dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = {
            "schema_version": SCHEMA_VERSION,
            "WARNING": WARNING,
            "texts": data,
        }
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True, ensure_ascii=False)
            handle.write("\n")
        # Tighten the temp file BEFORE it becomes the real one, so the
        # plaintext is never briefly world-readable under its final name.
        _own_only(tmp)
        os.replace(tmp, self.path)
        _own_only(self.path)

    def delete(self) -> bool:
        if self.path.exists():
            self.path.unlink()
            return True
        return False

    def describe(self) -> str:
        return f"json:{self.path}"


def _own_only(path: Path) -> None:
    """Restrict to the owner (0600).

    POSIX only: Windows ignores these bits, so there the file is protected
    by directory ACLs alone. Noted in SECURITY.md.
    """
    try:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except OSError:                      # pragma: no cover - exotic filesystems
        pass
