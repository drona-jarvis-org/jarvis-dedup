"""Scan pipeline: discover -> Tika extract -> normalize -> fingerprint -> store.

The only place where document text exists is a local variable inside
``_fingerprint_file``. It is never logged, never returned and never written to
disk; it is discarded as soon as the hashes are computed.
"""

from __future__ import annotations

import logging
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
) -> ScanStats:
    """Bring the fingerprint DB in sync with the input directory."""
    stats = ScanStats()
    perms = Permutations.build(config.params.num_perm, config.params.minhash_seed)
    max_bytes = config.max_file_mb * 1024 * 1024

    paths = discover_files(config.input_dir, config.follow_symlinks)
    stats.discovered = len(paths)
    present: set[str] = set()

    for path in paths:
        fid = file_id_for(path, config.input_dir)
        present.add(fid)
        stat_result = path.stat()

        if stat_result.st_size == 0:
            stats.empty += 1
            store.upsert(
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
            store.upsert(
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

        try:
            extraction = extractor.extract(path)
        except (TikaExtractionError, TikaUnavailable) as exc:
            stats.failed += 1
            stats.errors.append(f"{fid}: {exc}")
            store.upsert(
                make_record(
                    file_id=fid,
                    relative_path=fid,
                    file_name=path.name,
                    size_bytes=stat_result.st_size,
                    mtime=stat_result.st_mtime,
                    file_sha256=digest,
                    status="error",
                    note=str(exc)[:300],
                )
            )
            log.error("failed     %s: %s", fid, exc)
            if isinstance(exc, TikaUnavailable):
                raise
            continue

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
        )
        store.upsert(record)

        if record["status"] == "ok":
            stats.fingerprinted += 1
            if extraction.ocr_used:
                stats.ocr_files += 1
            log.info(
                "ok         %s  tokens=%d ocr=%s type=%s",
                fid,
                record["token_count"],
                extraction.ocr_used,
                record["content_type"] or "?",
            )
        else:
            stats.empty += 1
            log.warning("no-text    %s (%s)", fid, record["content_type"] or "?")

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
) -> dict:
    """Turn extracted text into a record.

    Text dies with this function UNLESS a TextStore is supplied, in which case
    a copy is kept for the HTML report. That is the only path by which document
    text ever reaches disk.
    """
    normalized = normalize_text(extraction.text)
    if text_store is not None:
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
