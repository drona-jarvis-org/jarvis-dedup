"""Scan pipeline: discover -> Tika extract -> normalize -> fingerprint -> store.

The only place where document text exists is a local variable inside
``_fingerprint_file``. It is never logged, never returned and never written to
disk; it is discarded as soon as the hashes are computed.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config
from .extract import Extraction, TikaExtractionError, TikaExtractor, TikaUnavailable
from .fingerprint import Permutations, file_hash, fingerprint_text
from .normalize import normalize_text, shingles, tokenize
from .store import FingerprintStore, make_record
from .textstore import TextStore

log = logging.getLogger("jarvis_dedup.pipeline")

SKIP_NAMES = {".DS_Store", "Thumbs.db", ".gitkeep"}


@dataclass
class ScanStats:
    discovered: int = 0
    fingerprinted: int = 0
    reused: int = 0
    empty: int = 0
    failed: int = 0
    pruned: int = 0
    ocr_files: int = 0
    errors: list[str] = field(default_factory=list)


def discover_files(input_dir: Path, follow_symlinks: bool = False) -> list[Path]:
    """Deterministically ordered list of regular files under `input_dir`."""
    if not input_dir.exists():
        raise FileNotFoundError(f"input directory not found: {input_dir}")
    found: list[Path] = []
    for path in sorted(input_dir.rglob("*")):
        if path.name in SKIP_NAMES or path.name.startswith("."):
            continue
        if path.is_symlink() and not follow_symlinks:
            continue
        if path.is_file():
            found.append(path)
    return found


def file_id_for(path: Path, root: Path) -> str:
    """Stable identity for a file: its path relative to the input dir."""
    return str(path.relative_to(root)).replace("\\", "/")


def scan(
    config: Config,
    store: FingerprintStore,
    key: bytes,
    extractor: TikaExtractor,
    rebuild: bool = False,
    prune: bool = True,
    text_store: TextStore | None = None,
    workers: int | None = None,
) -> ScanStats:
    """Bring the fingerprint DB in sync with the input directory.

    Runs in three phases:

      1. triage   - sequential, cheap: stat each file, hash its bytes, and
                    decide whether it needs extracting at all.
      2. extract  - parallel: the slow part. Each worker calls Tika over HTTP
                    and turns the reply into a record. Nothing is written to
                    the store here.
      3. commit   - sequential, in the triage order: write every record.

    Splitting it this way is what keeps the result independent of `workers`.
    The store is written in one deterministic order no matter how many
    threads produced the records, so a scan with 1 worker and a scan with 16
    leave byte-identical databases. Only the wall-clock time differs.
    """
    stats = ScanStats()
    perms = Permutations.build(config.params.num_perm, config.params.minhash_seed)
    max_bytes = config.max_file_mb * 1024 * 1024
    n_workers = workers if workers is not None else config.effective_workers()
    n_workers = max(1, n_workers)

    paths = discover_files(config.input_dir, config.follow_symlinks)
    stats.discovered = len(paths)
    present: set[str] = set()

    # -- phase 1: triage ---------------------------------------------------
    # `pending` keeps triage order, which is `sorted()` order from
    # discover_files, so the commit phase is deterministic.
    pending: list[tuple[Path, str, os.stat_result, str]] = []
    immediate: list[dict] = []

    for path in paths:
        fid = file_id_for(path, config.input_dir)
        present.add(fid)
        stat_result = path.stat()

        if stat_result.st_size == 0:
            stats.empty += 1
            immediate.append(
                make_record(
                    file_id=fid,
                    relative_path=fid,
                    file_name=path.name,
                    size_bytes=0,
                    mtime=stat_result.st_mtime,
                    file_sha256=file_hash(path),
                    status="empty",
                    note="zero-byte file",
                )
            )
            log.info("empty      %s", fid)
            continue

        if stat_result.st_size > max_bytes:
            stats.failed += 1
            message = f"{fid}: larger than max_file_mb={config.max_file_mb}"
            stats.errors.append(message)
            immediate.append(
                make_record(
                    file_id=fid,
                    relative_path=fid,
                    file_name=path.name,
                    size_bytes=stat_result.st_size,
                    mtime=stat_result.st_mtime,
                    file_sha256="",
                    status="skipped",
                    note="exceeds max_file_mb",
                )
            )
            log.warning("skipped    %s (too large)", fid)
            continue

        digest = file_hash(path)
        existing = store.get(fid)
        if (
            not rebuild
            and existing
            and existing.get("file_sha256") == digest
            and existing.get("status") in {"ok", "empty_text"}
        ):
            stats.reused += 1
            log.debug("cached     %s", fid)
            continue

        pending.append((path, fid, stat_result, digest))

    for record in immediate:
        store.upsert(record)

    # -- phase 2: extract + fingerprint (parallel) -------------------------
    # The text store is a plain dict behind the scenes, so writes to it are
    # serialised; everything else a worker touches is local to its own file.
    text_lock = threading.Lock() if text_store is not None else None
    progress = {"n": 0}
    progress_lock = threading.Lock()
    total = len(pending)
    started = time.monotonic()

    def work(item: tuple[Path, str, os.stat_result, str]) -> tuple[str, dict, Extraction | None, Exception | None]:
        path, fid, stat_result, digest = item
        try:
            extraction = extractor.extract(path)
        except (TikaExtractionError, TikaUnavailable) as exc:
            record = make_record(
                file_id=fid,
                relative_path=fid,
                file_name=path.name,
                size_bytes=stat_result.st_size,
                mtime=stat_result.st_mtime,
                file_sha256=digest,
                status="error",
                note=str(exc)[:300],
            )
            return fid, record, None, exc

        record = _fingerprint_file(
            path=path,
            file_id=fid,
            digest=digest,
            stat_result=stat_result,
            extraction=extraction,
            config=config,
            key=key,
            perms=perms,
            text_store=text_store,
            text_lock=text_lock,
        )
        return fid, record, extraction, None

    def tracked(item):
        try:
            return work(item)
        finally:
            with progress_lock:
                progress["n"] += 1
                n = progress["n"]
            # One line per 50 files (or per 10% on a big corpus) so a scan
            # that runs for hours still shows that it is alive, without
            # drowning the log.
            step = max(50, total // 10) if total > 500 else 50
            if total >= 100 and (n % step == 0 or n == total):
                rate = n / max(1e-9, time.monotonic() - started)
                remaining = (total - n) / rate if rate else 0
                log.info("progress   %d/%d files (%.1f/s, ~%.0fs left)",
                         n, total, rate, remaining)

    results: list[tuple[str, dict, Extraction | None, Exception | None]] = []
    if pending:
        if n_workers == 1:
            results = [tracked(item) for item in pending]
        else:
            log.info("extracting %d file(s) with %d workers", total, n_workers)
            with ThreadPoolExecutor(max_workers=n_workers,
                                    thread_name_prefix="tika") as pool:
                # list() preserves submission order, so results line up with
                # `pending` and the commit phase stays deterministic.
                results = list(pool.map(tracked, pending))

    # -- phase 3: commit, in triage order ----------------------------------
    unavailable: TikaUnavailable | None = None
    for fid, record, extraction, error in results:
        store.upsert(record)

        if error is not None:
            stats.failed += 1
            stats.errors.append(f"{fid}: {error}")
            log.error("failed     %s: %s", fid, error)
            if isinstance(error, TikaUnavailable) and unavailable is None:
                unavailable = error
            continue

        if record["status"] == "ok":
            stats.fingerprinted += 1
            if extraction is not None and extraction.ocr_used:
                stats.ocr_files += 1
            log.info(
                "ok         %s  tokens=%d ocr=%s type=%s",
                fid,
                record["token_count"],
                extraction.ocr_used if extraction else False,
                record["content_type"] or "?",
            )
        else:
            stats.empty += 1
            log.warning("no-text    %s (%s)", fid, record["content_type"] or "?")

    # The server going away is not a per-file problem: every remaining file
    # would fail the same way. Records produced before it died are already
    # committed above, so the caller can save and resume later.
    if unavailable is not None:
        raise unavailable

    if prune:
        removed = store.prune_missing(present)
        if text_store is not None:
            text_store.drop(set(removed))
        stats.pruned = len(removed)
        for fid in removed:
            log.info("pruned     %s (no longer in input)", fid)

    return stats


def _fingerprint_file(
    *,
    path: Path,
    file_id: str,
    digest: str,
    stat_result,
    extraction: Extraction,
    config: Config,
    key: bytes,
    perms: Permutations,
    text_store: TextStore | None = None,
    text_lock: threading.Lock | None = None,
) -> dict:
    """Turn extracted text into a record.

    Text dies with this function UNLESS a TextStore is supplied, in which case
    a copy is kept for the HTML report. That is the only path by which document
    text ever reaches disk.
    """
    normalized = normalize_text(extraction.text)
    if text_store is not None:
        # The only shared mutable state a worker touches.
        if text_lock is not None:
            with text_lock:
                text_store.put(file_id, extraction.text, normalized, digest)
        else:
            text_store.put(file_id, extraction.text, normalized, digest)
    if not normalized:
        return make_record(
            file_id=file_id,
            relative_path=file_id,
            file_name=path.name,
            size_bytes=stat_result.st_size,
            mtime=stat_result.st_mtime,
            file_sha256=digest,
            status="empty_text",
            content_type=extraction.content_type,
            parsers=extraction.parsers,
            ocr_used=extraction.ocr_used,
            note=extraction.tika_exception or "Tika returned no text",
        )

    tokens = tokenize(normalized)
    shingle_list = shingles(tokens, config.params.shingle_size)
    fingerprint = fingerprint_text(
        normalized_text=normalized,
        tokens=tokens,
        shingle_list=shingle_list,
        key=key,
        perms=perms,
        store_shingle_hashes=config.params.store_shingle_hashes,
    )
    del normalized, tokens, shingle_list  # explicit: text does not travel further

    return make_record(
        file_id=file_id,
        relative_path=file_id,
        file_name=path.name,
        size_bytes=stat_result.st_size,
        mtime=stat_result.st_mtime,
        file_sha256=digest,
        status="ok",
        content_hash=fingerprint.content_hash,
        minhash=fingerprint.minhash,
        shingle_hashes=fingerprint.shingle_hashes,
        token_count=fingerprint.token_count,
        shingle_count=fingerprint.shingle_count,
        content_type=extraction.content_type,
        parsers=extraction.parsers,
        ocr_used=extraction.ocr_used,
        note=_note(extraction),
    )


def _note(extraction: Extraction) -> str | None:
    """Anything worth knowing about how this text was obtained."""
    notes = []
    if extraction.title_dedup:
        notes.append("removed duplicated title-metadata block")
    if extraction.tika_exception:
        notes.append(extraction.tika_exception)
    return "; ".join(notes) or None
