# jarvis_dedup — how it works

Every example in this document was computed by running the code. Nothing here
is illustrative-only.

---

## 1. The problem

You have a folder of documents. Some are the same file copied twice. Some are
the same content saved in a different format — a `.docx` and the `.pdf`
printed from it. Some are an earlier revision with one clause changed. Some are
photographs or scans of a page, where the text only exists as pixels.

You want all of that found. And you want it found **without a database that
contains your documents**, because the documents are the sensitive thing.

That constraint is what shapes the whole design. The system reads text, derives
irreversible fingerprints from it, throws the text away, and does all its
reasoning on the fingerprints.

---

## 2. Three kinds of "duplicate"

"Duplicate" is not one question, it is three, and they need different machinery.

| Tier | Question | Mechanism | Cost |
|---|---|---|---|
| **T0** | Is this literally the same file? | SHA-256 of raw bytes | O(n) |
| **T1** | Do these say the same thing? | HMAC-SHA256 of normalised text | O(n) |
| **T2** | Do these say *almost* the same thing? | Jaccard over word shingles | O(n²) or LSH |

They are genuinely independent. A `.docx` and its `.pdf` share **no bytes at
all** yet produce the **same T1 hash**. Two scans of one page share neither
bytes nor exact text, and only T2 can connect them.

T0 is not redundant with T1: it needs no text extraction, so it still works on
a file that failed to parse, or an image when OCR is unavailable.

---

## 3. Architecture

```
                  ┌───────────────────────────────────────────────┐
                  │  input/        PDF · DOCX · XLSX · PPTX        │
                  │                PNG · JPG · TXT · HTML          │
                  └──────────────────────┬────────────────────────┘
                                         │ bytes
                                         ▼
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ 1 · DISCOVER          pipeline.discover_files()                          │
 │   sorted recursive walk · skip hidden/zero-byte · SHA-256 of raw bytes   │
 │   that SHA-256 doubles as the incremental-scan cache key                 │
 └──────────────────────────────────┬───────────────────────────────────────┘
                     unchanged? ────┴──► reuse stored fingerprint, skip Tika
                                         │ new or changed
                                         ▼
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ 2 · EXTRACT           extract.TikaExtractor — the ONLY text source       │
 │   PUT /rmeta/text ──► Apache Tika Server                                 │
 │        ├─ documents → AutoDetectParser (PDFBox · POI · Html)             │
 │        └─ images    → TesseractOCRParser                                 │
 │   then two fix-ups: drop duplicated title metadata,                      │
 │                     drop embedded-resource markers                       │
 └──────────────────────────────────┬───────────────────────────────────────┘
                                    │ raw text — in memory only
                                    ▼
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ 3 · NORMALISE         normalize.normalize_text()          [v1]           │
 │   NFKC → strip soft-hyphen/zero-width/control → rejoin hyphenated        │
 │   line breaks → casefold → non-alphanumeric ⇒ space → collapse spaces    │
 └──────────────────────────────────┬───────────────────────────────────────┘
                                    │ canonical text
                                    ▼
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ 4 · FINGERPRINT       fingerprint.fingerprint_text()                     │
 │   content_hash = HMAC-SHA256(key, canonical text)           → T1         │
 │   5-word shingles → HMAC-SHA256 → 61-bit keyed hashes       → T2         │
 │   MinHash(128 perms, seed 1) over those hashes              → LSH index  │
 │                                                                          │
 │   ✂  canonical text and shingles are DESTROYED here                      │
 └──────────────────────────────────┬───────────────────────────────────────┘
                                    │ irreversible fingerprints only
                                    ▼
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ 5 · STORE             db/fingerprints.json                               │
 │   file_name · file_sha256 · content_hash · minhash[128] ·                │
 │   shingle_hashes[] · token_count · content_type · ocr_used · status      │
 │   atomic write · sorted keys · HMAC key in db/.secret_key (0600)         │
 └──────────────────────────────────┬───────────────────────────────────────┘
                                    ▼
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ 6 · DEDUP ENGINE      dedup.run_dedup()                                  │
 │   T0  bucket by file_sha256                                      O(n)    │
 │   T1  bucket by content_hash                                     O(n)    │
 │   T2  n < 500  → compare all pairs   (exact, zero recall loss)           │
 │       n ≥ 500  → MinHash LSH 16×8    (recall@0.95 ≈ 1.0000)              │
 │       verify → exact Jaccard ≥ 0.95 → union-find components              │
 └──────────────────────────────────┬───────────────────────────────────────┘
                                    ▼
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ 7 · REPORT            reports/latest.json  +  reports/latest.html        │
 │   per-file verdicts · every pairwise score · near misses · groups        │
 └──────────────────────────────────────────────────────────────────────────┘
```

