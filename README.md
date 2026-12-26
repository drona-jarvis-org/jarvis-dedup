<div align="center">

# jarvis-dedup

### Find duplicate and near-duplicate documents — including scanned images — **without ever storing the documents.**

[![PyPI](https://img.shields.io/pypi/v/jarvis-dedup)](https://pypi.org/project/jarvis-dedup/)
[![CI](https://github.com/drona-jarvis-org/jarvis-dedup/actions/workflows/ci.yml/badge.svg)](https://github.com/drona-jarvis-org/jarvis-dedup/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%20%E2%80%93%203.13-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/LICENSE)
[![Coverage](https://img.shields.io/badge/coverage-88%25-brightgreen)](#development)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-blue)](https://mypy-lang.org/)

**[Install](#install)** · **[Quick start](#quick-start)** · **[Use from code](#use-it-from-code)** ·
**[Business cases](#where-this-earns-its-keep)** · **[Privacy model](#privacy-model)** · **[Docs](https://github.com/drona-jarvis-org/jarvis-dedup/tree/main/docs)**

</div>

---

Text is extracted, fingerprinted, and **destroyed**. What persists is a keyed,
irreversible hash. Copy the database, back it up, or hand it to another team —
it exposes no word of any document. Steal it and you cannot reconstruct a
sentence, or even confirm a document you already guessed.

That constraint is the point. The organisations with the most duplicate data —
legal, healthcare, financial services, government — are the ones least able to
hand their documents to a tool.

<table>
<tr>
<td width="33%" valign="top">

**Finds what hashing misses**

A PDF and a DOCX of one contract share no bytes. Matching is on normalised
text, so they match anyway — and so does the draft with three words changed.

</td>
<td width="33%" valign="top">

**Stores nothing readable**

HMAC-SHA256 over normalised text. No document text, no reversible digest, no
plaintext anywhere in the store.

</td>
<td width="33%" valign="top">

**Deterministic and explainable**

Same inputs, same fingerprints, every run. Every verdict shows the pair, the
score, and the method that decided it.

</td>
</tr>
</table>

---

## Quick start

```bash
pip install jarvis-dedup
```

```bash
jarvis-dedup run --input /path/to/documents
```

```
files fingerprinted : 13   (of 13 in db, 0 via OCR)

T0  BYTE-IDENTICAL FILES  (2 groups)
      - policy_v1.txt    - policy_v1 (copy).txt

T1  EXACT CONTENT DUPLICATES  (2 groups)
      - invoice_original.txt   .docx   .pdf   .rtf   .html
        ^ five formats, zero shared bytes, one content hash

T2  NEAR DUPLICATES  >= 95%  (1 group)
      - invoice_v2.txt joins the group at 98.86%
```

<p align="center">
  <img src="https://raw.githubusercontent.com/drona-jarvis-org/jarvis-dedup/main/docs/images/report-overview.jpg" alt="jarvis-dedup HTML report: summary tiles and a sortable file table" width="100%">
</p>

<p align="center"><sub>Every run writes a self-contained HTML report — no CDN, no build step, no server.
By default it embeds <b>no document text at all</b>, so it can be shared with people who should not see the documents.</sub></p>

---

## Where this earns its keep

Duplicate unstructured data is rarely a tidiness problem. It is a cost, risk
and accuracy problem:

| | the problem | what dedup changes |
|---|---|---|
| **Cloud migration** | you pay to move, store, and then back up the same file dozens of times | shrink the corpus before it becomes a recurring bill |
| **Data security posture** | every copy of a document is classified again, burning scan budget on content you have already seen | classify once, apply the verdict to the whole cluster |
| **eDiscovery and legal review** | review is billed per document, and near-identical drafts are reviewed again and again | collapsing near-duplicates collapses the bill |
| **Right to erasure / DSARs** | you must find *every* copy, including the lightly edited one | exact hashing misses those; near-duplicate detection does not |
| **RAG pipelines** | duplicate chunks crowd the retrieval window and inflate the vector bill | deduplicate before you embed |
| **Records retention / ROT** | "redundant, obsolete, trivial" cleanup stalls without evidence | the report *is* the evidence, and it names no content |

### The result that makes the case

<p align="center">
  <img src="https://raw.githubusercontent.com/drona-jarvis-org/jarvis-dedup/main/docs/images/report-format-blind.jpg" alt="The same invoice as html, pdf, rtf and plain text, every one marked content identical at 100%" width="100%">
</p>

<p align="center"><sub>One invoice stored five ways — <code>.txt</code>, <code>.docx</code>, <code>.pdf</code>,
<code>.rtf</code>, <code>.html</code>. <b>Zero shared bytes between any two of them. One content hash, 100%.</b>
The sixth file differs by a single value and lands at 98.86%.</sub></p>

A checksum sees five unrelated files there. That gap — between what byte
hashing finds and what is actually duplicated — is the whole problem.

---

## Why it exists

"Duplicate" is not one question. It is three, and they need different
machinery:

| | question | how | catches |
|---|---|---|---|
| **T0** | is this literally the same file? | SHA-256 of the bytes | copies |
| **T1** | do these say the same thing? | keyed hash of normalised text | the same content as `.docx`, `.pdf`, `.txt` — **zero shared bytes** |
| **T2** | do these say *almost* the same thing? | Jaccard over word shingles | revisions, one clause changed, OCR variants |

T0 is not redundant: it needs no text, so it still works when a file fails to
parse or OCR is unavailable. Two identical scans nobody could OCR are still
correctly reported as duplicates of each other.

**Matching is format-blind.** Extraction cares about file formats; matching
does not. Once text is extracted and normalised, a `.docx` and a `.pdf` of
the same document are the same string, so they produce the same hash:

```
contract.docx  ─┐
contract.pdf   ─┼→  extract → normalise → one identical content hash
contract.txt   ─┤
scan_of_it.png ─┘   (this one arrives via OCR)
```

Four files, zero bytes in common, one group.

### What each tier can be tuned with

| tier | knobs |
|---|---|
| **T0** | nothing — a file either has the same bytes or it does not |
| **T1** | normalisation rules (`NORMALIZER_VERSION`) |
| **T2** | `--threshold`, `--shingle-size`, `--num-perm`, `--approx` |

Everything in that last row is a flag, an environment variable and a config
file key. See [choosing a threshold](#choosing-a-threshold) for what to
actually set them to.

### What it can read

Tika reads **1,682 media types across 84 parsers**, so the honest answer is
in tiers of confidence rather than one number:

| tier | meaning | examples |
|---|---|---|
| **Verified** | exercised by the test suite; CI fails if it breaks | `.txt` `.pdf` `.docx` `.pptx` `.png` `.jpg` |
| **Supported** | Tika ships a parser, in common use, not pinned by CI | `.xlsx` `.doc` `.xls` `.ppt` `.odt` `.rtf` `.html` `.csv` `.eml` `.msg` `.epub` `.zip` |
| **Declared** | everything else Tika advertises | ask your own server |

```bash
jarvis-dedup formats          # the tiers above; works offline
jarvis-dedup formats --live   # what YOUR Tika server actually supports
```

**OCR** covers `.png` `.jpg` `.jpeg` `.tif` `.tiff` `.bmp` `.gif` `.jp2`
`.jpx` `.ppm` — and only when the Tika server has Tesseract. Without it,
images silently yield empty text rather than failing, which is the most
common setup mistake; `jarvis-dedup doctor` checks for exactly that.

Full detail, including per-format handling and normalisation:
**[FORMATS.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/FORMATS.md)**.

## What makes it different

- **The store holds no text.** Only keyed hashes and MinHash signatures. A
  test greps the real database file on every run to keep it that way.
- **Hashes are keyed**, so holding the database alone does not let anyone
  confirm a guessed document by hashing it themselves.
- **Deterministic.** Same input, same output, on any machine — no `hash()`,
  no unsorted iteration reaching an output, seeded permutations.
- **Honest about its limits.** [docs/determinism.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/determinism.md)
  documents exactly where OCR makes results unreproducible, with measured
  error rates rather than reassurance.
- **Works at scale.** 100,000 documents: shortlisting and scoring measured at
  **11.7 seconds**, against 7.4 hours for exhaustive comparison.

---

## Install

```bash
pip install jarvis-dedup
```

Text extraction needs an Apache Tika server. The quickest way to get one
with OCR already in it:

```bash
curl -O https://raw.githubusercontent.com/drona-jarvis-org/jarvis-dedup/main/docker-compose.yml
docker compose up -d
jarvis-dedup doctor         # confirms the server, OCR and paths
```

Or from a checkout, if you want the samples and benchmarks too:

```bash
git clone https://github.com/drona-jarvis-org/jarvis-dedup.git && cd jarvis-dedup
pip install -e .
docker compose up -d
```

### About that Tika server

All text extraction — every format, plus OCR — goes through an
[Apache Tika](https://tika.apache.org/) server. Nothing else reads your
files. `docker compose up -d` is the path of least resistance because the
image it pins already contains
[Tesseract](https://tesseract-ocr.github.io/).

No Docker? A helper script falls back to a cached JAR:

```bash
./scripts/start_tika.sh -d        # background; waits until it answers
```

That route needs Tesseract installed separately (`brew install tesseract`,
`apt install tesseract-ocr`). **This matters more than it sounds:** a Tika
server without Tesseract does not fail on an image — it quietly returns
empty text, so every scanned document looks blank. `doctor` checks for
exactly this and says so rather than letting you find out from a confusing
report.

## Use

```bash
./.venv/bin/python scripts/make_samples.py    # optional synthetic demo files
jarvis-dedup run
```

### Pointing it at your files — `--input`

Everything starts with one directory. By default that is `input/` beside the
project root, which is why the quickstart works with no flags at all:

```bash
jarvis-dedup run                             # reads ./input/
jarvis-dedup run --input /mnt/share/legal    # read somewhere else
jarvis-dedup run --input ~/Downloads/batch-7 # anywhere you can read from
```

**Nothing is written to `--input`.** The directory is opened read-only: no
file is moved, renamed, modified or deleted, ever. Results go to `reports/`
and fingerprints to the store. Deleting duplicates is your decision to make
with the report in hand — this tool will not make it for you.

What it picks up:

| | |
|---|---|
| **Recursive** | every subdirectory, to any depth |
| **Deterministic order** | the walk is sorted, so two runs see files in the same order |
| **Skipped** | dotfiles and dot-directories, `.DS_Store`, `Thumbs.db`, `.gitkeep` |
| **Symlinks** | not followed, so a link loop cannot hang the scan and a file linked twice is not counted twice |
| **Zero-byte files** | recorded with status `empty`, never sent to Tika |

Two directories you should not confuse:

- `--input` is **where the documents are**.
- `--root` is **where the tool keeps its own files** — `db/`, `reports/`,
  `logs/`. It defaults to the current directory. Use it when you want to
  scan a share but keep the store somewhere else:

```bash
jarvis-dedup run --root ~/dedup-workspace --input /mnt/share/legal
```

### The commands

```bash
jarvis-dedup doctor        # start here: is Tika up, is OCR present, are paths writable
jarvis-dedup run           # scan, then report
```

| command | needs Tika? | what it does |
|---|---|---|
| `run` | yes | `scan` then `report`, the usual entry point |
| `scan` | yes | extract, fingerprint, update the store — writes no report |
| `report` | **no** | group and report from the store alone |
| `doctor` | yes | check the server, OCR languages, paths and permissions |
| `config` | no | print effective settings and where each value came from |
| `formats` | no | list readable formats (`--live` asks your running server) |
| `stats` | no | summarise the store: counts, OCR usage, store size |
| `compare` | yes | compare two files directly; stores nothing, exit status is the verdict |
| `serve` | **no** | HTTP service taking already-extracted text |
| `purge-text` | no | delete the opt-in extracted-text store |

The split between `scan` and `report` is the useful part. Extraction is the
slow, Tika-dependent step; grouping is neither. Once a corpus is scanned you
can re-group it at as many thresholds as you like, in seconds, offline:

```bash
jarvis-dedup scan                      # once, slow, needs Tika
jarvis-dedup report --threshold 0.95   # strict
jarvis-dedup report --threshold 0.85   # looser — same store, no re-extraction
```

`config` is the one to reach for when a setting is not doing what you expect.
It prints each value *and its source*, so a stray environment variable has
nowhere to hide:

```bash
jarvis-dedup config          # effective settings, with provenance
jarvis-dedup config --env    # every environment variable that is read
```

### Flags

Flags are grouped by what they affect. Anything not listed for a command is
accepted but ignored — `report` never contacts Tika, so OCR flags do nothing
there.

**Input and output**

| flag | default | meaning |
|---|---|---|
| `--input DIR` | `<root>/input` | directory to read documents from |
| `--root DIR` | current directory | where `db/`, `reports/` and `logs/` live |
| `--config FILE` | — | TOML config file to load |
| `--no-html` | off | write only `latest.json`, skip the HTML report |
| `--include-exact` | off | also list exact-duplicate groups in the near-duplicate section |
| `-v`, `--verbose` | off | per-file progress |

**Matching**

| flag | default | meaning |
|---|---|---|
| `--threshold T` | `0.95` | Jaccard similarity at which two documents count as near-duplicates |
| `--shingle-size N` | `5` | words per shingle; lower tolerates more word-level error |
| `--num-perm N` | `128` | MinHash permutations; higher is more accurate and larger |
| `--approx` | off | score from MinHash estimates instead of exact Jaccard — roughly 9× smaller store, approximate scores |

See [Choosing a threshold](#choosing-a-threshold) before changing the first two.

**Storage**

| flag | default | meaning |
|---|---|---|
| `--store DSN` | `db/fingerprints.json` | fingerprint store; a bare path picks a backend by extension |
| `--text-store DSN` | `db/extracted_text.json` | where `--with-text` puts readable text |
| `--text-max-chars N` | `200000` | per-document cap on captured text |
| `--with-text` | **off** | **also store the extracted text.** Off by default for a reason — see [Privacy model](#privacy-model) |
| `--rebuild` | off | ignore cached fingerprints and re-extract everything |
| `--no-prune` | off | keep records for files that no longer exist |

**Tika and OCR**

| flag | default | meaning |
|---|---|---|
| `--tika-url URL` | `http://localhost:9998` | Tika Server endpoint |
| `--ocr-language LANG` | Tika's default | Tesseract language, e.g. `eng`, `deu`, `eng+deu` |
| `--ocr-psm N` | Tesseract's default | page segmentation mode; `11` suits sparse text and screenshots |

**Performance**

| flag | default | meaning |
|---|---|---|
| `--workers N` | auto (2× CPUs, capped at 16) | parallel extraction threads. Cannot change the result — only how fast you get it |

Common adjustments:

```bash
jarvis-dedup run --threshold 0.85        # looser, for OCR-heavy corpora
jarvis-dedup run --shingle-size 3        # more tolerant of word-level errors
jarvis-dedup run --ocr-psm 11            # sparse-text OCR, for screenshots
jarvis-dedup run --store sqlite:///fp.db # indexed store, for large corpora
jarvis-dedup run --approx                # ~9x smaller store, estimated scores
jarvis-dedup run --with-text             # store text so the HTML modal works
jarvis-dedup run --rebuild               # ignore cached fingerprints
jarvis-dedup run --workers 8             # parallel extraction (default: auto)
```

Every flag also has an environment variable and a TOML key — see
[docs/configuration.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/configuration.md)
for the full precedence rules.

Outputs:

```
db/fingerprints.json      the store (hashes only)
db/.secret_key            the HMAC key, mode 0600 — back this up
reports/latest.json       groups, per-file verdicts, every pairwise score
reports/latest.html       interactive report — open this one
logs/run_*.log            names, hashes and scores; never text
```

**Back up `db/.secret_key`.** Fingerprints are keyed with it. Lose it and
every stored hash becomes meaningless — you would have to re-extract the
whole corpus to compare anything again.

### Use it from code

```python
from jarvis_dedup import compare_files, Deduper

# Two files. Creates no database, writes no key, leaves no trace.
compare_files("contract.pdf", "contract.docx").tier      # 'same-content'

# A corpus you can query.
with Deduper(store="sqlite:///fp.db") as dd:
    dd.add_folder("/mnt/share/legal")
    for hit in dd.find_similar("incoming.pdf"):
        print(hit.tier, hit.similarity, hit.path)
```

Or without leaving the shell — exit status is the answer, so it composes:

```bash
jarvis-dedup compare a.pdf b.docx && echo "duplicate"
```

**Already have the text?** Skip the extractor entirely — Tika is never
contacted on this path:

```python
dd.add_text("contract-001", text_your_pipeline_already_extracted)
dd.check(some_other_text)            # -> [Match, ...]
```

or over HTTP, for callers that are not Python:

```bash
jarvis-dedup serve --store sqlite:///fp.db
curl -s localhost:8808/check -d '{"text": "<extracted text>"}'
```

`GET /health` `GET /stats` `POST /compare` `POST /check` `POST /index`.
It binds `127.0.0.1` and has **no authentication** — keep it on loopback or
put it behind something that does. A test runs every route against an
extractor that raises if touched, so "no Tika" cannot quietly stop being true.

Documents need not be on a local disk:

```bash
jarvis-dedup run --input smb://fileserver/legal
jarvis-dedup run --input "sharepoint://contoso.sharepoint.com/sites/Legal"
```

| target | needs |
|---|---|
| a mounted SMB/NFS share | nothing — it is just a path |
| `smb://` `sftp://` | `pip install "jarvis-dedup[remote]"` |
| `s3://` `az://` `gs://` | `pip install "jarvis-dedup[s3]"` / `[azure]` / `[gcs]` |
| `onedrive://` `sharepoint://` | `pip install "jarvis-dedup[sharepoint]"` |

On SharePoint and OneDrive, byte-identical duplicates are found from Graph's
own content hashes **without downloading anything** — on a large tenant that
is most of the duplicates for none of the egress. Authentication is
device-code; no credential is stored by this project.

Full reference: [docs/python-api.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/python-api.md).

### The HTML report

Self-contained, no CDN, no build step. A sortable file table, the three group
listings, a **near misses** table of pairs that scored *below* the threshold —
the quickest way to tell whether your threshold is right — and a modal per
file with every hash, every pairwise score, and the extracted text if you
opted into storing it.

<p align="center">
  <img src="https://raw.githubusercontent.com/drona-jarvis-org/jarvis-dedup/main/docs/images/report-groups.jpg" alt="Duplicate groups with every pairwise score and the method used for each" width="100%">
</p>

<p align="center"><sub>Every pair is shown with the method that decided it —
<code>identical_hash</code> or <code>exact_jaccard</code> — so a verdict can always be
explained, not just asserted.</sub></p>

**By default the report embeds no document text at all** — only names, hashes
and scores, so it can be shared with people who should not see the documents.
Pass <code>--with-text</code> and the report says so in a banner at the top.

---

## How it works

Seven stages. [docs/how-it-works.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/how-it-works.md) walks through each
with worked examples whose numbers were computed by running the code.

```
input ─► collect ─► read (Tika + OCR) ─► clean ─► fingerprint ─► store ─► match ─► report
                                                       ▲
                                        text is destroyed here and
                                        never written to disk
```

**Collect** — walk the folder in sorted order, checksum the bytes. That
checksum is both the T0 fingerprint and the cache key, so unchanged files are
never re-read.

**Read** — one call per file to Tika, which picks a reader from the content:
PDF, Office, HTML, or OCR for images. Two container artefacts are then removed
because neither is document text: duplicated title metadata (PowerPoint copies
slide text into document properties, and Tika emits both) and placeholder
markers for embedded objects.

**Clean** — six transformations that make the same content comparable across
formats: unify equivalent characters, drop invisible ones, rejoin hyphenated
line breaks, lower-case, **replace every run of punctuation with a space**,
collapse whitespace. That fifth step is what makes a spreadsheet and a Word
document converge, because punctuation is where formats disagree most.

**Fingerprint** — a keyed hash of the whole text for T1; a set of keyed hashes
of overlapping five-word windows for T2; and a 128-number MinHash summary of
that set, used as an index key.

**Match** — bucket by hash for T0 and T1. For T2, shortlist (all pairs below
500 documents, MinHash LSH above), score each candidate, then group the
surviving links into connected components.

### The one thing worth internalising

Shingling amplifies every difference by the window size. The *same*
single-word edit means completely different things at different document
lengths:

| document | words | shingles | similarity after one word changes | verdict at 0.95 |
|---|---|---|---|---|
| short invoice | 13 | 9 | **0.6364** | not a duplicate |
| long contract | 600 | 497 | **0.9801** | duplicate |

Both measured. The edit budget follows directly:

```
e ≤ S(1 − T) / (k(1 + T))        at T = 0.95, k = 5  →  e ≤ S / 195
```

A 5,000-word document tolerates about 25 changed words. A 50-word document
tolerates **none**. Use this, not intuition, to pick your threshold.

---

## Storage

The store is addressed by a DSN and backed by a pluggable backend.

```bash
jarvis-dedup run --store db/fingerprints.json      # default: one file
jarvis-dedup run --store sqlite:///var/lib/fp.db   # indexed, for scale
jarvis-dedup run --store mybackend://host/db       # your own
```

| corpus | use | why |
|---|---|---|
| up to ~10,000 | `json` | one readable, diffable file; no dependencies |
| 10,000 – ~5M | `sqlite` | indexed lookups, incremental writes, no server |
| beyond, or multi-writer | custom backend | concurrency and replication |

Writing a backend is a subclass and one registration call; publish an entry
point and it works with no change to this package:

```toml
[project.entry-points."jarvis_dedup.storage"]
postgresql = "my_package.backend:PostgresBackend"
```

Two optional hooks let a backend answer bulk questions itself — grouping by a
hash column, and shortlisting candidates from a persisted band index. The
SQLite backend does both, which removes the in-memory shortlist index
(measured ~9 KB per document, 0.9 GB at 100,000). Full contract in
[docs/storage.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/storage.md).

**Both stores are pluggable, separately.** The opt-in extracted-text store
(`--with-text`) has its own DSN and its own registry, because a backend
there holds *readable documents* rather than hashes and deserves a
deliberate, separate decision:

```bash
jarvis-dedup run --with-text --text-store sqlite:///var/lib/texts.db
```

```toml
[project.entry-points."jarvis_dedup.textstore"]
vault = "my_package.backend:VaultTextBackend"
```

Nothing about storage is hard-coded: location, backend and the per-document
text cap are all configurable. `jarvis-dedup config` prints both registries.

## Configuration

Nothing is hard-coded. Every setting has a default, an environment variable
and usually a flag, with documented precedence:

```
command-line flag  >  environment variable  >  config file  >  default
```

```bash
jarvis-dedup config          # what is in effect, and where each value came from
jarvis-dedup config --env    # every variable, with * marking the set ones
```

```toml
# jarvis-dedup.toml
[tool.jarvis_dedup]
store_dsn      = "sqlite:///var/lib/jarvis-dedup/fp.db"
near_threshold = 0.90

[tool.jarvis_dedup.tika]
url          = "http://tika.internal:9998"
ocr_language = "eng+hin"
```

In production, supply the key from a secrets manager so it never touches disk:

```bash
export JARVIS_DEDUP_KEY="$(vault read -field=key secret/jarvis-dedup)"
```

All settings: [docs/configuration.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/configuration.md).

### Choosing a threshold

The default is `0.95`. What that actually means is derivable rather than
arbitrary — the similarity of two documents that differ by `e` word edits,
where `S` is the shingle count and `k` the shingle size, is:

```
J ≈ (S − k·e) / (S + k·e)        rearranged:   e ≤ S(1 − T) / (k(1 + T))
```

Each edited word perturbs `k` shingles, so a 5-word shingle amplifies every
edit fivefold. At `T = 0.95` and `k = 5` that is **`e ≤ S / 195`**:

| document length | edits tolerated at 0.95 | at 0.90 | at 0.85 |
|---|---|---|---|
| 200 words | 1 | 2 | 3 |
| 500 words | 2 | 5 | 8 |
| 2,000 words | 10 | 21 | 32 |
| 10,000 words | 51 | 105 | 162 |

So a 200-word document is a *bad* candidate for `0.95`: one changed word
drops it out. Short documents need a lower threshold, or a smaller shingle.

| if your corpus is… | use |
|---|---|
| clean text, near-identical revisions | `--threshold 0.95` (default) |
| OCR-heavy, scans, photos | `--threshold 0.85` and `--shingle-size 3` |
| short documents (under ~300 words) | `--threshold 0.85`, or `--shingle-size 3` |
| legal/contract text, boilerplate-heavy | `--threshold 0.97` to avoid grouping on shared boilerplate |

`--shingle-size 3` is the other dial: it lowers the amplification from 5× to
3×, so it tolerates more word-level error at the same threshold, at the cost
of more coincidental matches between unrelated documents.

**What is not yet measured:** precision and recall against a labelled
corpus. The formula above tells you the edit tolerance exactly; it does not
tell you how often two genuinely unrelated documents cross your threshold on
*your* data. Treat the table as a starting point, not a guarantee, and check
the per-pair scores in the HTML report. This is tracked as an open spike
([docs/design-and-spike.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/design-and-spike.md), S2).

## Privacy model

```
documents live here ───────────────┐        ┌────────── only hashes here
                                   ▼        ▼
input/ ──► Tika server ──► processing ──────┼──► fingerprint store
(on disk)  (RAM, HTTP)     (RAM only)       ├──► reports
                                            └──► logs
```

Text exists only as a local variable inside the fingerprinting step. Stated
plainly, because they are real: file names, sizes and word counts **are**
stored, so document length leaks; and anyone holding both the store and the
key could test guessed five-word phrases. Protect the key accordingly.

`--with-text` is the deliberate exception: it writes extracted text in clear
for the report's text view, warns at runtime, marks the report with a red
banner, and is removable with `purge-text`. Off by default.

Full model and hardening checklist: [SECURITY.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/SECURITY.md).

---

## Performance

Measured on an Apple M3, 8 cores, 16 GB, Python 3.14.

**Per document, by stage** — building the MinHash summary is ~90% of
processing at every size:

| words | clean | tokenise | windows | doc hash | phrase hashes | summary | total |
|---|---|---|---|---|---|---|---|
| 500 | 0.18 ms | 0.01 | 0.06 | 0.004 | 0.81 | **9.39** | 10.5 ms |
| 10,000 | 3.74 | 0.18 | 1.44 | 0.04 | 16.9 | **193.8** | 216 ms |

**Reading, by format** — OCR costs about 25× document parsing, so if your
corpus has images, reading dominates everything else by roughly 60×:

| text | spreadsheet | word | PDF | slides | image |
|---|---|---|---|---|---|
| 22 ms | 23 ms | 26 ms | 27 ms | 166 ms | **634 ms** |

**Extraction runs in parallel** (`--workers`, default `2 × CPUs` capped at
16). Measured on the 34-file corpus above, 10 of them images needing OCR:

| workers | wall clock |
|---|---|
| 1 | 4.31 s |
| 4 | 1.36 s |
| 8 | **1.27 s** (3.4×) |
| 16 | 1.18 s |

The speedup comes from the fact that a worker waiting on Tika holds no lock
and burns no CPU. It flattens out once the Tika server, not the client,
becomes the limit — Tesseract is CPU-bound on the server side.

**The worker count does not change the answer.** Only extraction is
parallel; records are committed in discovery order regardless of which
worker finished first. Running the 34-file corpus at 1 worker and at 16
produced bit-identical stores, all 10 OCR'd images included, and a test
asserts this on every CI run.

**At 100,000 documents:**

| | |
|---|---|
| fingerprint build | 1,046 s (17 min) — see the note below |
| shortlist index build | 11.6 s |
| shortlisting | 0.06 s → **2,041 candidate pairs** from 4,999,950,000 |
| verification | 0.03 s |
| **search total** | **11.72 s** (exhaustive would be 7.4 hours) |

**A caveat on that 1,046 s, because it is easy to misread:** it measures
MinHash construction only, with no Tika and no I/O. It is pure CPU work, so
`--workers` does *not* speed it up — Python's GIL serialises it, and threads
are the right tool only for the extraction phase, which is where the waiting
actually happens. Splitting that CPU work across processes would help and is
not yet implemented; it is tracked as future work. On a real 100k-document
corpus the extraction phase dominates this number anyway, and extraction is
the part that parallelises.

Reproduce any of these: `benchmarks/` contains the three scripts that
produced them, needing no Tika and no input files.

## Documentation

| | |
|---|---|
| [how-it-works.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/how-it-works.md) | every stage with worked, computed examples — **start here** |
| [design-and-spike.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/design-and-spike.md) | the five jobs, stage architecture, every formula derived, storage economics, per-format cleaning strategies, and a 12-item spike plan |
| [configuration.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/configuration.md) | every setting, variable and flag |
| [storage.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/storage.md) | backend contract and how to write one |
| [determinism.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/determinism.md) | what is guaranteed, what is not, measured error rates |
| [architecture.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/architecture.md) | pipeline diagram and module map |

## Known limits

Stated up front rather than discovered later:

- **Short documents are fragile at 0.95.** A 50-word document has an edit
  budget of zero. Lower the threshold or the shingle size.
- **Images match only through their OCR'd text.** Two photographs of the same
  page that OCR differently will not match; there is no perceptual image
  hashing.
- **OCR is not reproducible across environments.** Different Tesseract
  versions, DPI or compression give different text, hence different
  fingerprints. Pin your versions.
- **Groups are transitively linked.** A group can contain two files that are
  not themselves above the threshold, connected through a third. The report
  shows each group's weakest link.
- **0.95 and a 5-word window are literature defaults**, not measurements on
  your data. Measuring them is the highest-value open item in
  [design-and-spike.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/docs/design-and-spike.md).

## Development

```bash
./.venv/bin/pip install -e ".[dev]"
./.venv/bin/python -m pytest      # the whole suite, no Tika required
./.venv/bin/ruff check .
```

The suite stubs the Tika server, so every stage after extraction runs its real
code path with no external service.

Contributions welcome — see [CONTRIBUTING.md](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/CONTRIBUTING.md), which covers
the one rule that matters most (document text must never reach disk) and what
to do when a change alters fingerprints.

## Licence

MIT — see [LICENSE](https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/LICENSE).
