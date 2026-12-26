"""jarvis_dedup - privacy-preserving duplicate and near-duplicate detection.

Pipeline: input files -> Apache Tika (text + OCR) -> normalise -> fingerprint
(HMAC-SHA256 + MinHash) -> pluggable store -> grouping report.

No extracted text is ever persisted; only irreversible fingerprints are
stored. See docs/how-it-works.md.
"""

#: Single source of truth for the version. pyproject.toml reads it from here.
__version__ = "0.3.1"

from .api import (  # noqa: E402  - after __version__ on purpose
    Comparison,
    Deduper,
    Match,
    compare_bytes,
    compare_files,
    compare_texts,
)

__all__ = [
    "Comparison",
    "Deduper",
    "Match",
    "__version__",
    "compare_bytes",
    "compare_files",
    "compare_texts",
]
