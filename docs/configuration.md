# Configuration

Nothing in jarvis-dedup is hard-coded at a call site. Every setting has a
default, an environment variable, and — where it makes sense to change per run
— a command-line flag.

To see what is actually in effect, and where each value came from:

```bash
jarvis-dedup config          # effective settings, annotated with their source
jarvis-dedup config --env    # every environment variable, with * on the set ones
```

## Precedence

Highest wins:

```
1. command-line flag        --threshold 0.85
2. environment variable     JARVIS_DEDUP_THRESHOLD=0.85
3. config file              [tool.jarvis_dedup] in jarvis-dedup.toml
4. built-in default
```

## Config file

A TOML file, looked for in this order:

1. the path in `--config` or `JARVIS_DEDUP_CONFIG`
2. `jarvis-dedup.toml` in the working directory
3. `pyproject.toml` in the working directory

In `jarvis-dedup.toml` the settings may sit at the top level or under
`[tool.jarvis_dedup]`; in `pyproject.toml` they must be under
`[tool.jarvis_dedup]`.

```toml
[tool.jarvis_dedup]
input_dir      = "documents"
store_dsn      = "sqlite:///var/lib/jarvis-dedup/fingerprints.db"
near_threshold = 0.90
max_file_mb    = 500
lsh_min_files  = 500

[tool.jarvis_dedup.tika]
url          = "http://tika.internal:9998"
ocr_language = "eng+hin"
pdf_ocr_dpi  = 400

[tool.jarvis_dedup.fingerprint]
shingle_size         = 3
num_perm             = 128
store_shingle_hashes = true
```

A malformed or unreadable config file is ignored rather than fatal, so a bad
file cannot stop a scheduled run. `jarvis-dedup config` shows whether a file
was actually used.

## Settings

### Paths

| setting | env | default | meaning |
|---|---|---|---|
| `root` | `JARVIS_DEDUP_ROOT` | current directory | all relative paths resolve against this |
| `input_dir` | `JARVIS_DEDUP_INPUT_DIR` | `input` | the folder to scan |
| `store_dsn` | `JARVIS_DEDUP_STORE` | `db/fingerprints.json` | where fingerprints live — see [storage.md](storage.md) |
| `key_path` | `JARVIS_DEDUP_KEY_PATH` | `db/.secret_key` | file holding the HMAC key |
| — | `JARVIS_DEDUP_KEY` | unset | the key itself, as hex; overrides the file entirely |
| `text_dsn` | `JARVIS_DEDUP_TEXT_STORE` | `db/extracted_text.json` | opt-in plaintext store for `--with-text` — a DSN, pluggable exactly like `store_dsn` |
| — | `JARVIS_DEDUP_TEXT_PATH` | unset | the 0.2.0 name for the above; still honoured |
| `text_max_chars` | `JARVIS_DEDUP_TEXT_MAX_CHARS` | `200000` | per-document cap on captured text, so one huge document cannot make the HTML report unopenable |
| `log_dir` | `JARVIS_DEDUP_LOG_DIR` | `logs` | run logs |
| `report_dir` | `JARVIS_DEDUP_REPORT_DIR` | `reports` | JSON and HTML reports |

`JARVIS_DEDUP_KEY` is the one to use in production: it lets a secrets manager
supply the key so it never touches disk. It must be at least 32 bytes
(64 hex characters).

### Matching

