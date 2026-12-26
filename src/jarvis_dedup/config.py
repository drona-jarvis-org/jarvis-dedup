"""Runtime configuration.

Nothing here is hard-coded at a call site: every value has a default, an
environment variable, and (where it makes sense) a command-line flag.
Precedence, highest first:

    1. command-line flag          --threshold 0.85
    2. environment variable       JARVIS_DEDUP_THRESHOLD=0.85
    3. config file                [tool.jarvis_dedup] in jarvis-dedup.toml
    4. the default in this module

Every environment variable is listed in ``ENV_VARS`` below and documented in
docs/configuration.md. ``jarvis-dedup config`` prints the effective values and
where each one came from.

Every value that can change a fingerprint lives in `FingerprintParams`. That
object is written into the store, so a later run can detect that it is about
to compare fingerprints produced under different rules and refuse.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import tomllib
else:
    try:                              # Python 3.11+
        import tomllib
    except ModuleNotFoundError:       # Python 3.10: the backport, pulled in
        try:                          # by the `tomli` dependency marker
            import tomli as tomllib
        except ModuleNotFoundError:   # pragma: no cover - config files are
            tomllib = None            # then simply ignored

#: Every environment variable this project reads, with the setting it drives.
#: Keep in step with docs/configuration.md - a test asserts they match.
ENV_VARS: dict[str, str] = {
    "JARVIS_DEDUP_CONFIG": "path to a TOML config file",
    "JARVIS_DEDUP_ROOT": "project root; all relative paths resolve against it",
    "JARVIS_DEDUP_INPUT_DIR": "folder to scan",
    "JARVIS_DEDUP_STORE": "fingerprint store DSN (path, json://, sqlite://)",
    "JARVIS_DEDUP_KEY_PATH": "file holding the HMAC key",
    "JARVIS_DEDUP_KEY": "HMAC key as hex; overrides the key file entirely",
    "JARVIS_DEDUP_TEXT_STORE": "opt-in extracted-text store DSN (--with-text)",
    "JARVIS_DEDUP_TEXT_PATH": "alias of JARVIS_DEDUP_TEXT_STORE (0.2.0 name)",
    "JARVIS_DEDUP_TEXT_MAX_CHARS": "per-document cap on captured text",
    "JARVIS_DEDUP_LOG_DIR": "where run logs are written",
    "JARVIS_DEDUP_REPORT_DIR": "where reports are written",
    "JARVIS_DEDUP_THRESHOLD": "near-duplicate threshold, 0-1",
    "JARVIS_DEDUP_MAX_FILE_MB": "skip files larger than this",
    "JARVIS_DEDUP_FOLLOW_SYMLINKS": "follow symlinks while scanning",
    "JARVIS_DEDUP_LSH_MIN_FILES": "corpus size at which LSH replaces all-pairs",
    "JARVIS_DEDUP_MAX_PAIR_SCORES": "cap on pair scores kept in the report",
    "JARVIS_DEDUP_SHINGLE_SIZE": "words per shingle",
    "JARVIS_DEDUP_NUM_PERM": "MinHash permutations",
    "JARVIS_DEDUP_MINHASH_SEED": "MinHash permutation seed",
    "JARVIS_DEDUP_STORE_SHINGLE_HASHES": "exact Jaccard (true) vs estimate (false)",
    "JARVIS_DEDUP_WORKERS": "parallel extraction workers (0 = auto)",
    "JARVIS_DEDUP_TIKA_URL": "Tika Server base URL",
    "JARVIS_DEDUP_TIKA_TIMEOUT": "per-request timeout, seconds",
    "JARVIS_DEDUP_TIKA_MAX_RETRIES": "retries per Tika request before giving up",
    "JARVIS_DEDUP_TIKA_RETRY_BACKOFF": "first retry delay, seconds (doubles)",
    "JARVIS_DEDUP_OCR_LANGUAGE": "Tesseract language(s), e.g. eng or eng+deu",
    "JARVIS_DEDUP_OCR_TIMEOUT": "OCR timeout, seconds",
    "JARVIS_DEDUP_OCR_PSM": "Tesseract page segmentation mode",
    "JARVIS_DEDUP_PDF_OCR_STRATEGY": "auto | no_ocr | ocr_only | ocr_and_text",
    "JARVIS_DEDUP_PDF_OCR_DPI": "render DPI for PDF OCR",
    "JARVIS_DEDUP_PDF_SORT_BY_POSITION": "deterministic PDF reading order",
    "JARVIS_DEDUP_OCR_INTERWORD_SPACING": "preserve inter-word spacing in OCR",
}


def _env(name: str) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else None


def _as_bool(value: str) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _coerce(raw: Any, like: Any) -> Any:
    """Convert a string from the environment to the type of the default."""
    if isinstance(raw, str):
        if isinstance(like, bool):
            return _as_bool(raw)
        if isinstance(like, int) and not isinstance(like, bool):
            return int(raw)
        if isinstance(like, float):
            return float(raw)
    return raw

# Bumped whenever normalize_text() changes in a way that alters its output.
NORMALIZER_VERSION = "v1"

# Bumped whenever the fingerprint math (hash construction, shingling, MinHash
# permutation generation) changes.
FINGERPRINT_VERSION = "v1"

# Bumped whenever extraction post-processing changes what text reaches the
# normalizer. v2 removes duplicated title-metadata blocks (OOXML).
EXTRACTOR_VERSION = "v3"


@dataclass(frozen=True)
class FingerprintParams:
    """Parameters that must match across every record in one DB."""

    normalizer_version: str = NORMALIZER_VERSION
    fingerprint_version: str = FINGERPRINT_VERSION
    extractor_version: str = EXTRACTOR_VERSION
    # Digest of the Tika/OCR settings the fingerprints were produced under.
    tika_settings_id: str = ""
    shingle_size: int = 5          # words per shingle (w-shingling)
    num_perm: int = 128            # MinHash signature length
    minhash_seed: int = 1          # fixes the permutation family -> determinism
    # True: keep the keyed shingle-hash set per file so similarity is the
    # EXACT Jaccard rather than a MinHash estimate. Still irreversible; costs
    # roughly 10 KB of JSON per 500 tokens. Off => estimated similarity.
    store_shingle_hashes: bool = True

    @classmethod
    def from_env(cls, overrides: dict | None = None) -> FingerprintParams:
        values = {k: v for k, v in (overrides or {}).items()
                  if k in {f.name for f in fields(cls)}}
        mapping: dict[str, tuple[str, Callable]] = {
            "JARVIS_DEDUP_SHINGLE_SIZE": ("shingle_size", int),
            "JARVIS_DEDUP_NUM_PERM": ("num_perm", int),
            "JARVIS_DEDUP_MINHASH_SEED": ("minhash_seed", int),
            "JARVIS_DEDUP_STORE_SHINGLE_HASHES": ("store_shingle_hashes", _as_bool),
        }
        for var, (attr, cast) in mapping.items():
            if (raw := _env(var)) is not None:
                values[attr] = cast(raw)
        return cls(**values)

    def to_dict(self) -> dict:
        return asdict(self)

    # Recorded with the fingerprints but NOT part of the compatibility check:
    # reporting re-reads existing fingerprints and never re-extracts, so it
    # must not be blocked by OCR settings. Scanning enforces it separately,
    # because that is where new fingerprints would be mixed into old ones.
    INFORMATIONAL = frozenset({"tika_settings_id"})

    def incompatible_with(self, other: dict) -> list[str]:
        """Return the names of fields that differ (empty list == compatible)."""
        mine = self.to_dict()
        return sorted(
            k for k, v in mine.items()
            if k not in self.INFORMATIONAL and other.get(k) != v
        )


@dataclass
class TikaConfig:
    """Apache Tika Server connection + parser knobs.

    All extraction goes through Tika; OCR is performed by Tika's
    TesseractOCRParser, driven by the X-Tika-OCR* / X-Tika-PDF* headers below.
    """

    url: str = "http://localhost:9998"
    timeout_seconds: int = 300
    #: Retries per request on a dropped connection, a timeout, or a 429/5xx.
    #: These change only HOW HARD we try to get the text, never WHAT text we
    #: get, so they are deliberately absent from settings_id().
    max_retries: int = 3
    retry_backoff_seconds: float = 0.5
    retry_backoff_max_seconds: float = 30.0
    ocr_language: str = "eng"
    ocr_timeout_seconds: int = 300
    # Tesseract page segmentation mode. None = Tesseract's own default (3,
    # fully automatic). 11 ("sparse text") is markedly better on screenshots
    # and low-DPI images where text is not laid out in paragraphs.
    ocr_page_seg_mode: str | None = None
    # auto | no_ocr | ocr_only | ocr_and_text  (PDFs)
    pdf_ocr_strategy: str = "auto"
    pdf_ocr_dpi: int = 300
    # Deterministic reading order for PDFs instead of raw content-stream order.
    pdf_sort_by_position: bool = True
    ocr_preserve_interword_spacing: bool = True

    @classmethod
    def from_env(cls, overrides: dict | None = None) -> TikaConfig:
        """Build from defaults, then a config-file section, then the env."""
        cfg = cls(**{k: v for k, v in (overrides or {}).items()
                     if k in {f.name for f in fields(cls)}})
        mapping: dict[str, tuple[str, Callable]] = {
            "JARVIS_DEDUP_TIKA_URL": ("url", str),
            "JARVIS_DEDUP_TIKA_TIMEOUT": ("timeout_seconds", int),
            "JARVIS_DEDUP_TIKA_MAX_RETRIES": ("max_retries", int),
            "JARVIS_DEDUP_TIKA_RETRY_BACKOFF": ("retry_backoff_seconds", float),
            "JARVIS_DEDUP_OCR_LANGUAGE": ("ocr_language", str),
            "JARVIS_DEDUP_OCR_TIMEOUT": ("ocr_timeout_seconds", int),
            "JARVIS_DEDUP_OCR_PSM": ("ocr_page_seg_mode", str),
            "JARVIS_DEDUP_PDF_OCR_STRATEGY": ("pdf_ocr_strategy", str),
            "JARVIS_DEDUP_PDF_OCR_DPI": ("pdf_ocr_dpi", int),
            "JARVIS_DEDUP_PDF_SORT_BY_POSITION": ("pdf_sort_by_position", _as_bool),
            "JARVIS_DEDUP_OCR_INTERWORD_SPACING": (
                "ocr_preserve_interword_spacing", _as_bool),
        }
        for var, (attr, cast) in mapping.items():
            if (raw := _env(var)) is not None:
                setattr(cfg, attr, cast(raw))
        return cfg

    def settings_id(self) -> str:
        """Short digest of the knobs that change what text Tika returns.

        Stored with the fingerprints so that changing an OCR setting cannot
        silently produce fingerprints that are compared against ones built
        under different rules.
        """
        import hashlib

        material = "|".join(str(x) for x in (
            self.ocr_language, self.ocr_page_seg_mode, self.pdf_ocr_strategy,
            self.pdf_ocr_dpi, self.pdf_sort_by_position,
            self.ocr_preserve_interword_spacing,
        ))
        return hashlib.sha256(material.encode()).hexdigest()[:12]

    def headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "X-Tika-OCRLanguage": self.ocr_language,
            "X-Tika-OCRTimeoutSeconds": str(self.ocr_timeout_seconds),
            "X-Tika-OCRpreserveInterwordSpacing": str(
                self.ocr_preserve_interword_spacing
            ).lower(),
            "X-Tika-PDFocrStrategy": self.pdf_ocr_strategy,
            "X-Tika-PDFocrDPI": str(self.pdf_ocr_dpi),
            "X-Tika-PDFsortByPosition": str(self.pdf_sort_by_position).lower(),
        }
        if self.ocr_page_seg_mode is not None:
            headers["X-Tika-OCRpageSegMode"] = str(self.ocr_page_seg_mode)
        return headers


@dataclass
class Config:
    root: Path = field(default_factory=Path.cwd)
    input_dir: Path = Path("input")
    #: Fingerprint store DSN. A bare path selects a backend by extension;
    #: json:// and sqlite:// are explicit. See jarvis_dedup.storage.
    store_dsn: str = "db/fingerprints.json"
    key_path: Path = Path("db/.secret_key")
    #: Opt-in plaintext store for the HTML report. A DSN, exactly like
    #: `store_dsn`: a bare path picks a backend by extension, json:// and
    #: sqlite:// are explicit, and third parties can register their own.
    #: See jarvis_dedup.textstore.
    text_dsn: str = "db/extracted_text.json"
    #: Per-document cap on captured text, so one enormous document cannot
    #: make the HTML report unopenable.
    text_max_chars: int = 200_000
    log_dir: Path = Path("logs")
    report_dir: Path = Path("reports")

    near_threshold: float = 0.95
    max_file_mb: int = 200
    #: Parallel extraction workers. Extraction is dominated by waiting on
    #: Tika over HTTP (OCR on an image takes ~0.6 s), so threads - not
    #: processes - are the right tool: the GIL is released for the whole
    #: request. 0 means "pick for me". The result is byte-identical
    #: regardless of this value; only the wall-clock time changes.
    workers: int = 0
    follow_symlinks: bool = False
    #: Corpus size at which LSH shortlisting replaces all-pairs comparison.
    #: Below it every pair is compared, which is exact and has no recall loss.
    lsh_min_files: int = 500
    #: Cap on how many pair scores are written into a report.
    max_pair_scores: int = 2000

    tika: TikaConfig = field(default_factory=TikaConfig)
    params: FingerprintParams = field(default_factory=FingerprintParams)

    #: Where each effective setting came from, for `jarvis-dedup config`.
    sources: dict = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.root = Path(self.root).resolve()
        for name in ("input_dir", "key_path", "log_dir", "report_dir"):
            value = Path(getattr(self, name))
            if not value.is_absolute():
                value = self.root / value
            setattr(self, name, value)
        self.store_dsn = _resolve_store_dsn(str(self.store_dsn), self.root)
        self.text_dsn = _resolve_text_dsn(str(self.text_dsn), self.root)

    def effective_workers(self) -> int:
        """Resolve ``workers=0`` into a real thread count.

        The work is I/O-bound, so the useful count is not the core count.
        We allow more threads than cores but cap at 16: beyond that the Tika
        server, not the client, becomes the bottleneck, and a flood of
        concurrent OCR jobs will make it start shedding requests.
        """
        if self.workers > 0:
            return self.workers
        return max(1, min(16, (os.cpu_count() or 4) * 2))

    # -- backwards compatibility -----------------------------------------
    @property
    def db_path(self) -> Path:
        """The store as a filesystem path, when it is one.

        Retained because 0.1.0 exposed `db_path`; prefer `store_dsn`.
        """
        from .storage import parse_dsn
        _, base, _ = parse_dsn(self.store_dsn)
        return Path(base)

    @db_path.setter
    def db_path(self, value) -> None:
        self.store_dsn = _resolve_store_dsn(str(value), self.root)

    @property
    def text_path(self) -> Path:
        """The text store as a filesystem path, when it is one.

        Retained because 0.2.0 exposed `text_path`; prefer `text_dsn`.
        """
        from .textstore import parse_text_dsn
        _, base, _ = parse_text_dsn(self.text_dsn)
        return Path(base)

    @text_path.setter
    def text_path(self, value) -> None:
        self.text_dsn = _resolve_text_dsn(str(value), self.root)

    # -- construction -----------------------------------------------------
    @classmethod
    def from_env(cls, config_file: str | Path | None = None) -> Config:
        """Defaults, overlaid by a TOML config file, overlaid by the env."""
        file_values, file_path = _read_config_file(config_file)
        sources: dict[str, str] = {}

        root = Path(_env("JARVIS_DEDUP_ROOT")
                    or file_values.get("root")
                    or Path.cwd()).resolve()

        simple: dict[str, tuple[str, Any]] = {
            "input_dir": ("JARVIS_DEDUP_INPUT_DIR", cls.input_dir),
            "store_dsn": ("JARVIS_DEDUP_STORE", cls.store_dsn),
            "key_path": ("JARVIS_DEDUP_KEY_PATH", cls.key_path),
            "text_dsn": ("JARVIS_DEDUP_TEXT_STORE", cls.text_dsn),
            "text_max_chars": ("JARVIS_DEDUP_TEXT_MAX_CHARS", cls.text_max_chars),
            "log_dir": ("JARVIS_DEDUP_LOG_DIR", cls.log_dir),
            "report_dir": ("JARVIS_DEDUP_REPORT_DIR", cls.report_dir),
            "near_threshold": ("JARVIS_DEDUP_THRESHOLD", cls.near_threshold),
            "max_file_mb": ("JARVIS_DEDUP_MAX_FILE_MB", cls.max_file_mb),
            "workers": ("JARVIS_DEDUP_WORKERS", cls.workers),
            "follow_symlinks": ("JARVIS_DEDUP_FOLLOW_SYMLINKS", cls.follow_symlinks),
            "lsh_min_files": ("JARVIS_DEDUP_LSH_MIN_FILES", cls.lsh_min_files),
            "max_pair_scores": ("JARVIS_DEDUP_MAX_PAIR_SCORES", cls.max_pair_scores),
        }
        values: dict[str, Any] = {"root": root}
        for name, (var, default) in simple.items():
            if (raw := _env(var)) is not None:
                values[name] = _coerce(raw, default)
                sources[name] = f"env:{var}"
            elif name in file_values:
                values[name] = _coerce(file_values[name], default)
                sources[name] = f"file:{file_path}"
            else:
                sources[name] = "default"

        # 0.2.0 spelled this JARVIS_DEDUP_TEXT_PATH. Honour it when the
        # current name is unset, so an existing deployment keeps working.
        if sources.get("text_dsn") != "env:JARVIS_DEDUP_TEXT_STORE":
            if (legacy := _env("JARVIS_DEDUP_TEXT_PATH")) is not None:
                values["text_dsn"] = legacy
                sources["text_dsn"] = "env:JARVIS_DEDUP_TEXT_PATH"

        cfg = cls(
            **values,
            tika=TikaConfig.from_env(file_values.get("tika")),
            params=FingerprintParams.from_env(file_values.get("fingerprint")),
        )
        cfg.sources = sources
        return cfg

    def effective(self) -> dict:
        """Flat view of the settings in play, for display."""
        out = {
            "root": str(self.root), "input_dir": str(self.input_dir),
            "store_dsn": self.store_dsn, "key_path": str(self.key_path),
            "text_dsn": self.text_dsn,
            "text_max_chars": self.text_max_chars,
            "log_dir": str(self.log_dir),
            "report_dir": str(self.report_dir),
            "near_threshold": self.near_threshold,
            "max_file_mb": self.max_file_mb,
            "workers": self.workers,
            "effective_workers": self.effective_workers(),
            "follow_symlinks": self.follow_symlinks,
            "lsh_min_files": self.lsh_min_files,
            "max_pair_scores": self.max_pair_scores,
        }
        out.update({f"tika.{k}": v for k, v in asdict(self.tika).items()})
        out.update({f"fingerprint.{k}": v for k, v in self.params.to_dict().items()})
        return out


def _resolve_store_dsn(dsn: str, root: Path) -> str:
    """Make a bare relative path absolute; leave real DSNs untouched."""
    from .storage import parse_dsn
    scheme, base, _ = parse_dsn(dsn)
    if scheme in ("json", "sqlite", "sqlite3") and "://" not in dsn:
        path = Path(base)
        if not path.is_absolute():
            return str(root / path)
    return dsn


def _resolve_text_dsn(dsn: str, root: Path) -> str:
    """Make a bare relative path absolute; leave real DSNs untouched."""
    from .textstore import parse_text_dsn
    scheme, base, _ = parse_text_dsn(dsn)
    if scheme in ("json", "sqlite", "sqlite3") and "://" not in dsn:
        path = Path(base)
        if not path.is_absolute():
            return str(root / path)
    return dsn


def _read_config_file(explicit: str | Path | None) -> tuple[dict, str | None]:
    """Load [tool.jarvis_dedup] from a TOML file, if one is in play."""
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    elif (from_env := _env("JARVIS_DEDUP_CONFIG")):
        candidates.append(Path(from_env))
    else:
        candidates += [Path.cwd() / "jarvis-dedup.toml",
                       Path.cwd() / "pyproject.toml"]

    for path in candidates:
        if not path.is_file() or tomllib is None:
            continue
        try:
            with open(path, "rb") as handle:
                data = tomllib.load(handle)
        except Exception:                      # noqa: BLE001 - never fatal
            continue
        section = data.get("tool", {}).get("jarvis_dedup")
        if section is None and path.name != "pyproject.toml":
            section = data.get("jarvis_dedup")
        if section:
            return dict(section), str(path)
    return {}, None
