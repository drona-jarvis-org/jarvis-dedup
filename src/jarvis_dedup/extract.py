"""Apache Tika extraction - the ONLY text source in this project.

Everything (plain text, PDF, Office, HTML, and images via OCR) goes through a
Tika Server instance over HTTP. We use ``/rmeta/text`` because it returns the
extracted text *and* the parser metadata in a single call, which lets us record
which parser ran and whether OCR was involved.

OCR is Tika's TesseractOCRParser, configured through the X-Tika-OCR* and
X-Tika-PDF* request headers built in ``TikaConfig.headers()``. No OCR engine is
invoked directly from Python.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import requests

from .config import TikaConfig

# Tika reports which parsers handled the stream here; the Tesseract entry is
# how we know OCR actually ran rather than being merely enabled.
_PARSER_KEY = "X-TIKA:Parsed-By"
_CONTENT_KEY = "X-TIKA:content"
_EXCEPTION_KEY = "X-TIKA:EXCEPTION:runtime"
_OCR_PARSER_MARKER = "TesseractOCRParser"
_TITLE_KEYS = ("dc:title", "title")


class TikaUnavailable(RuntimeError):
    """Raised when the Tika Server cannot be reached or is not healthy."""


class TikaExtractionError(RuntimeError):
    """Raised when Tika responds but could not parse the document."""


@dataclass
class Extraction:
    text: str
    content_type: str = ""
    parsers: list[str] = field(default_factory=list)
    ocr_used: bool = False
    tika_exception: str | None = None
    # True when a duplicated title-metadata block was removed (see _strip_title).
    title_dedup: bool = False

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()


class TikaExtractor:
    """Thin, explicit client for a Tika Server."""

    def __init__(self, config: TikaConfig | None = None, session=None) -> None:
        self.config = config or TikaConfig()
        self.session = session or requests.Session()

    # -- health -----------------------------------------------------------
    def version(self) -> str:
        """Return the server version string, e.g. ``Apache Tika 2.9.2``."""
        url = f"{self.config.url.rstrip('/')}/version"
        try:
            response = self.session.get(url, timeout=10)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise TikaUnavailable(
                f"Cannot reach Tika Server at {self.config.url}: {exc}. "
                "Start one with scripts/start_tika.sh"
            ) from exc
        return response.text.strip()

    def ocr_available(self) -> bool:
        """True when the server advertises the Tesseract OCR parser.

        A Tika Server built without Tesseract silently returns empty text for
        images instead of failing, so we check up front.
        """
        url = f"{self.config.url.rstrip('/')}/parsers"
        try:
            response = self.session.get(url, timeout=15, headers={"Accept": "text/plain"})
            response.raise_for_status()
        except requests.RequestException as exc:
            raise TikaUnavailable(f"Cannot list Tika parsers: {exc}") from exc
        return _OCR_PARSER_MARKER in response.text

    # -- extraction -------------------------------------------------------
    def extract(self, path: Path) -> Extraction:
        """Extract text (with OCR where applicable) from a single file."""
        url = f"{self.config.url.rstrip('/')}/rmeta/text"
        headers = self.config.headers()
        try:
            with open(path, "rb") as handle:
                response = self.session.put(
                    url,
                    data=handle,
                    headers=headers,
                    timeout=self.config.timeout_seconds,
                )
        except requests.RequestException as exc:
            raise TikaUnavailable(f"Tika request failed for {path.name}: {exc}") from exc

        if response.status_code == 422:
            raise TikaExtractionError(f"Tika could not parse {path.name} (HTTP 422)")
        if response.status_code >= 400:
            raise TikaExtractionError(
                f"Tika returned HTTP {response.status_code} for {path.name}"
            )

        try:
            documents = response.json()
        except json.JSONDecodeError as exc:
            raise TikaExtractionError(
                f"Tika returned non-JSON for {path.name}: {exc}"
            ) from exc

        return self._merge(documents)

    @staticmethod
    def _merge(documents: list[dict]) -> Extraction:
        """Fold Tika's per-embedded-document list into one Extraction.

        ``/rmeta`` returns the container first, then each embedded object (PDF
        page images, attachments, ...) in document order. Keeping that order is
        what makes the concatenation deterministic.
        """
        if not documents:
            return Extraction(text="")

        parts: list[str] = []
        parsers: list[str] = []
        exception: str | None = None
        for doc in documents:
            content = _strip_resource_marker(doc.get(_CONTENT_KEY) or "", doc)
            if content.strip():
                parts.append(content.strip())
            parsed_by = doc.get(_PARSER_KEY) or []
            if isinstance(parsed_by, str):
                parsed_by = [parsed_by]
            for parser in parsed_by:
                if parser not in parsers:
                    parsers.append(parser)
            if exception is None and doc.get(_EXCEPTION_KEY):
                exception = str(doc[_EXCEPTION_KEY]).splitlines()[0][:300]

        container = documents[0]
        text, title_dedup = _strip_duplicate_title("\n".join(parts), container)
        return Extraction(
            text=text,
            content_type=str(container.get("Content-Type", "")),
            parsers=[p.rsplit(".", 1)[-1] for p in parsers],
            ocr_used=any(_OCR_PARSER_MARKER in p for p in parsers),
            tika_exception=exception,
            title_dedup=title_dedup,
        )


def _tokens(text: str) -> list[str]:
    """Whitespace-split, casefolded tokens - line breaks are not meaningful."""
    return text.casefold().split()


def _find_token_runs(lines: list[str], target: list[str]) -> list[tuple[int, int]]:
    """Non-overlapping contiguous line spans whose tokens equal `target`.

    Line breaks carry no meaning here: PowerPoint stores a title as one line
    while the slide renders the same words one per line, so the comparison has
    to be on the token stream, not on line equality.
    """
    runs: list[tuple[int, int]] = []
    total = len(lines)
    index = 0
    while index < total:
        if not lines[index].split():
            index += 1
            continue
        accumulated: list[str] = []
        end = index
        matched = False
        while end < total:
            line_tokens = _tokens(lines[end])
            end += 1
            if not line_tokens:
                continue  # blank lines may sit inside a run
            accumulated.extend(line_tokens)
            if accumulated != target[: len(accumulated)]:
                break
            if accumulated == target:
                runs.append((index, end))
                matched = True
                break
        index = end if matched else index + 1
    return runs


def _strip_duplicate_title(text: str, container: dict) -> tuple[str, bool]:
    """Remove a content block that merely repeats the document title metadata.

    PowerPoint copies the first slide's text into ``docProps``; Tika emits that
    title *and* the slide body, so the same words land in the content twice.
    The same document saved as .txt or .pdf has them once, which breaks
    exact-content matching and drags short documents below the threshold.

    Verified against Tika 3.0.0: deleting docProps from a .pptx removes exactly
    one of the two copies.

    Safeguards: the title must be at least two tokens (a one-word title is too
    likely to collide with an ordinary body word), it must appear at least
    twice, and only one occurrence is ever removed - so this cannot delete text
    that appears nowhere else.
    """
    title = ""
    for key in _TITLE_KEYS:
        value = container.get(key)
        if value:
            title = str(value[0] if isinstance(value, list) else value).strip()
            break

    target = _tokens(title)
    if len(target) < 2:
        return text, False

    lines = text.splitlines()
    runs = _find_token_runs(lines, target)
    if len(runs) < 2:
        return text, False

    start, end = runs[0]
    del lines[start:end]
    return "\n".join(lines), True


def _strip_resource_marker(content: str, doc: dict) -> str:
    """Drop the file-name marker Tika emits for an embedded resource.

    An embedded object that yields no text (a slide thumbnail, a logo) still
    produces a block whose only content is its own path, e.g.
    ``/docProps/thumbnail.jpeg``. That is container plumbing, not document
    text, and it differs between formats - so it must not reach the hash.
    """
    path = doc.get("X-TIKA:embedded_resource_path") or ""
    if not path:
        return content
    wanted = path.rsplit("/", 1)[-1].casefold()
    kept = [
        line for line in content.splitlines()
        if line.strip().rsplit("/", 1)[-1].casefold() != wanted
    ]
    return "\n".join(kept)
