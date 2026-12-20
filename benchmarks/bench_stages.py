#!/usr/bin/env python3
"""Per-stage micro-benchmarks.

Produces the "cost of each layer, per document" and "storage per document"
tables in docs/design-and-spike.md Part 6.1 and Part 4.2.

    python benchmarks/bench_stages.py
"""
import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from jarvis_dedup.fingerprint import (  # noqa: E402
    Permutations,
    content_hash,
    exact_jaccard,
    minhash_jaccard,
    minhash_signature,
    shingle_hash,
)
from jarvis_dedup.normalize import normalize_text, shingles, tokenize  # noqa: E402

KEY = bytes.fromhex("ab" * 32)
PERMS = Permutations.build(128, 1)
rng = random.Random(7)

WORDS = ["agreement", "clause", "party", "service", "level", "payment", "terms",
         "invoice", "total", "amount", "date", "signature", "confidential",
         "schedule", "annexure", "liability", "indemnity", "termination"]


def make_doc(tokens: int) -> str:
    return " ".join(rng.choice(WORDS) + str(rng.randint(0, 999)) for _ in range(tokens))


def timeit(fn, repeat=5):
    """Best of N - we want the floor, not an average polluted by GC pauses."""
    best = float("inf")
    out = None
    for _ in range(repeat):
        t = time.perf_counter()
        out = fn()
        best = min(best, time.perf_counter() - t)
    return best, out


def bench_doc(tokens: int) -> dict:
    raw = make_doc(tokens)
    r = {"tokens": tokens, "raw_chars": len(raw)}

    t, norm = timeit(lambda: normalize_text(raw))
    r["normalise_ms"] = t * 1000
    t, toks = timeit(lambda: tokenize(norm))
    r["tokenise_ms"] = t * 1000
    t, sh = timeit(lambda: shingles(toks, 5))
    r["shingle_ms"] = t * 1000
    t, _ = timeit(lambda: content_hash(norm, KEY))
    r["content_hash_ms"] = t * 1000
    t, hashes = timeit(lambda: {shingle_hash(s, KEY) for s in sh})
    r["shingle_hash_ms"] = t * 1000
    r["distinct_shingles"] = len(hashes)
    t, sig = timeit(lambda: minhash_signature(hashes, PERMS), repeat=3)
    r["minhash_ms"] = t * 1000

    r["fingerprint_total_ms"] = sum(
        r[k] for k in ("normalise_ms", "tokenise_ms", "shingle_ms",
                       "content_hash_ms", "shingle_hash_ms", "minhash_ms"))

    # storage, measured by serialising a realistic record
    base = {"file_id": "x" * 40, "file_sha256": "a" * 64, "content_hash": "b" * 64,
            "minhash": sig, "token_count": tokens, "shingle_count": len(hashes),
            "content_type": "application/pdf",
            "parsers": ["DefaultParser", "PDFParser"], "ocr_used": False,
            "status": "ok", "note": None, "size_bytes": 12345, "mtime": 1.0,
            "file_name": "x" * 20, "path": "x" * 40,
            "fingerprinted_at": "2026-01-01T00:00:00Z"}
    r["bytes_approx_mode"] = len(json.dumps(base))
    r["bytes_exact_mode"] = len(json.dumps(dict(base, shingle_hashes=sorted(hashes))))

    # pair scoring throughput
    hashes2 = set(list(hashes)[: int(len(hashes) * 0.97)])
    sig2 = minhash_signature(hashes2, PERMS)
    n = 2000
    t0 = time.perf_counter()
    for _ in range(n):
        exact_jaccard(hashes, hashes2)
    r["exact_jaccard_us"] = (time.perf_counter() - t0) / n * 1e6
    t0 = time.perf_counter()
    for _ in range(n):
        minhash_jaccard(sig, sig2)
    r["minhash_cmp_us"] = (time.perf_counter() - t0) / n * 1e6
    return r


def main() -> int:
    sizes = (100, 500, 2000, 10000, 50000)
    rows = [bench_doc(n) for n in sizes]

    print("=== PER-STAGE COST BY DOCUMENT SIZE (milliseconds) ===")
    print(f"{'tokens':>8} {'norm':>8} {'token':>8} {'shingle':>8} {'c-hash':>8} "
          f"{'s-hash':>9} {'minhash':>9} {'TOTAL':>9} {'minhash%':>9}")
    for r in rows:
        share = r["minhash_ms"] / r["fingerprint_total_ms"] * 100
        print(f"{r['tokens']:>8} {r['normalise_ms']:>8.3f} {r['tokenise_ms']:>8.3f} "
              f"{r['shingle_ms']:>8.3f} {r['content_hash_ms']:>8.3f} "
              f"{r['shingle_hash_ms']:>9.3f} {r['minhash_ms']:>9.3f} "
              f"{r['fingerprint_total_ms']:>9.2f} {share:>8.1f}%")

    print("\n=== STORAGE PER DOCUMENT (JSON bytes) ===")
    print(f"{'tokens':>8} {'distinct sh':>12} {'approx mode':>13} {'exact mode':>12}")
    for r in rows:
        print(f"{r['tokens']:>8} {r['distinct_shingles']:>12} "
              f"{r['bytes_approx_mode']:>13,} {r['bytes_exact_mode']:>12,}")

    print("\n=== PAIR COMPARISON COST (microseconds per pair) ===")
    print(f"{'tokens':>8} {'exact jaccard':>15} {'minhash estimate':>18}")
    for r in rows:
        print(f"{r['tokens']:>8} {r['exact_jaccard_us']:>15.2f} "
              f"{r['minhash_cmp_us']:>18.2f}")

    out = os.path.join(os.path.dirname(__file__), "results_stages.json")
    json.dump(rows, open(out, "w"), indent=1)
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