---

## 4. Stage by stage, with worked examples

Throughout this section the running example is a short invoice in three
variants:

```
A = "Invoice INV-4471.\nTotal: 1,200.00 USD.\nPayment terms net 30 days."
B = "invoice inv 4471   total 1 200 00 usd   payment terms net 30 days"
C = "Invoice INV-4471.\nTotal: 1,200.00 USD.\nPayment terms net 45 days."
```

A and B are the same invoice, differently formatted. C changed one word:
`30` → `45`.

### Stage 1 · Discover

Walk `input/` in **sorted** order (determinism), skip hidden files,
`.DS_Store`, and symlinks. For each file compute SHA-256 of the raw bytes.

That digest does double duty:

* it **is** the T0 fingerprint, and
* it is the **cache key**. If the stored digest matches, the file has not
  changed, so Tika is never called for it again.

```
Formulation_data.xlsx   10,275 bytes   sha256 fd9e46e7...   unchanged → skipped
Notes.txt               26,933 bytes   sha256 13ecc979...   unchanged → skipped
```

Files over `max_file_mb` (default **200 MB**) are recorded with
`status: skipped`. Zero-byte files get `status: empty`.

### Stage 2 · Extract — Apache Tika only

One HTTP call per file: `PUT /rmeta/text`. That endpoint returns the text
**and** the parser metadata in one response, which is how we know which parser
ran and whether OCR was involved.

OCR is not called directly. It is Tika's `TesseractOCRParser`, steered by
request headers:

```
X-Tika-OCRLanguage: eng
X-Tika-OCRTimeoutSeconds: 300
X-Tika-OCRpreserveInterwordSpacing: true
X-Tika-PDFocrStrategy: auto
X-Tika-PDFocrDPI: 300
X-Tika-PDFsortByPosition: true     ← deterministic reading order for PDFs
X-Tika-OCRpageSegMode: <only sent when --ocr-psm is given>
```

`/rmeta` returns a **list**: the container document first, then each embedded
object in document order. We concatenate in that order, which is what makes the
result reproducible.

Two things then get removed, because neither is document text and both differ
between formats:

**Fix-up A — duplicated title metadata.** PowerPoint copies the first slide's
text into `docProps`, and Tika emits that title *and* the slide body. Measured
on a real file:

```
dc:title  (one line)        : 7 tokens, hash 771baa81
slide body (7 lines, 1/line): 7 tokens, hash 771baa81   ← identical tokens
```

Note the shapes differ — the title is one line, the body is one word per line —
so comparing *lines* misses it entirely. The comparison is on the **token
stream**. A title of ≥2 tokens appearing ≥2 times is reduced to one occurrence.
Never below one, so text that exists nowhere else can never be deleted.

Effect on that file: **18 tokens → 10**, zero repeated tokens.

**Fix-up B — embedded-resource markers.** An embedded object with no
extractable text still yields a block containing its own path:

```
/docProps/thumbnail.jpeg
```

That is container plumbing. It is dropped.

Both are recorded in the record's `note` field, so the change is never silent.

### Stage 3 · Normalise

Lossy on purpose. The output is only ever fed to a hash function.

```
NFKC                 ﬁ → fi,  NBSP → space,  full-width → ASCII
strip                soft hyphens, zero-width, control chars
rejoin               "dedu-\nplication" → "deduplication"
casefold             ABC → abc
non-alphanumeric     every run of punctuation/symbols ⇒ one space
collapse whitespace
```

Applied to the example:

```
A → 'invoice inv 4471 total 1 200 00 usd payment terms net 30 days'
B → 'invoice inv 4471 total 1 200 00 usd payment terms net 30 days'   ← identical
C → 'invoice inv 4471 total 1 200 00 usd payment terms net 45 days'
```

