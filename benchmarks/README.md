# Benchmarks

These scripts produced every performance number quoted in
[../docs/design-and-spike.md](../docs/design-and-spike.md). They need no Tika
server and no input files — all data is synthetic — so they can be re-run
anywhere to check the figures on different hardware.

| script | produces | runtime |
|---|---|---|
| `bench_stages.py` | per-layer cost per document, storage per document, pair-comparison cost (Part 6.1, Part 4.2) | ~1 min |
| `bench_storage.py` | single JSON file vs indexed SQLite (Part 4.3, 4.4) | ~1 min |
| `bench_scale.py` | duplicate search at 5k / 25k / 100k documents (spike item S1) | ~25 min |

```bash
./.venv/bin/python benchmarks/bench_stages.py
./.venv/bin/python benchmarks/bench_storage.py          # optional: [N] records
./.venv/bin/python benchmarks/bench_scale.py            # optional: [N ...] sizes
./.venv/bin/python benchmarks/bench_scale.py 5000       # just the quick one
```

Each writes a `results_*.json` next to itself.

Reference figures, measured on an Apple M3, 8 cores, 16 GB RAM, Python 3.14:

```
per document, 500 words     normalise 0.18 ms · tokenise 0.01 · shingle 0.06
                            content hash 0.004 · phrase hashes 0.81
                            minhash 9.39   (90% of the total)

search, 100,000 documents   fingerprint build 1,046 s
                            index build 11.6 s · shortlisting 0.06 s
                            2,041 candidate pairs from 4,999,950,000
                            SEARCH TOTAL 11.72 s   (exhaustive: 7.4 hours)
```
