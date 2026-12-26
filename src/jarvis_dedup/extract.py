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

import io
import json
import logging
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

import requests

from .config import TikaConfig

log = logging.getLogger("jarvis_dedup.extract")

#: HTTP statuses worth another attempt. 429 is Tika's back-pressure signal and
#: 5xx covers a server still warming up or briefly out of worker threads. A
#: 4xx other than 429 means the request itself is wrong, so retrying is futile.
RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})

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
    """Thin, explicit client for a Tika Server.

    Safe to share across threads. ``requests.Session`` is not documented as
    thread-safe, so each thread gets its own unless a session is injected
    (which the test suite does, with a stub that has no shared state).

    Every request is retried with exponential backoff and full jitter on the
    failures that are worth retrying - a dropped connection, a timeout, or a
    server that is warming up or shedding load. Without this, one transient
    blip in a multi-hour scan permanently marks a file as failed.
    """

    def __init__(self, config: TikaConfig | None = None, session=None) -> None:
        self.config = config or TikaConfig()
        self._injected = session
        self._local = threading.local()

    @property
    def session(self):
        """This thread's session - or the injected one, shared by design."""
        if self._injected is not None:
            return self._injected
        existing = getattr(self._local, "session", None)
        if existing is None:
            existing = requests.Session()
            self._local.session = existing
        return existing

    def _backoff(self, attempt: int) -> float:
        """Exponential backoff with full jitter.

        Full jitter (random between 0 and the cap) rather than a fixed sleep:
        with several workers, a synchronised retry would hit a struggling
        server with exactly the burst that made it struggle.
        """
        ceiling = self.config.retry_backoff_seconds * (2 ** attempt)
        return random.uniform(0.0, min(ceiling, self.config.retry_backoff_max_seconds))

    def _request(self, method: str, url: str, *, what: str, **kwargs):
        """Issue one Tika request, retrying the failures worth retrying.

        Returns the response. Raises TikaUnavailable when the server could not
        be reached at all after every attempt.
        """
        attempts = max(1, self.config.max_retries + 1)
        last_error: Exception | None = None
        # Popped once: a retry needs to call it again, so it must survive the
        # loop. The body is reopened per attempt because a failed request has
        # already consumed the stream.
        body_factory = kwargs.pop("body_factory", None)

        for attempt in range(attempts):
            if attempt:
                delay = self._backoff(attempt - 1)
                log.debug("retry %d/%d for %s in %.2fs",
                          attempt, attempts - 1, what, delay)
                time.sleep(delay)
            opened = body_factory() if body_factory is not None else None
            try:
                if opened is not None:
                    kwargs["data"] = opened
                response = self.session.request(method, url, **kwargs)
            except requests.RequestException as exc:
                last_error = exc
                continue
            finally:
                if opened is not None:
                    opened.close()
                    kwargs.pop("data", None)

            if response.status_code in RETRYABLE_STATUS and attempt < attempts - 1:
                last_error = TikaUnavailable(
                    f"Tika returned HTTP {response.status_code} for {what}")
                continue
            return response

        raise TikaUnavailable(
            f"Tika request failed for {what} after {attempts} attempt(s): "
            f"{last_error}"
        ) from last_error

    # -- health -----------------------------------------------------------
    def version(self) -> str:
        """Return the server version string, e.g. ``Apache Tika 2.9.2``."""
        url = f"{self.config.url.rstrip('/')}/version"
        try:
            response = self._request("GET", url, what="version", timeout=10)
            response.raise_for_status()
        except (requests.RequestException, TikaUnavailable) as exc:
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
            response = self._request("GET", url, what="parser list", timeout=15,
                                     headers={"Accept": "text/plain"})
            response.raise_for_status()
        except requests.RequestException as exc:
            raise TikaUnavailable(f"Cannot list Tika parsers: {exc}") from exc
        return _OCR_PARSER_MARKER in response.text

    # -- extraction -------------------------------------------------------
    def extract(self, path: Path) -> Extraction:
        """Extract text (with OCR where applicable) from a single file."""
        return self._extract(lambda: open(path, "rb"), path.name)

    def extract_bytes(self, data: bytes, name: str = "document") -> Extraction:
        """Extract from bytes already in memory.

        The path-free entry point. Anything that is not a local file - an
        object fetched over SMB or HTTP, a Graph download, a byte string a
        caller already holds - goes through here, so no source has to spill
        to a temporary file just to be read.

        ``name`` is used only for error messages and for Tika's own filename
        hint; it need not exist on disk.
        """
        return self._extract(lambda: io.BytesIO(data), name)

    def _extract(self, body_factory: Callable[[], IO[bytes]], what: str) -> Extraction:
        """One request, one Extraction. ``body_factory`` is called per attempt.

        It is a factory rather than a stream because a retry needs a body
        positioned at zero; a stream consumed by a failed attempt cannot be
        sent again.
        """
        url = f"{self.config.url.rstrip('/')}/rmeta/text"
        response = self._request(
            "PUT", url,
            what=what,
            body_factory=body_factory,
            headers=self.config.headers(),
            timeout=self.config.timeout_seconds,
        )

        if response.status_code == 422:
            raise TikaExtractionError(f"Tika could not parse {what} (HTTP 422)")
        if response.status_code >= 400:
            raise TikaExtractionError(
                f"Tika returned HTTP {response.status_code} for {what}"
            )

        try:
            documents = response.json()
        except json.JSONDecodeError as exc:
            raise TikaExtractionError(
                f"Tika returned non-JSON for {what}: {exc}"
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
