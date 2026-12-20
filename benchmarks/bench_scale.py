#!/usr/bin/env python3
"""Scale benchmark - duplicate search at 5k / 25k / 100k documents.

Produces the S1 table in docs/design-and-spike.md.

    python benchmarks/bench_scale.py            # 5k, 25k, 100k (~25 min)
    python benchmarks/bench_scale.py 5000       # just one size

IMPORTANT, and the reason an earlier version of this script thrashed: shingle
sets are discarded immediately after the signature is computed, exactly as the
real pipeline does. Holding 100,000 shingle sets in memory at once is about
50 million Python integers and will swap on a 16 GB machine - which measures
the benchmark's own bug rather than the system.
"""
import array
import json
import os
import random
import sys
import time
import tracemalloc
from itertools import combinations

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from jarvis_dedup.dedup import band_keys, select_bands  # noqa: E402
from jarvis_dedup.fingerprint import (  # noqa: E402
    Permutations,
    minhash_jaccard,
    minhash_signature,
)

PERMS = Permutations.build(128, 1)
BANDS, ROWS = select_bands(0.95, 128)
SHINGLES = 500          # a ~500-word document
DUP_FRACTION = 0.02     # planted near-duplicate rate
rng = random.Random(11)


def build_signatures(n: int):
    """Signatures only; each shingle set is released as soon as it is used."""
    sigs = {}
    seeds = []
    t0 = time.perf_counter()
    for i in range(n):
        if seeds and rng.random() < DUP_FRACTION:
            # a near-duplicate of an earlier document: same seed, 1.5% replaced
            r2 = random.Random(rng.choice(seeds))
            hashes = {r2.getrandbits(61) for _ in range(SHINGLES)}
            drop = int(SHINGLES * 0.015)
            hashes = set(list(hashes)[drop:]) | {rng.getrandbits(61) for _ in range(drop)}
        else:
            seed = rng.getrandbits(32)
            seeds.append(seed)
            r2 = random.Random(seed)
            hashes = {r2.getrandbits(61) for _ in range(SHINGLES)}
        sigs[f"d{i}"] = array.array("Q", minhash_signature(hashes, PERMS))
        del hashes
    return sigs, time.perf_counter() - t0


def run(n: int) -> dict:
    print(f"\n{'='*72}\nN = {n:,} documents   "
          f"(shortlist index: {BANDS} bands x {ROWS} rows)\n{'='*72}", flush=True)

    sigs, build_s = build_signatures(n)
    print(f"  fingerprint build (minhash) : {build_s:9.2f} s   "
          f"({build_s/n*1000:6.2f} ms/doc)", flush=True)

    tracemalloc.start()
    t0 = time.perf_counter()
    buckets = {}
    for fid, sig in sigs.items():
        for key in band_keys(sig, BANDS, ROWS):
            buckets.setdefault(key, []).append(fid)
    index_s = time.perf_counter() - t0
    cur, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(f"  shortlist index build       : {index_s:9.2f} s   "
          f"({index_s/n*1e6:6.1f} us/doc)", flush=True)
    print(f"  shortlist index memory      : {cur/1e6:9.1f} MB  "
          f"({cur/n:6.0f} bytes/doc)", flush=True)

    t0 = time.perf_counter()
    cands = set()
    for members in buckets.values():
        if len(members) > 1:
            cands.update(combinations(sorted(set(members)), 2))
    cand_s = time.perf_counter() - t0
    all_pairs = n * (n - 1) // 2
    print(f"  shortlisting                : {cand_s:9.2f} s", flush=True)
    print(f"  candidate pairs             : {len(cands):>9,}   "
          f"({len(cands)/all_pairs*100:.6f}% of {all_pairs:,} possible)", flush=True)

    sample = list(cands)[:30000]
    t0 = time.perf_counter()
    hits = sum(1 for a, b in sample if minhash_jaccard(sigs[a], sigs[b]) >= 0.95)
    per_us = (time.perf_counter() - t0) / max(len(sample), 1) * 1e6
    ver_s = per_us * len(cands) / 1e6
    print(f"  verify per pair             : {per_us:9.2f} us", flush=True)
    print(f"  verify all candidates       : {ver_s:9.2f} s", flush=True)
    print(f"  confirmed >= 0.95 in sample : {hits:,} of {len(sample):,}", flush=True)

    total = index_s + cand_s + ver_s
    allpairs_s = all_pairs * 5.3e-6
    print(f"  ---> SEARCH TOTAL           : {total:9.2f} s", flush=True)
    print(f"       (exhaustive would be   : {allpairs_s:9.0f} s = "
          f"{allpairs_s/3600:.1f} hours)", flush=True)

    return {"n": n, "build_s": build_s, "index_s": index_s, "cand_s": cand_s,
            "verify_s": ver_s, "search_total_s": total, "candidates": len(cands),
            "confirmed_in_sample": hits, "sampled": len(sample),
            "index_mb": cur / 1e6, "allpairs_s": allpairs_s,
            "build_ms_per_doc": build_s / n * 1000, "verify_us": per_us}


def main(argv) -> int:
    sizes = [int(a) for a in argv[1:]] or [5_000, 25_000, 100_000]
    out = [run(n) for n in sizes]
    path = os.path.join(os.path.dirname(__file__), "results_scale.json")
    json.dump(out, open(path, "w"), indent=1)
    print(f"\nwrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
