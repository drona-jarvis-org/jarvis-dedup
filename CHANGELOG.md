# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

While the major version is 0, the public API may change between minor
versions. Anything that changes a *fingerprint* is called out explicitly,
because it means existing stores must be rebuilt.

## [0.4.0] - 2026-12-27

### Added — text-in service

- `jarvis-dedup serve` — a JSON service for callers that **already have the
  document text**. `GET /health`, `GET /stats`, `POST /compare`,
  `POST /check`, `POST /index`. Tika is never contacted; a test runs every
  route against an extractor that raises if touched.
- `Deduper.add_text()` and `Deduper.check()` — the same thing in-process.
  A fingerprint derived from text is identical to one the library derives
  from that text itself, so corpora built through the service, the CLI and
  the API mix freely.
- The extractor is now built lazily, so a text-only caller never constructs
  one at all.
- Stdlib only — no web framework is added to the dependency set. Binds
  `127.0.0.1`, has no authentication, caps request bodies, and never logs a
  request body.

### Added
- **A public Python API.** The package exported only `__version__` before;
  it shipped `py.typed` and sat on PyPI with no way to use it from code.
  - `compare_files`, `compare_bytes`, `compare_texts` — one-shot, and
    persist **nothing**: no store, no key on disk, an ephemeral HMAC key
    per call. A test asserts no file is created.
  - `Deduper` — an indexed corpus with `add_folder`, `add_file`,
    `add_source`, `find_similar` and `groups`. Reads and writes the same
    store the CLI does.
- **Sources.** `--input` now accepts a URI. `smb://`, `sftp://`, `s3://`,
  `gs://`, `az://` and more via fsspec; `onedrive://` and `sharepoint://`
  via Microsoft Graph. Each is an optional extra; the core installs none
  of them. A mounted share still needs nothing at all.
  - On SharePoint and OneDrive, byte-identical files are detected from
    Graph's own content hashes **without being downloaded**.
  - Third parties can register sources through the `jarvis_dedup.sources`
    entry-point group.
- `jarvis-dedup compare a.pdf b.docx` — two files, one verdict, nothing
  stored. Exit status is the answer, so it works in a shell condition.
- `--open` opens the HTML report when a run finishes.
- `TikaExtractor.extract_bytes()`, `fingerprint.stream_hash()` and
  `bytes_hash()` — extraction and hashing no longer require a filesystem
  path, which is what makes every remote source possible.
- `docs/python-api.md`.

### Fixed
- `s3://`, `gs://` and `abfs://` were not recognised as URIs, because
  `"s3".isalpha()` is False. Every S3, GCS and Azure target would have
  been treated as a local path.
- A multipart S3 ETag is a digest of digests, not of the content. It is no
  longer accepted as a content hash; doing so would have declared
  unrelated objects byte-identical.
- A remote `--input` was logged as a mangled local path, because `Config`
  resolves a relative input against `root` — turning `smb://host/share`
  into `<root>/smb:/host/share` in the log line.
- `--with-text` and `purge-text` help text no longer hardcodes
  `db/extracted_text.json`, which stopped being the only location when the
  text store became pluggable in 0.3.0.

## [0.3.1] - 2026-12-26

### Fixed
- **Every link on the PyPI project page was broken.** `pyproject.toml`
  renders `README.md` as the project description, so the ten relative links
  in it (`FORMATS.md`, `docs/configuration.md`, `LICENSE`, …) resolved
  against pypi.org and 404'd. They are now absolute GitHub URLs. Two tests
  guard it: one rejects any relative link in the README, the other checks
  every absolute one points at a file that exists.

  PyPI does not allow a release to be replaced, which is why this is 0.3.1
  rather than a corrected 0.3.0.

### Changed
- README leads with `pip install jarvis-dedup`, and carries a PyPI version
  badge.

## [0.3.0] - 2026-12-20

Throughput and robustness. Nothing here changes a fingerprint, so **existing
stores remain valid and do not need rebuilding.**