**This is the step that makes cross-format matching work.** A and B arrived
with different punctuation, case and whitespace; they leave identical. `\W` is
Unicode-aware, so CJK, Devanagari and Cyrillic survive while punctuation does
not.

### Stage 4 · Fingerprint

Three products, all irreversible.

**4a · `content_hash` — the T1 key**

```
content_hash = HMAC-SHA256(secret_key, canonical_text)

A → e91efca2a4a6c1de06f5d9b2f437ba4b...
B → e91efca2a4a6c1de06f5d9b2f437ba4b...   ← same, as intended
C → 362a2d938d54cfd02c499301be4a5c5e...   ← one word changed, totally different
```

Note the third line: a hash gives you **identical or not**, nothing in between.
That is precisely why T2 exists.

Why HMAC rather than plain SHA-256? With plain hashing, anyone holding the
database could confirm a *guessed* document by hashing it themselves. The key
lives in a separate file, so the database alone proves nothing.

**4b · Shingles — the T2 material**

The document becomes a set of overlapping 5-word windows:

```
tokens (13): invoice inv 4471 total 1 200 00 usd payment terms net 30 days

shingles (9):
   'invoice inv 4471 total 1'
   'inv 4471 total 1 200'
   '4471 total 1 200 00'
   'total 1 200 00 usd'
   '1 200 00 usd payment'
   '200 00 usd payment terms'
   '00 usd payment terms net'
   'usd payment terms net 30'
   'payment terms net 30 days'
```

Each is replaced by a keyed 61-bit hash:

```
shingle_hash('invoice inv 4471 total 1') = 732487265864098912
```

Similarity is the **Jaccard index** of those hash sets:
`|A ∩ B| / |A ∪ B|`.

A **set**, not a list — so a document that repeats a paragraph has the same
shingles as one that states it once. This is why the pptx title duplication
hurt T1 badly but T2 only mildly.

**4c · MinHash — the LSH index**

For each of 128 hash permutations `h_i(x) = (a_i·x + b_i) mod (2⁶¹−1)`, keep
the minimum over the document's shingle hashes. The coefficients come from
`random.Random(seed=1)`, so they are identical on every machine.

The useful property: `P(sig_A[i] == sig_B[i]) = Jaccard(A, B)`. So the fraction
of matching positions estimates similarity — from a fixed 128-integer vector,
regardless of whether the document is 10 words or 10 million.

That fixed size is what makes the LSH index possible.

### Stage 5 · Store

```json
{
  "file_name": "Notes.txt",
  "path": "Notes.txt",
  "size_bytes": 26933,
  "file_sha256": "13ecc979b233fb5f...",
  "content_hash": "7daa6476bd757c5d...",
  "minhash": [393670067675454, 270454943681882, ...],   // 128 integers
  "shingle_hashes": [577386751420668, ...],             // 3480 integers
  "token_count": 3690,
  "shingle_count": 3480,
  "content_type": "text/plain; charset=UTF-8",
  "parsers": ["DefaultParser", "TextAndCSVParser"],
  "ocr_used": false,
  "status": "ok",
  "note": null
}
```

No text. Writes are atomic (temp file + `os.replace`) and keys are sorted, so
the file is diff-friendly and an interrupted run cannot corrupt it.

`shingle_count` is the count of **distinct** shingles — repeated windows
collapse, because Jaccard is defined over sets.

### Stage 6 · The dedup engine

**T0 and T1** are dictionary buckets. Group every record by `file_sha256`;
group every record by `content_hash`; any bucket with more than one member is a
duplicate group. Linear time.

T0 runs over **every** record, including files whose text extraction failed —
byte equality needs no text.

**T2** is the interesting one.

*Candidate generation.* Below 500 documents, every pair is compared directly.
At that size n²/2 is trivial and it removes LSH recall loss entirely. Your
34-file corpus produces 561 pairs — nothing.

Above 500, MinHash LSH: signatures are cut into 16 bands of 8 rows, and two
files are candidates if any band matches exactly. Collision probability is
`1 − (1 − s⁸)¹⁶`:

```
s = 0.95  →  P(candidate) ≈ 1.0000     a true duplicate is essentially never missed
s = 0.80  →  P(candidate) ≈ 0.947
s = 0.30  →  P(candidate) = 0.0010     unrelated pairs are pruned
```

