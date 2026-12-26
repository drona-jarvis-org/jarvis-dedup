"""What jarvis-dedup can read, and how confident we are about each claim.

Apache Tika is the only text source in this project, so the reach is Tika's
reach - over 1,600 media types. Claiming all of them would be dishonest:
"Tika declares a parser" and "we have run this through the pipeline and
checked the result" are very different statements.

So formats are reported in three tiers, and the distinction is kept
everywhere it appears - here, in the CLI, in FORMATS.md and in the README:

    VERIFIED   exercised by this repository's own test suite. If something
               here stops working, CI fails. Deliberately *not* "the
               maintainer tried it once on their own documents": a tier
               anyone can re-verify from a clean checkout is worth
               something, one resting on a private corpus is not.
    SUPPORTED  Tika ships a parser and the format is in common use. Expected
               to work; not pinned by a test in this repository.
    DECLARED   everything else Tika advertises. `jarvis-dedup formats --live`
               asks your running server for the real list.

Matching is format-blind. Once text has been extracted and normalised, a
.docx and a .pdf of the same document are the same string, so they produce
the same hash. Nothing downstream of extraction knows or cares what the file
was. That is the whole reason cross-format matching works, and it is why
this list is about *reading* files, not about matching them.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Format:
    extensions: tuple[str, ...]
    media_type: str
    note: str = ""


#: Exercised end-to-end, with the extracted text checked by eye or by test.
VERIFIED: tuple[Format, ...] = (
    Format((".txt",), "text/plain", "any encoding Tika detects"),
    Format((".pdf",), "application/pdf", "text layer, or OCR when there is none"),
    Format((".docx",), "application/vnd.openxmlformats-...wordprocessingml.document"),
    Format((".pptx",), "application/vnd.openxmlformats-...presentationml.presentation",
           "slide text; duplicated title metadata is removed"),
    Format((".png",), "image/png", "scanned text, read by OCR"),
    Format((".jpg", ".jpeg"), "image/jpeg", "scanned text, read by OCR"),
)

#: Tika ships a parser and the format is common. Not pinned by a test here.
SUPPORTED: tuple[Format, ...] = (
    Format((".xlsx",), "application/vnd.openxmlformats-...spreadsheetml.sheet",
           "cell values, every sheet; checked by hand, not pinned by CI"),
    Format((".doc",), "application/msword", "legacy Word"),
    Format((".xls",), "application/vnd.ms-excel", "legacy Excel"),
    Format((".ppt",), "application/vnd.ms-powerpoint", "legacy PowerPoint"),
    Format((".odt", ".ods", ".odp"), "application/vnd.oasis.opendocument.*",
           "OpenDocument"),
    Format((".rtf",), "application/rtf"),
    Format((".html", ".htm"), "text/html", "tags stripped, text kept"),
    Format((".xml",), "application/xml"),
    Format((".csv", ".tsv"), "text/csv"),
    Format((".md",), "text/markdown"),
    Format((".epub",), "application/epub+zip"),
    Format((".eml",), "message/rfc822", "email body and headers"),
    Format((".msg",), "application/vnd.ms-outlook"),
    Format((".zip", ".tar", ".gz", ".7z"), "application/zip",
           "archives are walked; each entry is extracted in order"),
)

#: OCR, by Tika's TesseractOCRParser. Read live from Tika 3.0.0 with
#: Tesseract 5.5.3; `formats --live` re-reads it from your own server.
OCR_EXTENSIONS: tuple[str, ...] = (
    ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".jp2", ".jpx", ".ppm",
)

#: What Tika 3.0.0 declares in total, for context. Not a support claim.
TIKA_DECLARED_MEDIA_TYPES = 1682
TIKA_PARSER_COUNT = 84


def verified_extensions() -> list[str]:
    return sorted({e for f in VERIFIED for e in f.extensions})


def supported_extensions() -> list[str]:
    return sorted({e for f in (*VERIFIED, *SUPPORTED) for e in f.extensions})


def is_ocr_extension(extension: str) -> bool:
    """True when this extension reaches text only by OCR."""
    return extension.lower() in OCR_EXTENSIONS


def render(live: dict | None = None) -> str:
    """Human-readable summary. `live` is the output of `probe()`, if taken."""
    out: list[str] = []
    out.append("Text extraction is done entirely by Apache Tika, so what")
    out.append("jarvis-dedup can read is what your Tika server can read.")
    out.append("")
    out.append("Matching itself is format-blind: once text is extracted and")
    out.append("normalised, a .docx and a .pdf of the same document are the")
    out.append("same string and produce the same hash.")
    out.append("")

    # One column width across both tables, wide enough for the longest
    # entry in either, so the two read as one list.
    width = max(len(" ".join(f.extensions)) for f in (*VERIFIED, *SUPPORTED)) + 2

    out.append("VERIFIED - exercised by the test suite; CI fails if these break")
    for fmt in VERIFIED:
        exts = " ".join(fmt.extensions)
        ocr = "  [OCR]" if any(is_ocr_extension(e) for e in fmt.extensions) else ""
        out.append(f"    {exts:<{width}}{fmt.note}{ocr}".rstrip())

    out.append("")
    out.append("SUPPORTED - Tika ships a parser; not pinned by CI")
    for fmt in SUPPORTED:
        out.append(f"    {' '.join(fmt.extensions):<{width}}{fmt.note}".rstrip())

    out.append("")
    out.append("OCR - images reach text only this way, and only when the Tika")
    out.append("      server has Tesseract (check with `jarvis-dedup doctor`)")
    out.append(f"    {' '.join(OCR_EXTENSIONS)}")

    out.append("")
    if live:
        out.append(f"YOUR SERVER - {live.get('version', 'unknown')}")
        out.append(f"    media types declared : {live.get('media_types', '?')}")
        out.append(f"    parsers              : {live.get('parsers', '?')}")
        ocr_state = "AVAILABLE" if live.get("ocr") else "NOT INSTALLED"
        out.append(f"    OCR (Tesseract)      : {ocr_state}")
        if not live.get("ocr"):
            out.append("    ^ images will yield NO text. Use the apache/tika:*-full")
            out.append("      image, or `docker compose up -d`.")
    else:
        out.append(f"DECLARED - Tika 3.0.0 advertises {TIKA_DECLARED_MEDIA_TYPES} media "
                   f"types across {TIKA_PARSER_COUNT} parsers.")
        out.append("    Run `jarvis-dedup formats --live` to ask your own server.")
    return "\n".join(out)


def probe(extractor) -> dict:
    """Ask a running Tika server what it actually supports.

    Returns a dict for `render`. Raises TikaUnavailable if there is no server,
    which the caller reports rather than guessing.
    """
    info: dict = {"version": extractor.version(), "ocr": extractor.ocr_available()}
    base = extractor.config.url.rstrip("/")
    for key, endpoint in (("media_types", "/mime-types"), ("parsers", "/parsers")):
        try:
            response = extractor.session.get(
                endpoint if endpoint.startswith("http") else base + endpoint,
                timeout=15, headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            payload = response.json()
        except Exception:  # noqa: BLE001 - a count is nice to have, never fatal
            continue
        if key == "media_types":
            info[key] = len(payload)
        else:
            info[key] = _count_parsers(payload)
    return info


def _count_parsers(node: dict) -> int:
    """Tika returns parsers as a tree; count every named node in it."""
    total = 1 if node.get("name") else 0
    for child in node.get("children") or ():
        total += _count_parsers(child)
    return total
