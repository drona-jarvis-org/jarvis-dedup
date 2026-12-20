# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

While the major version is 0, the public API may change between minor
versions. Anything that changes a *fingerprint* is called out explicitly,
because it means existing stores must be rebuilt.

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
- Open-source scaffolding: MIT licence, contributing guide, code of conduct,
  security policy, CI across Python 3.10–3.13.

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
