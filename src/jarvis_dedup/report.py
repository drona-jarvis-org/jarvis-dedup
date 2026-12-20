"""Report rendering.

Reports contain file names, hashes and similarity scores - never text. The
content hash is truncated to 16 hex chars in the human-readable view purely for
readability; the JSON report carries the full digest.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from .dedup import DedupResult
from .fingerprint import minhash_error
from .store import utc_now


def build_report(
    result: DedupResult,
    records: dict[str, dict],
    threshold: float,
    num_perm: int,
    params: dict,
    tika_version: str,
    max_pair_scores: int = 2000,
) -> dict:
    """Assemble the machine-readable report."""
    exact = bool(params.get("store_shingle_hashes"))

    def describe(file_id: str) -> dict:
        record = records.get(file_id, {})
        return {
            "file_id": file_id,
            "file_name": record.get("file_name", file_id),
            "path": record.get("path", file_id),
            "size_bytes": record.get("size_bytes"),
            "token_count": record.get("token_count"),
            "content_hash": record.get("content_hash"),
            "file_sha256": record.get("file_sha256"),
            "ocr_used": record.get("ocr_used", False),
            "content_type": record.get("content_type", ""),
        }

    def render_group(group, index: int) -> dict:
        return {
            "group_id": f"{group.kind}-{index:03d}",
            "kind": group.kind,
            "member_count": len(group.members),
            "shared_hash": group.shared_hash,
            "min_similarity": group.similarity_min,
            "members": [describe(m) for m in group.members],
            "pairs": [asdict(p) for p in group.pairs],
        }

    ok_records = [r for r in records.values() if r.get("status") == "ok"]
    no_text = sorted(
        r.get("path", fid)
        for fid, r in records.items()
        if r.get("status") in {"empty_text", "empty", "error", "skipped"}
    )
    return {
        "generated_at": utc_now(),
        "tika_version": tika_version,
        "settings": {
            "near_threshold": threshold,
            "num_perm": num_perm,
            "candidate_strategy": (
                "all_pairs" if result.bands == 0 else f"lsh_{result.bands}x{result.rows}"
            ),
            "lsh_bands": result.bands,
            "lsh_rows": result.rows,
            "scoring": "exact_jaccard" if exact else "minhash_estimate",
            "minhash_standard_error": None if exact else round(minhash_error(num_perm), 4),
            **params,
        },
        "files_without_text": no_text,
        "totals": {
            "files_in_db": len(records),
            "files_without_text": len(no_text),
            "files_fingerprinted": len(ok_records),
            "files_with_ocr": sum(1 for r in ok_records if r.get("ocr_used")),
            "candidate_pairs_after_lsh": result.candidate_pairs,
            "byte_identical_groups": len(result.byte_identical),
            "content_identical_groups": len(result.content_identical),
            "near_duplicate_groups": len(result.near_duplicate),
            "files_in_duplicate_groups": len(
                {m for g in result.content_identical for m in g.members}
                | {m for g in result.near_duplicate for m in g.members}
            ),
        },
        "files": build_file_rows(result, records, threshold),
        "pair_scores": [
            {**asdict(p), "percent": round(p.similarity * 100, 2),
             "above_threshold": p.similarity >= threshold}
            for p in result.scored_pairs[:max_pair_scores]
        ],
        "pair_scores_truncated": len(result.scored_pairs) > max_pair_scores,
        "byte_identical_groups": [
            render_group(g, i) for i, g in enumerate(result.byte_identical, 1)
        ],
        "content_identical_groups": [
            render_group(g, i) for i, g in enumerate(result.content_identical, 1)
        ],
        "near_duplicate_groups": [
            render_group(g, i) for i, g in enumerate(result.near_duplicate, 1)
        ],
    }


def build_file_rows(
    result: DedupResult, records: dict[str, dict], threshold: float
) -> list[dict]:
    """One analysis row per file: what it matched, how, and at what score.

    This is the table you read when asking "what happened to this file?" -
    every tier's verdict side by side, plus the best score it achieved against
    anything else in the corpus (even below the threshold).
    """
    byte_of = {m: g for g in result.byte_identical for m in g.members}
    content_of = {m: g for g in result.content_identical for m in g.members}
    near_of = {m: g for g in result.near_duplicate for m in g.members}

    best: dict[str, tuple[float, str, str]] = {}
    for pair in result.scored_pairs:
        for this, other in ((pair.a, pair.b), (pair.b, pair.a)):
            if this not in best or pair.similarity > best[this][0]:
                best[this] = (pair.similarity, other, pair.method)

    rows = []
    for file_id, record in sorted(records.items()):
        byte_group = byte_of.get(file_id)
        content_group = content_of.get(file_id)
        near_group = near_of.get(file_id)
        top = best.get(file_id)

        if byte_group:
            verdict, score = "byte_identical", 1.0
        elif content_group:
            verdict, score = "content_identical", 1.0
        elif near_group:
            verdict, score = "near_duplicate", near_group.similarity_min
        else:
            verdict, score = "unique", (top[0] if top else 0.0)

        peers: set[str] = set()
        for group in (byte_group, content_group, near_group):
            if group:
                peers.update(m for m in group.members if m != file_id)

        rows.append({
            "file_id": file_id,
            "file_name": record.get("file_name", file_id),
            "path": record.get("path", file_id),
            "size_bytes": record.get("size_bytes"),
            "content_type": record.get("content_type", ""),
            "parsers": record.get("parsers", []),
            "ocr_used": record.get("ocr_used", False),
            "status": record.get("status"),
            "note": record.get("note"),
            "token_count": record.get("token_count"),
            "shingle_count": record.get("shingle_count"),
            "file_sha256": record.get("file_sha256"),
            "content_hash": record.get("content_hash"),
            "verdict": verdict,
            "score": round(score, 6),
            "percent": round(score * 100, 2),
            "byte_group": byte_group.members if byte_group else [],
            "content_group": content_group.members if content_group else [],
            "near_group": near_group.members if near_group else [],
            "duplicate_of": sorted(peers),
            "best_match": top[1] if top else None,
            "best_match_score": round(top[0], 6) if top else None,
            "best_match_percent": round(top[0] * 100, 2) if top else None,
            "best_match_method": top[2] if top else None,
        })
    return rows


def write_report(report: dict, report_dir: Path, stamp: str) -> tuple[Path, Path]:
    report_dir.mkdir(parents=True, exist_ok=True)
    timestamped = report_dir / f"dedup_report_{stamp}.json"
    latest = report_dir / "latest.json"
    payload = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    timestamped.write_text(payload, encoding="utf-8")
    latest.write_text(payload, encoding="utf-8")
    return timestamped, latest


def report_records_note(report: dict, path: str) -> str:
    """Annotate a no-text file with the reason, when the report carries one."""
    for group_key in ("byte_identical_groups",):
        for group in report[group_key]:
            for member in group["members"]:
                if member["path"] == path:
                    return "   (byte-identical duplicate found)"
    return ""


def render_text(report: dict) -> str:
    """Console / log rendering of a report."""
    lines: list[str] = []
    totals = report["totals"]
    settings = report["settings"]

    lines.append("=" * 78)
    lines.append("JARVIS DEDUP REPORT   " + report["generated_at"])
    lines.append("=" * 78)
    lines.append(
        f"files fingerprinted : {totals['files_fingerprinted']}"
        f"   (of {totals['files_in_db']} in db, {totals['files_with_ocr']} via OCR)"
    )
    if settings["lsh_bands"]:
        strategy = (
            f"MinHash LSH {settings['lsh_bands']}x{settings['lsh_rows']}"
            f" ({settings['num_perm']} perms)"
        )
    else:
        strategy = "all pairs compared (below the LSH size threshold)"
    scoring = settings["scoring"]
    if settings["minhash_standard_error"] is not None:
        scoring += f" (+/-{settings['minhash_standard_error']:.3f} std-err)"
    lines.append(f"near-dup threshold  : {settings['near_threshold']:.2f}   scoring: {scoring}")
    lines.append(f"candidate pairs     : {totals['candidate_pairs_after_lsh']}"
                 f"   via {strategy}")
    if report["files_without_text"]:
        lines.append("")
        lines.append(
            f"!! {totals['files_without_text']} file(s) yielded NO text - they can only "
            "match in T0 (byte-identical):"
        )
        for path in report["files_without_text"]:
            record = report_records_note(report, path)
            lines.append(f"      - {path}{record}")
        lines.append("   for images this usually means Tesseract OCR is missing "
                     "(see 'jarvis-dedup doctor')")
    lines.append("")

    def section(title: str, key: str, note: str) -> None:
        groups = report[key]
        lines.append("-" * 78)
        lines.append(f"{title}  ({len(groups)} group(s))")
        lines.append(f"  {note}")
        lines.append("-" * 78)
        if not groups:
            lines.append("  none")
            lines.append("")
            return
        for group in groups:
            head = f"  [{group['group_id']}] {group['member_count']} files"
            if group["shared_hash"]:
                head += f"   hash={group['shared_hash'][:16]}..."
            else:
                head += f"   min-similarity={group['min_similarity']:.4f}"
            lines.append(head)
            for member in group["members"]:
                flag = " (ocr)" if member["ocr_used"] else ""
                lines.append(
                    f"      - {member['path']}{flag}"
                    f"   [{member['token_count']} tok]"
                )
            for pair in group["pairs"]:
                lines.append(
                    f"        ~ {pair['a']} <-> {pair['b']}"
                    f"  sim={pair['similarity']:.4f} ({pair['method']})"
                )
            lines.append("")

    section(
        "T0  BYTE-IDENTICAL FILES",
        "byte_identical_groups",
        "identical raw bytes (SHA-256 of the file)",
    )
    section(
        "T1  EXACT CONTENT DUPLICATES",
        "content_identical_groups",
        "identical normalized text (HMAC-SHA256), any file format",
    )
    section(
        f"T2  NEAR DUPLICATES  >= {settings['near_threshold']:.0%}",
        "near_duplicate_groups",
        f"Jaccard via {settings['scoring']}; exact-duplicate-only groups excluded",
    )
    lines.append("=" * 78)
    return "\n".join(lines)