The textbook "optimal" split for these parameters is 4×32, which recalls only
**58%** of true 0.95 pairs. That is unacceptable when a miss costs more than a
wasted comparison, so band selection here is recall-first: the fewest
candidates among splits that still clear 99.5% recall.

*Verification.* Every candidate is scored. By default this is the **exact**
Jaccard over stored shingle hashes, not a MinHash estimate. Measured over 200
trials at 128 permutations, the estimate has mean error 0.0092 and misjudges
about **1 pair in 200** at a 0.95 cutoff. `--approx` opts into that in exchange
for a ~9× smaller database.

*Grouping.* Surviving pairs are merged with union-find into connected
components (single linkage). If sim(A,B)=0.96 and sim(B,C)=0.96 but
sim(A,C)=0.91, all three land in one group — so **a group's minimum can be
below your threshold**. The report prints `min_similarity` and every
contributing pair so this is visible rather than hidden.

**Worked example — A vs C** (one word changed, `30` → `45`):

```
|A| = 9 shingles      |C| = 9 shingles
shared = 7            union = 11

exact Jaccard = 7/11 = 0.6364
minhash estimate     = 0.5703
verdict at 0.95      = NOT a duplicate
```

One word out of thirteen cost **36%** of the similarity.

### Stage 7 · Report

Two files per run:

* `reports/latest.json` — groups, per-file verdicts, every pairwise score
* `reports/latest.html` — self-contained interactive report, no CDN

The HTML has a sortable file table, the three group listings, a **near misses**
table of pairs scoring *below* threshold, and a click-through modal per file
with all hashes, every pairwise score, and the extracted text if captured.

---

## 5. The single most important thing to understand

**Shingling amplifies every difference by `k`.**

One changed word sits inside 5 different 5-word windows, so it invalidates 5
shingles on each side. Approximately:

```
Jaccard ≈ (S − k·e) / (S + k·e)      S = shingle count, e = word-level edits
```

The consequence is that **the same edit means completely different things on
documents of different lengths**. Both of these are one changed word:

| document | tokens | shingles | Jaccard after 1 word change | verdict at 0.95 |
|---|---|---|---|---|
| short invoice | 13 | 9 | **0.6364** | not a duplicate |
| long contract | 600 | 497 | **0.9801** | duplicate |

Both measured. This is not a flaw to be fixed — it is what Jaccard means — but
it determines whether 0.95 is a sane threshold for *your* corpus:

* Documents **under ~200 tokens** are fragile. One OCR slip or one extra
  heading drops them out of their group.
* Documents **over ~1000 tokens** are robust. A 5000-token document tolerates
  roughly 25 word-level errors.

Levers: `--threshold 0.85` (looser) and `--shingle-size 3` (amplify by 3
instead of 5).

---

## 6. Privacy model

```
plaintext lives here ──────────────┐        ┌────────── only hashes here
                                   ▼        ▼
input/ ──► Tika Server ──► python process ──┼──► db/fingerprints.json
(on disk)  (RAM, HTTP)     (RAM only)       ├──► reports/*.json
                                            └──► logs/*.log
```

Text exists only as a local variable inside `pipeline._fingerprint_file` and is
discarded once the hashes are computed. A test greps the real database file for
sample document content on every run.

**The opt-in exception.** `--with-text` writes `db/extracted_text.json` (mode
0600) in cleartext and embeds that text in the HTML report, so the modal can
show you what was extracted. `fingerprints.json` stays text-free either way —
so the fingerprint database remains safe to hand over; the text store and the
HTML do not. The HTML banner is red when text is embedded, blue when it is not.
`jarvis-dedup purge-text` deletes the store, but HTML already written keeps its
copy.

Each stored text entry is bound to the `file_sha256` it came from. At report
time entries are reconciled against the current database, and anything that
cannot be proven current is **withheld and logged**, rather than shown as if it
were fresh.

**Honest caveats.** `token_count` and `size_bytes` are metadata leaks — they
reveal document length. The keyed shingle hashes are not invertible, but
someone holding *both* the database and the key could confirm guessed 5-word
phrases. Losing the key makes an existing database unusable — by design, the
store refuses to load it rather than silently mis-grouping.

