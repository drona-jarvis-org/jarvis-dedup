"""Text normalisation (normalizer v1).

Normalisation runs before hashing so that cosmetically different but
semantically identical extractions collapse onto the same fingerprint:
different line wrapping, smart quotes, ligatures, NBSPs, page-break noise,
OCR spacing jitter, etc.

It is intentionally aggressive and lossy - the output is only ever fed to a
hash function, never stored.
"""

from __future__ import annotations

import re
import unicodedata

# Control characters Tika/OCR commonly emit that carry no textual meaning.
_CONTROL = dict.fromkeys(c for c in range(0x20) if c not in (0x09, 0x0A, 0x0D))
_SOFT_HYPHEN = "­"
_ZERO_WIDTH = re.compile("[​-‏  ﻿]")
# Any run of characters that is not a Unicode letter or digit becomes a single
# space. \W is Unicode-aware in Python 3, so CJK / Devanagari / Cyrillic text
# survives while punctuation, dashes and OCR speckle do not.
_NON_ALNUM = re.compile(r"[\W_]+", re.UNICODE)
_LINE_HYPHEN = re.compile(r"-[ \t]*\r?\n[ \t]*")
_WS = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """Return the canonical form of `text` used for all fingerprints.

    Steps (order matters and is part of NORMALIZER_VERSION):
      1. Unicode NFKC - folds ligatures, full-width forms, NBSP.
      2. Drop soft hyphens and zero-width / control characters.
      3. Repair hyphenated line breaks (``dedu-\\nplication`` -> one word).
      4. Casefold.
      5. Replace every non-alphanumeric run with a single space.
      6. Collapse whitespace and strip.
    """
    if not text:
        return ""

    text = unicodedata.normalize("NFKC", text)
    text = text.replace(_SOFT_HYPHEN, "")
    text = _ZERO_WIDTH.sub("", text)
    text = text.translate(_CONTROL)
    text = _LINE_HYPHEN.sub("", text)
    text = text.casefold()
    text = _NON_ALNUM.sub(" ", text)
    return _WS.sub(" ", text).strip()


def tokenize(normalized: str) -> list[str]:
    """Split already-normalized text into tokens."""
    return normalized.split() if normalized else []


def shingles(tokens: list[str], size: int) -> list[str]:
    """Overlapping word w-shingles.

    A document shorter than `size` tokens yields a single shingle containing
    everything it has, so short documents still compare against each other.
    """
    if size < 1:
        raise ValueError("shingle size must be >= 1")
    if not tokens:
        return []
    if len(tokens) <= size:
        return [" ".join(tokens)]
    return [" ".join(tokens[i : i + size]) for i in range(len(tokens) - size + 1)]
