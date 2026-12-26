# jarvis_dedup — architecture

## Pipeline

```
                     ┌──────────────────────────────────────────────────┐
                     │  input/            *.pdf *.docx *.png *.jpg *.txt│
                     └───────────────────────┬──────────────────────────┘
                                             │  file bytes
                                             ▼
 ┌───────────────────────────────────────────────────────────────────────────┐
 │  1. DISCOVER            pipeline.discover_files()                         │
 │     sorted recursive walk · skip hidden/zero-byte · SHA-256 of raw bytes  │
 │     SHA-256 doubles as the incremental-scan cache key                     │
 └───────────────────────────────────┬───────────────────────────────────────┘
                                     │ unchanged? ──► reuse stored fingerprint
                                     ▼ changed / new
 ┌───────────────────────────────────────────────────────────────────────────┐
 │  2. EXTRACT             extract.TikaExtractor   (the ONLY text source)    │
 │     PUT /rmeta/text  ──►  Apache Tika Server                              │
 │            ├─ text formats  → AutoDetectParser (PDFBox, POI, Html, …)     │
 │            └─ images / scans → TesseractOCRParser                         │
 │     headers: X-Tika-OCRLanguage · X-Tika-PDFocrStrategy · …               │
 │     returns: text + Content-Type + Parsed-By + ocr_used                   │
 │                                                                           │
 │     ⇉ RUNS IN PARALLEL (--workers, default 2×CPU capped at 16).           │
 │       Almost all of this stage is spent waiting on HTTP, so threads       │
 │       convert near-directly into wall-clock savings. Each thread gets     │
 │       its own session; requests are retried with backoff + full jitter    │
 │       on a dropped connection, timeout or 408/429/5xx.                    │
 └───────────────────────────────────┬───────────────────────────────────────┘
                                     │ raw text (in memory only)
                                     ▼
 ┌───────────────────────────────────────────────────────────────────────────┐
 │  3. NORMALISE           normalize.normalize_text()      [normalizer v1]   │
 │     NFKC → strip soft-hyphen/zero-width/control → rejoin hyphenated line  │
 │     breaks → casefold → non-alphanumeric ⇒ space → collapse whitespace    │
 └───────────────────────────────────┬───────────────────────────────────────┘
                                     │ canonical text
                                     ▼
 ┌───────────────────────────────────────────────────────────────────────────┐
 │  4. FINGERPRINT         fingerprint.fingerprint_text()                    │
 │     ┌─ content_hash  = HMAC-SHA256(key, canonical text)      → exact dup  │
 │     ├─ 5-word shingles → HMAC-SHA256 → 61-bit shingle hashes → near dup  │
 │     └─ MinHash(128 perms, seed=1) over those hashes          → LSH index │
 │                                                                           │
 │     ✂  canonical text and shingles are DISCARDED here                     │
 └───────────────────────────────────┬───────────────────────────────────────┘
                                     │ irreversible fingerprints only
                                     ▼
 ┌───────────────────────────────────────────────────────────────────────────┐
 │  5. STORE               store.FingerprintStore  →  <DSN>                 │
 │     { file_name, path, size, file_sha256, content_hash, minhash[128],     │
 │       shingle_hashes[], token_count, content_type, ocr_used, status }     │
 │     atomic write · sorted keys · HMAC key in db/.secret_key (0600)        │
 │                                                                           │
 │     Pluggable: json (default) · sqlite (indexed) · any registered         │
 │     backend. Written SEQUENTIALLY, in discovery order, whatever order     │
 │     the workers in stage 2 finished in — which is what makes the result   │
 │     independent of --workers.                                             │
 └───────────────────────────────────┬───────────────────────────────────────┘
                                     │ records
                                     ▼
 ┌───────────────────────────────────────────────────────────────────────────┐
 │  6. DEDUP ENGINE        dedup.run_dedup()                                 │
 │                                                                           │
 │   T0  byte-identical      bucket by file_sha256                  O(n)     │
 │   T1  exact content dup   bucket by content_hash                 O(n)     │
 │   T2  ≥95% near dup                                                       │
 │         n < 500  → compare all pairs (exact, no recall loss)              │
 │         n ≥ 500  → MinHash LSH, 16 bands × 8 rows                         │
 │                    recall@0.95 ≈ 1.000, P=0.001 at s=0.3 (99.9% pruned)   │
 │         verify candidate → exact Jaccard ≥ 0.95 (--approx: estimate)      │
 │         union-find over surviving pairs → connected components            │
 └───────────────────────────────────┬───────────────────────────────────────┘
                                     ▼
 ┌───────────────────────────────────────────────────────────────────────────┐
 │  7. REPORT              reports/dedup_report_<ts>.json + latest.json      │
 │                         logs/run_<ts>.log                                 │
 │     group id · member file names · hashes · similarity · method           │
 │     ✂  never any document text                                            │
 └───────────────────────────────────────────────────────────────────────────┘
```

## Trust / data boundary

```
   plaintext lives here ──────────────┐        ┌────────── only hashes here
                                      ▼        ▼
   input/ ──► Tika Server ──► python process ──┼──► db/fingerprints.json
   (on disk)  (RAM, HTTP)     (RAM only)       ├──► reports/*.json
                                               └──► logs/*.log
```

Nothing to the right of the boundary can be inverted into document text.
`test_pipeline.test_db_stores_no_plaintext` asserts this against the real DB
file on every test run.

## Modules

| module | responsibility |
|---|---|
| `config.py` | paths, Tika headers, fingerprint params (written into the DB) |
| `extract.py` | Tika Server client — the only place text is produced |
| `normalize.py` | canonical text form, tokenising, shingling |
| `fingerprint.py` | HMAC content hash, keyed shingle hashes, MinHash |
| `store.py` | JSON DB, atomic writes, HMAC key, compatibility checks |
| `dedup.py` | LSH, pair verification, union-find grouping |
| `report.py` | JSON + human-readable report rendering |
| `pipeline.py` | orchestration, incremental scan, pruning |
| `cli.py` | `run` / `scan` / `report` / `doctor` / `stats` |