---

## 7. Guard rails

Several classes of silent wrongness are made loud instead.

| Guard | Prevents |
|---|---|
| `normalizer_version` | comparing fingerprints made under different text rules |
| `fingerprint_version` | comparing fingerprints made with different hash math |
| `extractor_version` (v3) | comparing fingerprints made before an extraction fix |
| `tika_settings_id` | **scanning** into a DB built under different OCR settings |
| `key_id` | comparing HMACs made with a different key |
| `schema_version` | reading a database written by a different layout |

The first five are stored in the database. A mismatch refuses the operation and
tells you to `--rebuild`.

`tika_settings_id` is checked only on **scan**, not on report — reporting
re-reads existing fingerprints and never extracts, so OCR settings are
irrelevant to it.

Determinism is protected deliberately: `hash()` is never used (Python
randomises it per process), no set or dict iteration order ever reaches an
output, and the MinHash permutations come from an explicitly seeded RNG.

---

## 8. Measured results on a real corpus

A 34-file corpus of mixed formats - plain text, Word, Excel, PowerPoint, PDF
and images - in which the same content appears in several formats, some files
are exact copies, and some are slight revisions. Apache Tika 3.0.0, Tesseract
5.5.3, threshold 0.95, exact Jaccard, all 561 pairs compared directly.

```
files fingerprinted : 34 / 34      (10 via OCR, 0 with no text)
T0 byte-identical   :  5 groups
T1 content-identical:  9 groups
T2 near-duplicate   :  3 groups
files in duplicate groups: 28 of 34
```

What each tier caught that the others did not:

* **T0 only** - before OCR was available, two identical images matched here
  and nowhere else, because no text could be extracted from either.
* **T1** - the same document stored as `.docx`, `.pdf` and `.txt`, which share
  no bytes at all; and two images that matched on their **OCR'd text**.
* **T2** - families where the spreadsheet and slide renderings of a document
  differ slightly from the word-processor one.

Two findings from this corpus shaped the code, and both are described earlier
in this document: a PowerPoint file whose slide text was duplicated by title
metadata (section 4, stage 2), and two low-resolution screenshots that OCR
read differently (section 5).

## 9. Operating it

```bash
# start Tika (auto-falls back to the cached JAR when Docker is absent)
./scripts/start_tika.sh -d

# scan + report
./.venv/bin/jarvis-dedup run

# useful variants
jarvis-dedup run --threshold 0.85     # looser, for OCR-heavy corpora
jarvis-dedup run --shingle-size 3     # more tolerant of word-level errors
jarvis-dedup run --ocr-psm 11         # sparse-text OCR, for screenshots
jarvis-dedup run --with-text          # store text so the HTML modal works
jarvis-dedup run --rebuild            # ignore cached fingerprints
jarvis-dedup purge-text               # delete the plaintext store
jarvis-dedup doctor                   # check Tika, OCR, paths
./scripts/start_tika.sh stop
```

`report` works offline — it never contacts Tika.

---

## 10. Open questions and decisions for adopters

These are deliberate choices made with incomplete information, or limits that
depend on how the tool is used. Each one changes behaviour, and each is worth
settling before relying on this in production.

### 10.1 Is 0.95 the right threshold for your corpus?

Corpora of very short documents are a poor fit — a 7-token record is not unusual.
At that length the 0.95 threshold is close to meaningless: 3 extra words out of
7 scores 50%, and no shingle size rescues it (I measured 1-word through 5-word
windows: 77.78% → 71.43% on a measured pair of low-resolution screenshots).

**To settle it:** is the real target long business documents, where 0.95 works
well, or short ID-bearing records, where it does not? If the latter, this may
need a different similarity measure entirely (see 10.7).

### 10.2 What should happen to a detected duplicate?

Right now the tool **only reports**. It never moves or deletes anything. T0
(byte-identical) is the only tier I would act on automatically.

**To settle it:** should there be a `--quarantine` or `--delete` mode, and if
so, which tiers may it act on, and which file in a group is the keeper?

### 10.3 Is the single-linkage grouping semantics what you want?

A group can contain two files that are *not* 95% similar to each other, if a
third file bridges them. This is standard for dedup clustering, but it means
"everything in this group is ≥95% similar to everything else" is **not** a
guarantee the report makes.