| setting | env | flag | default | meaning |
|---|---|---|---|---|
| `near_threshold` | `JARVIS_DEDUP_THRESHOLD` | `--threshold` | `0.95` | similarity at which two documents count as near-duplicates |
| `lsh_min_files` | `JARVIS_DEDUP_LSH_MIN_FILES` | — | `500` | corpus size at which shortlisting replaces all-pairs comparison |
| `max_pair_scores` | `JARVIS_DEDUP_MAX_PAIR_SCORES` | — | `2000` | cap on pair scores written into a report |
| `max_file_mb` | `JARVIS_DEDUP_MAX_FILE_MB` | — | `200` | files larger than this are recorded as skipped |
| `follow_symlinks` | `JARVIS_DEDUP_FOLLOW_SYMLINKS` | — | `false` | follow symlinks while walking the input folder |
| `workers` | `JARVIS_DEDUP_WORKERS` | `--workers` | `0` (auto) | parallel extraction workers — see [Throughput](#throughput) |

**On `near_threshold`.** 0.95 is a literature default, not a measurement on
your data. Shingling amplifies every difference by the shingle size, so the
right threshold depends heavily on how long your documents are — a 500-word
document tolerates about two changed words at 0.95, and a 50-word document
tolerates none. See the edit-budget formula in
[design-and-spike.md](design-and-spike.md).

**On `lsh_min_files`.** Below this, every pair is compared directly, which is
exact and has no recall loss; 100 documents is only 4,950 comparisons. Above
it, MinHash shortlisting is used. Set it to `0` to force shortlisting always.

### Fingerprinting — changing these invalidates an existing store

| setting | env | flag | default | meaning |
|---|---|---|---|---|
| `shingle_size` | `JARVIS_DEDUP_SHINGLE_SIZE` | `--shingle-size` | `5` | words per comparison window |
| `num_perm` | `JARVIS_DEDUP_NUM_PERM` | `--num-perm` | `128` | MinHash signature length |
| `minhash_seed` | `JARVIS_DEDUP_MINHASH_SEED` | — | `1` | fixes the permutation family, hence determinism |
| `store_shingle_hashes` | `JARVIS_DEDUP_STORE_SHINGLE_HASHES` | `--approx` inverts it | `true` | keep per-document shingle hashes for exact Jaccard |

These are written into the store. Changing one makes the store refuse to load
with a message telling you to rebuild, rather than silently comparing
fingerprints made under different rules.

**`shingle_size`** trades tolerance against precision: a smaller window
amplifies each difference less, so OCR errors and small edits hurt less, at
the cost of matching unrelated documents more readily. Try `3` for corpora of
short documents or poor scans.

**`store_shingle_hashes`** is the main storage lever. On (the default),
similarity is the exact Jaccard; the cost is roughly 20 bytes per distinct
shingle, so a 50,000-word document costs about a megabyte. Off (`--approx`),
the store is flat at about 2.8 KB per document and similarity is a MinHash
estimate — measured mean error 0.0092, mis-sorting roughly 1 pair in 200 at a
0.95 cutoff.

### Extraction and OCR

| setting | env | flag | default | meaning |
|---|---|---|---|---|
| `tika.url` | `JARVIS_DEDUP_TIKA_URL` | `--tika-url` | `http://localhost:9998` | Tika Server base URL |
| `tika.timeout_seconds` | `JARVIS_DEDUP_TIKA_TIMEOUT` | — | `300` | per-request timeout |
| `tika.max_retries` | `JARVIS_DEDUP_TIKA_MAX_RETRIES` | — | `3` | retries per request on a dropped connection, timeout, or 429/5xx |
| `tika.retry_backoff_seconds` | `JARVIS_DEDUP_TIKA_RETRY_BACKOFF` | — | `0.5` | first retry delay; doubles each attempt, with full jitter, capped at 30 s |
| `tika.ocr_language` | `JARVIS_DEDUP_OCR_LANGUAGE` | `--ocr-language` | `eng` | Tesseract languages, e.g. `eng+hin` |
| `tika.ocr_timeout_seconds` | `JARVIS_DEDUP_OCR_TIMEOUT` | — | `300` | OCR timeout |
| `tika.ocr_page_seg_mode` | `JARVIS_DEDUP_OCR_PSM` | `--ocr-psm` | Tesseract's own (3) | page segmentation mode |
| `tika.pdf_ocr_strategy` | `JARVIS_DEDUP_PDF_OCR_STRATEGY` | — | `auto` | `auto`, `no_ocr`, `ocr_only`, `ocr_and_text` |
| `tika.pdf_ocr_dpi` | `JARVIS_DEDUP_PDF_OCR_DPI` | — | `300` | render resolution for PDF OCR |
| `tika.pdf_sort_by_position` | `JARVIS_DEDUP_PDF_SORT_BY_POSITION` | — | `true` | deterministic PDF reading order |
| `tika.ocr_preserve_interword_spacing` | `JARVIS_DEDUP_OCR_INTERWORD_SPACING` | — | `true` | keep inter-word spacing in OCR output |

These change what text Tika returns, and therefore the fingerprints. A digest
of them (`tika_settings_id`) is stored alongside, so **scanning** into a store
built under different OCR settings is refused. Reporting is unaffected,
because it never re-extracts.

**On `ocr_page_seg_mode`.** Mode 11 ("sparse text") is markedly better on
screenshots and low-resolution images where text is not in paragraphs —
measured on a 96 DPI screenshot of seven ID numbers, it went from 4 of 7
digits correct to 7 of 7. It is *worse* on images embedded in documents, so it
is not the default. Pick it per corpus.

## Throughput

Extraction is the slow part of a scan, and almost all of that time is spent
waiting for Tika to answer over HTTP — a measured 634 ms for OCR on a PNG
against 22 ms for a plain text file. While a worker waits, it is doing
nothing and holds no lock, so running several in parallel converts almost
directly into wall-clock savings.

`workers` controls how many run at once:

| value | meaning |
|---|---|
| `0` (default) | auto: `2 × CPU count`, capped at 16 |
| `1` | fully sequential — easiest to read in the logs when debugging |
| `n` | exactly `n` threads |

```bash
jarvis-dedup run --workers 8
```

**The result does not depend on this number.** The scan runs in three phases
— triage, extract, commit — and only the middle one is parallel. Records are
written to the store in the order the files were discovered, whatever order
the workers happened to finish in, so a scan with 1 worker and a scan with 16
leave byte-identical databases. A test asserts exactly this.

Two things bound how high it is worth going:

- **The Tika server, not the client.** Tika runs a bounded pool of its own.
  Pushing far past it means requests queue inside Tika, and under enough load
  it starts replying 503 — which costs a retry rather than saving time. The
  cap of 16 is there for that reason.
- **Tesseract is CPU-bound on the server.** If Tika and your scan share a
  machine, OCR workers compete with each other for the same cores; more
  threads past the core count buys little.

Retries are separate from, and complementary to, this: with many workers a
busy server is likelier to shed a request, and `tika.max_retries` is what
stops that from turning into a permanently failed file. Backoff uses full
jitter so that parallel workers do not retry in lockstep.

## Worked examples

**A large corpus on an indexed store, key from the environment:**

```bash
export JARVIS_DEDUP_KEY="$(vault read -field=key secret/jarvis-dedup)"
export JARVIS_DEDUP_STORE="sqlite:///var/lib/jarvis-dedup/fp.db"
export JARVIS_DEDUP_LSH_MIN_FILES=500
jarvis-dedup run --input /mnt/documents
```

**Scanned or photographed documents, where 0.95 is too strict:**

```bash
jarvis-dedup run --threshold 0.85 --shingle-size 3 --ocr-psm 11
```

**Minimise storage on a very large corpus:**

```bash
JARVIS_DEDUP_STORE_SHINGLE_HASHES=false jarvis-dedup run
# or equivalently
jarvis-dedup run --approx
```

**Check what a scheduled job will actually do, without running it:**

```bash
jarvis-dedup config
```


## Sources

`--input` accepts a URI as well as a path. A bare path, or a mounted share,
uses the local walk; anything with a scheme is resolved through the source
registry.

| scheme | backend | extra |
|---|---|---|
| *(a path)* | local walk — includes any mounted SMB/NFS share | — |
| `file://` `smb://` `sftp://` `ftp://` | fsspec | `[remote]` |
| `s3://` `gs://` `az://` `abfs://` | fsspec | `[s3]`, `[gcs]`, `[azure]` |
| `onedrive://` `sharepoint://` | Microsoft Graph | `[sharepoint]` |

`jarvis-dedup config` lists the schemes actually resolvable in your install.

Credentials are never read from this project's config or environment
variables. Each backend uses its own ecosystem's mechanism — an AWS profile,
an SSH agent, a keyring entry, a device-code sign-in. Nothing is persisted
here.

Two behaviours differ on a remote source, and both are logged rather than
hidden:

- **Extraction is sequential.** `--workers` applies to the local parallel
  scan only.
- **Byte-identical files may not be downloaded at all** where the source
  reports its own content hash (SharePoint and OneDrive do). Those records
  carry `extracted: false` and the `source_hash` that justified it.

Register your own with the `jarvis_dedup.sources` entry-point group; see
[python-api.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/python-api.md).