### Added
- **Parallel extraction** (`--workers N`, `JARVIS_DEDUP_WORKERS`). Extraction
  is dominated by waiting on Tika over HTTP — a measured 634 ms for OCR on a
  PNG against 22 ms for plain text — so the work is I/O-bound and threads
  convert almost directly into wall-clock savings. Measured **3.4× faster**
  on a 34-file corpus with 10 OCR'd images (4.31 s → 1.27 s at 8 workers).
  Defaults to `2 × CPU count`, capped at 16.

  The result does not depend on the worker count. A scan runs in three
  phases — triage, extract, commit — and only the middle one is parallel;
  records are committed in discovery order whatever order the workers finish
  in. Verified both by a test that runs the same corpus at 1 and 8 workers
  and compares the stores, and against the real 34-file corpus at 1 and 16
  workers, where all 34 records, including all 10 OCR'd images, came out
  bit-identical.
- **Automatic retries for Tika requests** (`JARVIS_DEDUP_TIKA_MAX_RETRIES`,
  default 3). A dropped connection, a timeout, or a 408/429/5xx is retried
  with exponential backoff and full jitter, capped at 30 s. Previously a
  single transient blip permanently marked a document as failed — a real
  risk on a corpus large enough to take hours. A 4xx other than 429 is
  **not** retried: it means the document is unparseable, so retrying only
  wastes time.
- **Progress reporting** during long scans: a rate and an estimated time
  remaining, logged periodically rather than per file.
- `docker-compose.yml` for Tika with Tesseract already in it — previously
  the fiddliest part of getting started. Pinned, not `:latest`, because the
  Tika version is part of what makes a fingerprint reproducible.
- `py.typed` marker (PEP 561). The package has always carried the
  `Typing :: Typed` classifier, but without this marker a type checker in a
  downstream project ignored every annotation. **mypy now runs in CI.**
- A coverage floor in CI (85%; the suite is at 91%), so coverage cannot
  slide quietly.
- `CODE_OF_CONDUCT.md`, `.github/dependabot.yml`, and a release workflow
  that publishes to PyPI via Trusted Publishing — no stored API token.
- **The extracted-text store is now pluggable**, with its own DSN, registry
  and `jarvis_dedup.textstore` entry-point group — the same mechanism the
  fingerprint store uses, kept deliberately separate because a backend there
  holds *readable documents* rather than hashes. Ships `json` (the previous
  behaviour) and `sqlite`. New `--text-store` flag and
  `JARVIS_DEDUP_TEXT_STORE`.
- `--text-max-chars` / `JARVIS_DEDUP_TEXT_MAX_CHARS`. The per-document cap
  on captured text was hard-coded at 200,000 and never reachable from
  configuration; it was the last hard-coded setting in the project.
- **`jarvis-dedup formats`** — what can be read, in three tiers of
  confidence: *verified* (exercised end-to-end, a test fails if it breaks),
  *supported* (Tika ships a parser, not pinned by a test here), *declared*
  (everything else). `--live` asks your own Tika server instead, which is
  the only answer that cannot go stale.
- [`FORMATS.md`](FORMATS.md): the format tiers, OCR coverage and tuning,
  per-format handling, the normalisation pipeline, and what happens to files
  that yield no text.
- A **"choosing a threshold"** section in the README, deriving the edit
  budget per document length from `e ≤ S(1−T)/(k(1+T))` and giving concrete
  starting points per corpus type. A test re-derives the published table
  from the formula so the two cannot drift.

### Changed
- `Config.text_path` is now `Config.text_dsn`, a DSN rather than a path.
  `text_path` is retained as a property, and `JARVIS_DEDUP_TEXT_PATH` is
  still honoured, so existing setups keep working.
- `jarvis-dedup config` reports both backend registries separately.
- `TikaExtractor` is now safe to use from several threads: each thread gets
  its own `requests.Session`, since `Session` is not documented as
  thread-safe. An explicitly injected session is still shared, which is what
  the test suite relies on.