**To settle it:** is transitive clustering correct for your use, or do you need
strict cliques (every pair above threshold)?

### 10.4 OCR page-segmentation mode is a per-corpus choice

Measured on a mixed corpus:

| config | screenshot pair | `slides_with_image.pptx` | files grouped |
|---|---|---|---|
| psm auto (current default) | 27.78% | 100% | 28 |
| psm 11 (sparse text) | 71.43% | 88.68% | 27 |

Sparse mode fixes loose screenshots and degrades images embedded in documents.
There is no setting that wins on both.

**To settle it:** will the production corpus be mostly screenshots/photos, or
mostly documents with embedded images? If it is genuinely mixed, the honest
answer may be to run OCR twice per image and keep the better result — which
doubles OCR cost and needs your sign-off.

### 10.5 Retention policy for `--with-text` and the HTML report

If the corpus contains sensitive documents, note that `--with-text` writes
their extracted text to `db/extracted_text.json` and embeds it in
`reports/*.html`, both in cleartext on local disk.

**To settle it:** should the text store exist at all in production, or is it a
debug-only facility? Should HTML reports auto-expire or be written text-free by
default with text available only via a separate explicit command?

### 10.6 HMAC key lifecycle

The key in `db/.secret_key` is generated on first run. Lose it and the existing
database is unusable (deliberately — it refuses to load rather than mis-group).
Rotate it and everything must be re-scanned.

**To settle it:** where should this key live in production — a secrets manager,
an env var (`JARVIS_DEDUP_KEY` is already supported), or per-tenant keys? Is
there a rotation requirement? If multiple machines must share a database, they
must share the key.

### 10.7 Images are matched only through their OCR'd text

There is no perceptual image hashing. Two photographs of the same page that
OCR differently will not match, no matter how visually similar they are. Your
screenshot pair caps at ~78% for exactly this reason — OCR garbles the window
title bar differently in each.

**To settle it:** should a fourth tier be added — pHash/dHash over the rendered
image — to catch visually identical images that OCR disagrees on? This is a
real gap, not a tuning problem.

### 10.8 Scale: when does the JSON database stop being appropriate?

It is a single JSON file, loaded fully into memory, rewritten atomically on
every save. With `store_shingle_hashes` on (the default), your 34 files produce
~300 KB; `--approx` gives 33 KB.

Rough projection: 10,000 documents ≈ 90 MB with exact scoring, ≈ 10 MB with
`--approx`. Above that, load/save time and memory start to matter, and SQLite
with an LSH index table becomes the right structure.

**To settle it:** what is the expected corpus size? If it is tens of thousands
or more, the storage layer should be changed before, not after.

### 10.9 Normalisation is lossy — is that always acceptable?

`"Total: 1,200"` and `"total 1 200"` normalise identically and are reported as
**exact** duplicates. For most document-comparison purposes that is correct.
But it means two documents differing only in punctuation are indistinguishable
to this system.

**To settle it:** is there any case where punctuation or case is semantically
load-bearing for you (code, identifiers with meaningful separators, legal
citations)? If so `normalize_text` needs to change and `NORMALIZER_VERSION`
must be bumped.

### 10.10 Version pinning in production

Results are reproducible given the same Tika and Tesseract versions. They are
**not** guaranteed across upgrades — a PDFBox or Tesseract model change alters
extracted text, which alters fingerprints.

**To settle it:** can Tika 3.0.0 and Tesseract 5.5.3 be pinned (ideally via the
Docker image) and upgraded only deliberately with a full `--rebuild`? If
versions drift freely, cross-run comparisons become unreliable.

### 10.11 Unverified in this environment

* **Docker path of `start_tika.sh`** — Docker is not installed on this machine,
  so only the JAR path has been exercised end to end.
* **Languages other than English** — `--ocr-language` is wired through but only
  `eng` has been tested. Non-Latin scripts survive normalisation (verified with
  CJK), but no non-English OCR has been run.
* **Files above 200 MB** — the skip path is tested, but no large file has
  actually been pushed through Tika.
* **Encrypted or password-protected documents** — not tested. Tika will fail to
  parse them; they should land as `status: error`, but that path has not been
  exercised against a real encrypted file.
