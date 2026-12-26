"""The public Python API.

Everything here is a façade over machinery that already existed for the CLI.
The point is that a caller embedding this library should not have to know
about ``Permutations``, HMAC keys, DSNs or Tika sessions to ask the only two
questions that matter:

    "are these two documents the same?"          -> compare_files
    "is this document already in my corpus?"     -> Deduper.find_similar

Nothing in here starts a server or a background process. A caller drives it,
not the other way round.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .config import Config
from .dedup import run_dedup
from .extract import Extraction, TikaExtractor
from .fingerprint import (
    Fingerprint,
    Permutations,
    bytes_hash,
    exact_jaccard,
    file_hash,
    fingerprint_text,
    minhash_jaccard,
    shingle_hash,
)
from .normalize import normalize_text, shingles, tokenize

if TYPE_CHECKING:  # pragma: no cover
    from .store import FingerprintStore

__all__ = [
    "Comparison",
    "Deduper",
    "Match",
    "compare_bytes",
    "compare_files",
    "compare_texts",
]

#: Returned by every comparison. Ordered from strongest to weakest.
IDENTICAL = "identical"
SAME_CONTENT = "same-content"
NEAR_DUPLICATE = "near-duplicate"
DISTINCT = "distinct"


@dataclass(frozen=True)
class Comparison:
    """The verdict on one pair of documents.

    ``tier`` is the headline. The rest is there so a caller can explain the
    verdict to a human without re-deriving it:

    ``identical``
        The raw bytes match. Same file, copied.
    ``same-content``
        Different bytes, identical text once normalised. This is the
        format-blind case - the PDF and the DOCX of one contract.
    ``near-duplicate``
        Similarity at or above the threshold.
    ``distinct``
        Below the threshold.
    """

    tier: str
    similarity: float
    threshold: float
    same_bytes: bool = False
    same_content: bool = False
    ocr_used: bool = False
    token_counts: tuple[int, int] = (0, 0)
    note: str = ""

    @property
    def is_duplicate(self) -> bool:
        """True for any tier a caller would act on."""
        return self.tier != DISTINCT

    def __bool__(self) -> bool:
        return self.is_duplicate


@dataclass(frozen=True)
class Match:
    """One corpus document that resembles the queried one."""

    file_id: str
    path: str
    tier: str
    similarity: float


@dataclass
class _Prepared:
    """A document reduced to the only things a comparison needs."""

    fingerprint: Fingerprint
    shingle_hashes: set[int]
    ocr_used: bool
    byte_hash: str = ""


def _ephemeral_key() -> bytes:
    """A key that lives for one call and is never written anywhere.

    A one-shot comparison has nothing to persist, so it has nothing to
    protect later. Both documents are hashed under the same key, which is
    all a comparison needs. Using the on-disk corpus key here instead would
    mean a throwaway question could leave fingerprints of a document the
    caller never meant to index.
    """
    return os.urandom(32)


def _prepare(
    text: str,
    key: bytes,
    perms: Permutations,
    shingle_size: int,
    *,
    ocr_used: bool = False,
    byte_hash: str = "",
) -> _Prepared:
    normalized = normalize_text(text)
    tokens = tokenize(normalized)
    shingle_list = shingles(tokens, shingle_size)
    hashes = {shingle_hash(s, key) for s in shingle_list}
    return _Prepared(
        fingerprint=fingerprint_text(
            normalized, tokens, shingle_list, key, perms, store_shingle_hashes=False
        ),
        shingle_hashes=hashes,
        ocr_used=ocr_used,
        byte_hash=byte_hash,
    )


def _verdict(
    left: _Prepared,
    right: _Prepared,
    threshold: float,
    *,
    approx: bool = False,
) -> Comparison:
    same_bytes = bool(left.byte_hash) and left.byte_hash == right.byte_hash
    same_content = left.fingerprint.content_hash == right.fingerprint.content_hash
    ocr = left.ocr_used or right.ocr_used
    counts = (left.fingerprint.token_count, right.fingerprint.token_count)

    if same_bytes:
        return Comparison(IDENTICAL, 1.0, threshold, True, True, ocr, counts,
                          "byte-identical files")
    if same_content:
        return Comparison(SAME_CONTENT, 1.0, threshold, False, True, ocr, counts,
                          "identical text; the files differ only in format or encoding")

    if not left.shingle_hashes or not right.shingle_hashes:
        return Comparison(
            DISTINCT, 0.0, threshold, False, False, ocr, counts,
            "at least one document has no comparable text "
            "(too short to shingle, or no text could be extracted)",
        )

    if approx:
        score = minhash_jaccard(left.fingerprint.minhash, right.fingerprint.minhash)
    else:
        score = exact_jaccard(left.shingle_hashes, right.shingle_hashes)

    tier = NEAR_DUPLICATE if score >= threshold else DISTINCT
    return Comparison(tier, score, threshold, False, False, ocr, counts)


def compare_texts(
    left: str,
    right: str,
    *,
    threshold: float = 0.95,
    shingle_size: int = 5,
    num_perm: int = 128,
    minhash_seed: int = 1,
    approx: bool = False,
) -> Comparison:
    """Compare two strings. No Tika, no store, no key on disk.

    The cheapest entry point in the library: if you already have the text,
    nothing else is needed.

        >>> compare_texts("the cat sat on the mat", "the cat sat on the mat").tier
        'same-content'
    """
    key = _ephemeral_key()
    perms = Permutations.build(num_perm, minhash_seed)
    return _verdict(
        _prepare(left, key, perms, shingle_size),
        _prepare(right, key, perms, shingle_size),
        threshold,
        approx=approx,
    )


def compare_bytes(
    left: bytes,
    right: bytes,
    *,
    left_name: str = "left",
    right_name: str = "right",
    threshold: float = 0.95,
    shingle_size: int = 5,
    num_perm: int = 128,
    minhash_seed: int = 1,
    approx: bool = False,
    extractor: TikaExtractor | None = None,
    tika_url: str | None = None,
) -> Comparison:
    """Compare two documents held in memory. Needs a Tika server.

    For callers whose documents never touch a disk - an upload handler, a
    message queue consumer, an object fetched from a bucket.
    """
    extractor = extractor or _default_extractor(tika_url)
    key = _ephemeral_key()
    perms = Permutations.build(num_perm, minhash_seed)

    def one(data: bytes, name: str) -> _Prepared:
        got: Extraction = extractor.extract_bytes(data, name)
        return _prepare(
            got.text, key, perms, shingle_size,
            ocr_used=got.ocr_used, byte_hash=bytes_hash(data),
        )

    return _verdict(one(left, left_name), one(right, right_name),
                    threshold, approx=approx)


def compare_files(
    left: str | Path,
    right: str | Path,
    *,
    threshold: float = 0.95,
    shingle_size: int = 5,
    num_perm: int = 128,
    minhash_seed: int = 1,
    approx: bool = False,
    extractor: TikaExtractor | None = None,
    tika_url: str | None = None,
) -> Comparison:
    """Compare two files on disk. Needs a Tika server.

    Stores nothing, anywhere. No fingerprint database is created or touched,
    and the HMAC key used lives only for the duration of the call - so asking
    a one-off question leaves no trace of either document.

        >>> result = compare_files("contract.pdf", "contract.docx")
        >>> result.tier, round(result.similarity, 2)
        ('same-content', 1.0)
    """
    extractor = extractor or _default_extractor(tika_url)
    key = _ephemeral_key()
    perms = Permutations.build(num_perm, minhash_seed)

    def one(path: str | Path) -> _Prepared:
        path = Path(path)
        got: Extraction = extractor.extract(path)
        return _prepare(
            got.text, key, perms, shingle_size,
            ocr_used=got.ocr_used, byte_hash=file_hash(path),
        )

    return _verdict(one(left), one(right), threshold, approx=approx)


def _as_existing_file(document: str | Path) -> Path | None:
    """The path this refers to, or None if it is text rather than a path.

    ``Path(text).is_file()`` is not safe to ask of arbitrary text. On
    Linux and macOS a string longer than the filesystem's name limit
    raises ``OSError: File name too long`` rather than answering False, so
    ``find_similar(a_long_document)`` - a documented call - crashed.

    Python 3.14 happens to swallow that, which is why it passed locally and
    failed on every CI runner from 3.10 to 3.13. Hence both guards: reject
    what cannot be a path before asking, and treat the ask itself as
    fallible.
    """
    if isinstance(document, Path):
        return document if document.is_file() else None

    text = str(document)
    # Nothing that looks like this is a path a caller meant.
    if not text or "\n" in text or "\x00" in text or len(text) > 1024:
        return None
    try:
        path = Path(text)
        return path if path.is_file() else None
    except (OSError, ValueError):
        return None


def _default_extractor(tika_url: str | None) -> TikaExtractor:
    config = Config.from_env()
    if tika_url:
        config.tika.url = tika_url
    return TikaExtractor(config.tika)


class Deduper:
    """An indexed corpus you can add to and query.

    Wraps the same scan-and-group machinery the CLI uses, so a corpus built
    here is byte-for-byte the one ``jarvis-dedup`` would build, and either
    can read the other's store.

        >>> with Deduper(store="sqlite:///fp.db") as dd:
        ...     dd.add_folder("/mnt/share/legal")
        ...     for hit in dd.find_similar("incoming.pdf"):
        ...         print(hit.path, hit.similarity)

    Unlike :func:`compare_files`, this *does* persist: fingerprints go to the
    store and the HMAC key is created on disk if absent, because a corpus you
    cannot add to incrementally is not a corpus. Still no extracted text,
    unless ``with_text=True``.
    """

    def __init__(
        self,
        store: str | None = None,
        *,
        root: str | Path | None = None,
        threshold: float | None = None,
        shingle_size: int | None = None,
        num_perm: int | None = None,
        approx: bool | None = None,
        with_text: bool = False,
        text_store: str | None = None,
        tika_url: str | None = None,
        config: Config | None = None,
        extractor: TikaExtractor | None = None,
    ) -> None:
        from .config import FingerprintParams
        from .dedup import select_bands
        from .store import FingerprintStore, load_or_create_key

        self.config = config or Config.from_env()
        if root is not None:
            self.config.root = Path(root)
        if store is not None:
            self.config.store_dsn = store
        if text_store is not None:
            self.config.text_dsn = text_store
        if threshold is not None:
            self.config.near_threshold = threshold
        if tika_url is not None:
            self.config.tika.url = tika_url

        # Rebuild params the same way the CLI does, so a store written here
        # and one written by `jarvis-dedup` are interchangeable.
        self._approx = bool(approx)
        self.config.params = FingerprintParams(
            shingle_size=shingle_size or self.config.params.shingle_size,
            num_perm=num_perm or self.config.params.num_perm,
            store_shingle_hashes=not self._approx,
            tika_settings_id=self.config.tika.settings_id(),
        )

        self._with_text = with_text
        # Lazy: a caller that only ever supplies text must never need Tika,
        # and "never built one" is a stronger guarantee than "never used it".
        self._extractor = extractor
        self.key = load_or_create_key(self.config.key_path)
        bands, rows = select_bands(
            self.config.near_threshold, self.config.params.num_perm
        )
        self._store: FingerprintStore = FingerprintStore(
            self.config.store_dsn, self.config.params, self.key,
            bands=bands, rows=rows,
        )
        self._store.load()
        self._perms = Permutations.build(
            self.config.params.num_perm, self.config.params.minhash_seed
        )

    @property
    def extractor(self) -> TikaExtractor:
        """Built on first use. Text-only callers never trigger this."""
        if self._extractor is None:
            self._extractor = TikaExtractor(self.config.tika)
        return self._extractor

    @extractor.setter
    def extractor(self, value) -> None:
        self._extractor = value

    # -- text in, no extractor ---------------------------------------------
    def add_text(
        self,
        key: str,
        text: str,
        *,
        name: str | None = None,
        size: int | None = None,
    ) -> str:
        """Index text you have already extracted. Tika is never contacted.

        For callers whose pipeline already produced the text - a DSPM scan,
        an OCR step, a content service. The fingerprint is identical to the
        one this library would derive from the same text itself, so a corpus
        can mix both routes freely.

            dd.add_text("doc-4471", extracted_text, name="invoice.pdf")
        """
        prepared = _prepare(text, self.key, self._perms,
                            self.config.params.shingle_size)
        record = self._record(
            key, name or key, name or key,
            len(text) if size is None else size,
            prepared, Extraction(text="", content_type="text/plain"),
        )
        record["file_sha256"] = ""   # no bytes were seen; do not imply one
        record["extracted"] = False
        self._store.upsert(record)
        return key

    def check(
        self, text: str, *, threshold: float | None = None, limit: int | None = None
    ) -> list[Match]:
        """Match already-extracted text against the corpus. No Tika.

        The read-only twin of :meth:`add_text`, and the call a service
        front-end wants: text in, verdicts out, nothing indexed and nothing
        written.
        """
        threshold = self.config.near_threshold if threshold is None else threshold
        probe = _prepare(text, self.key, self._perms,
                         self.config.params.shingle_size)
        matches: list[Match] = []
        for record in self._store.ok_records():
            tier, score = self._score_against(probe, record, threshold)
            if tier != DISTINCT:
                matches.append(Match(
                    file_id=record.get("file_id", ""),
                    path=record.get("path", record.get("file_name", "")),
                    tier=tier, similarity=score,
                ))
        order = {IDENTICAL: 0, SAME_CONTENT: 1, NEAR_DUPLICATE: 2}
        matches.sort(key=lambda m: (order.get(m.tier, 3), -m.similarity, m.path))
        return matches[:limit] if limit else matches

    # -- indexing ---------------------------------------------------------
    def add_folder(
        self,
        path: str | Path | None = None,
        *,
        rebuild: bool = False,
        prune: bool = False,
        workers: int | None = None,
    ):
        """Scan a directory into the corpus. Returns the run's ``ScanStats``.

        ``prune`` defaults to False here, the opposite of the CLI. A library
        caller adding one folder to a corpus assembled from several should
        not have records for every *other* folder silently deleted because
        those files are not under this path.
        """
        from .pipeline import scan

        if path is not None:
            self.config.input_dir = Path(path)
        text_store = self._open_text_store() if self._with_text else None
        try:
            return scan(
                self.config, self._store, self.key, self.extractor,
                rebuild=rebuild, prune=prune, text_store=text_store,
                workers=workers,
            )
        finally:
            if text_store is not None:
                text_store.save()
                text_store.close()

    def add_source(self, source, *, workers: int | None = None) -> int:
        """Index everything in a :class:`~jarvis_dedup.sources.Source`.

        The path that makes a remote share work. Items are read as bytes and
        extracted without ever touching local disk, so nothing is left in a
        temporary directory for someone to find later.

            from jarvis_dedup.sources import open_source
            with open_source("smb://fileserver/legal") as src:
                dd.add_source(src)

        Returns the number of items fingerprinted. Sequential for now: the
        parallel path lives in `pipeline.scan`, which is still filesystem-
        bound, and a half-parallel implementation here would be a second
        thing to keep honest about determinism.
        """
        from .pipeline import file_id_for  # noqa: F401  (kept symmetrical)

        indexed = 0
        seen_hashes: dict[str, str] = {}
        for item in source.list():
            existing = self._store.get(item.key)
            if existing and item.version and existing.get("version") == item.version:
                seen_hashes.setdefault(item.content_hash, item.key)
                continue  # unchanged since last run

            # A source that already knows a content hash lets byte-identical
            # duplicates be found without transferring anything. On a large
            # tenant this is most of the duplicates for none of the egress.
            if item.content_hash:
                twin = seen_hashes.get(item.content_hash)
                if twin is not None:
                    self._store.upsert(self._mirror_of(twin, item))
                    indexed += 1
                    continue
                seen_hashes[item.content_hash] = item.key

            data = source.read(item)
            got = self.extractor.extract_bytes(data, item.name)
            prepared = _prepare(
                got.text, self.key, self._perms,
                self.config.params.shingle_size,
                ocr_used=got.ocr_used, byte_hash=bytes_hash(data),
            )
            self._store.upsert(self._record(item.key, item.name,
                                            item.extra.get("uri", item.key),
                                            item.size, prepared, got,
                                            version=item.version))
            indexed += 1
        self._store.save()
        return indexed

    def add_file(self, path: str | Path) -> str:
        """Fingerprint one file into the corpus. Returns its file id."""
        from .pipeline import file_id_for

        path = Path(path)
        got = self.extractor.extract(path)
        prepared = _prepare(
            got.text, self.key, self._perms, self.config.params.shingle_size,
            ocr_used=got.ocr_used, byte_hash=file_hash(path),
        )
        file_id = file_id_for(path, self.config.root)
        self._store.upsert(self._record(
            file_id, path.name, str(path), path.stat().st_size, prepared, got,
        ))
        return file_id

    def _mirror_of(self, twin_key: str, item) -> dict:
        """Record an item proved byte-identical to one already indexed.

        The source vouched for the content hash, so the fingerprint is the
        twin's by definition. `source_hash` records *why* this was never
        downloaded, so a later reader can tell this row from one that was
        actually extracted.
        """
        twin = dict(self._store.get(twin_key) or {})
        twin.update({
            "file_id": item.key,
            "file_name": item.name,
            "path": item.extra.get("uri", item.key),
            "size": item.size,
            "version": item.version,
            "source_hash": item.content_hash,
            "extracted": False,
        })
        return twin

    def _record(self, file_id, name, location, size, prepared, extraction,
                version: str = "") -> dict:
        record = {
            "file_id": file_id,
            "file_name": name,
            "path": location,
            "size": size,
            "file_sha256": prepared.byte_hash,
            "content_hash": prepared.fingerprint.content_hash,
            "minhash": prepared.fingerprint.minhash,
            "shingle_hashes": sorted(prepared.shingle_hashes),
            "token_count": prepared.fingerprint.token_count,
            "content_type": extraction.content_type,
            "ocr_used": extraction.ocr_used,
            "status": "ok",
        }
        if version:
            record["version"] = version
        return record

    def save(self) -> None:
        """Flush the store to its backend."""
        self._store.save()

    # -- querying ---------------------------------------------------------
    def find_similar(
        self,
        document: str | Path | bytes,
        *,
        threshold: float | None = None,
        limit: int | None = None,
        index: bool = False,
    ) -> list[Match]:
        """Find corpus documents resembling one that need not be in it.

        ``document`` may be a path, raw bytes, or text already extracted.
        The query document is **not** added to the corpus unless
        ``index=True`` - asking a question should not change the answer to
        the next one.
        """
        threshold = self.config.near_threshold if threshold is None else threshold
        probe = self._prepare_query(document)

        matches: list[Match] = []
        for record in self._store.ok_records():
            tier, score = self._score_against(probe, record, threshold)
            if tier != DISTINCT:
                matches.append(Match(
                    file_id=record.get("file_id", ""),
                    path=record.get("path", record.get("file_name", "")),
                    tier=tier,
                    similarity=score,
                ))

        order = {IDENTICAL: 0, SAME_CONTENT: 1, NEAR_DUPLICATE: 2}
        matches.sort(key=lambda m: (order.get(m.tier, 3), -m.similarity, m.path))
        if index and isinstance(document, (str, Path)) and Path(str(document)).exists():
            self.add_file(document)
        return matches[:limit] if limit else matches

    def groups(self, *, threshold: float | None = None, include_exact: bool = False):
        """Group the whole corpus. Returns a ``DedupResult``."""
        return run_dedup(
            list(self._store.ok_records()),
            threshold if threshold is not None else self.config.near_threshold,
            self.config.params.num_perm,
            use_exact_jaccard=not self._approx,
            include_exact_in_near=include_exact,
        )

    # -- plumbing ---------------------------------------------------------
    def _prepare_query(self, document: str | Path | bytes) -> _Prepared:
        if isinstance(document, bytes):
            got = self.extractor.extract_bytes(document, "query")
            return _prepare(got.text, self.key, self._perms,
                            self.config.params.shingle_size,
                            ocr_used=got.ocr_used, byte_hash=bytes_hash(document))
        candidate = _as_existing_file(document)
        if candidate is not None:
            got = self.extractor.extract(candidate)
            return _prepare(got.text, self.key, self._perms,
                            self.config.params.shingle_size,
                            ocr_used=got.ocr_used, byte_hash=file_hash(candidate))
        # Not a path that exists - treat it as text the caller already has.
        return _prepare(str(document), self.key, self._perms,
                        self.config.params.shingle_size)

    def _score_against(
        self, probe: _Prepared, record: dict, threshold: float
    ) -> tuple[str, float]:
        if probe.byte_hash and record.get("file_sha256") == probe.byte_hash:
            return IDENTICAL, 1.0
        if record.get("content_hash") == probe.fingerprint.content_hash:
            return SAME_CONTENT, 1.0
        stored = record.get("shingle_hashes")
        if stored and probe.shingle_hashes:
            score = exact_jaccard(probe.shingle_hashes, set(stored))
        else:
            score = minhash_jaccard(probe.fingerprint.minhash, record.get("minhash") or [])
        return (NEAR_DUPLICATE if score >= threshold else DISTINCT), score

    def _open_text_store(self):
        from .textstore import TextStore

        store = TextStore(self.config.text_dsn,
                          max_chars=self.config.text_max_chars)
        store.load()
        return store

    # -- lifecycle --------------------------------------------------------
    def close(self) -> None:
        self._store.save()
        self._store.close()

    def __enter__(self) -> Deduper:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __len__(self) -> int:
        return sum(1 for _ in self._store.ok_records())