- Near-duplicate candidate generation was restructured so the candidate set
  is never transiently `None`; the in-memory band index moved into
  `_index_in_memory`. Behaviour is unchanged.

### Fixed
- A retried upload sent an already-consumed file handle, which would have
  PUT an empty body on the second attempt and returned no text for a
  perfectly good document. Found while writing the retry tests; the bug
  never shipped, and there is now a test pinning the behaviour.
- The new text backends passed the whole DSN into `Path()`, so
  `sqlite:///var/texts.db` was treated as a *relative* path and the store
  was written under a directory literally named `sqlite:`. Caught by running
  it end-to-end rather than by the unit tests, which compared the wrong path
  against the wrong path; there is now a test pinning the absolute location.
- Opening a SQLite text backend created the database as a side effect, so
  merely asking whether a text store existed left an empty one behind on
  every `report` run. Opening is now free of side effects.

## [0.2.0] - 2026-12-20

First public release.

### Added
- **Pluggable storage backends.** The fingerprint store is now addressed by a
  DSN and resolved to a backend. Ships with `json` (single file, the default)
  and `sqlite` (indexed, for large corpora). Third parties can register their
  own in-process or publish one through the `jarvis_dedup.storage` entry-point
  group — no change to this package required. See [docs/storage.md](docs/storage.md).
- **Backend-accelerated matching.** A backend may answer two bulk questions
  itself: grouping by a hash column, and shortlisting near-duplicate
  candidates from a persisted band index. The SQLite backend does both, which
  removes the in-memory shortlist index — measured at ~9 KB per document, or
  0.9 GB at 100,000 documents.
- **Full configuration layer.** Every setting now has a default, an
  environment variable and, where useful, a command-line flag, with documented
  precedence. Optional `jarvis-dedup.toml` or a `[tool.jarvis_dedup]` section
  in `pyproject.toml`. See [docs/configuration.md](docs/configuration.md).
- `jarvis-dedup config` prints the effective settings and where each came
  from; `--env` lists every variable.
- `--store` selects the fingerprint store; `--version` prints the version.
- `benchmarks/` — the three scripts that produced every performance figure in
  the documentation, so the numbers can be re-checked on other hardware.
- Open-source scaffolding: MIT licence, contributing guide, security policy,
  CI across Python 3.10–3.13.

### Changed
- `--db` is still accepted but hidden; prefer `--store`.
- `Config.db_path` is retained as a property over `Config.store_dsn`.
- The JSON file layout is **unchanged**, so stores written by 0.1.0 are read
  without a rebuild.

### Fixed
- SQLite stores now checkpoint their write-ahead log on close, so copying the
  `.db` file alone no longer loses recent writes.

## [0.1.0] - 2026-09-19

Initial internal version.

### Added
- Three-tier detection: byte-identical (SHA-256), exact content duplicates
  (HMAC-SHA256 of normalised text), and near-duplicates (Jaccard over 5-word
  shingles, with MinHash + LSH shortlisting above 500 documents).
- All text extraction through Apache Tika, including OCR via Tesseract.
- Normalisation that makes the same content match across file formats.
- JSON fingerprint store holding no document text.
- JSON and self-contained interactive HTML reports.
- Opt-in extracted-text store for the HTML report's text view, bound to the
  file digest it came from so stale text is withheld rather than shown.

### Fixed
- Byte-identical detection now covers files whose text extraction failed, so
  two identical un-OCR'd images are no longer reported as unique.
- Duplicated OOXML title metadata is removed before fingerprinting; PowerPoint
  copies slide text into document properties and Tika emits both.
- Embedded-resource markers (for example `/docProps/thumbnail.jpeg`) no longer
  reach the fingerprint.
- LSH band selection is recall-first: the textbook split recalled only ~58% of
  true 0.95 pairs.

[0.2.0]: https://github.com/drona-jarvis-org/jarvis-dedup/releases/tag/v0.2.0
[0.1.0]: https://github.com/drona-jarvis-org/jarvis-dedup/releases/tag/v0.1.0
