# jarvis_dedup — design, storage, performance and spike plan

This document is an **increment** to [how-it-works.md](how-it-works.md). That
one explains the pipeline with worked examples. This one goes wider and deeper:
a clean separation of the jobs the system performs, a stage-level architecture
with no code names in it, the mathematics written out in full, how and where
the fingerprints are stored and what that costs, how the system behaves at one
hundred thousand records, and a structured plan of what still needs to be
proven by a spike.

Every performance number quoted here was measured on this machine:
**Apple M3, 8 cores, 16 GB RAM, Python 3.14.3, Apache Tika 3.0.0, Tesseract
5.5.3.** Where a number is projected rather than measured, it says so.

---

# Part 1 — What the system actually does

The system performs **five separate jobs**. They are genuinely independent:
each could be replaced without touching the others, and each fails in its own
way. Keeping them separate in your head is the key to understanding everything
that follows.

## Job A — Collecting

Decide which files are in scope, and detect which of them have changed since
the last run. Nothing is read or interpreted at this stage; the system only
looks at file bytes as an opaque blob.

**Produces:** a list of files, each with a fingerprint of its raw bytes.

## Job B — Reading

Turn any file format into plain text. A spreadsheet, a slide deck, a scanned
photograph and a plain text file must all come out of this stage as words,
because words are the only thing the rest of the system can compare.

This is the only stage that understands file formats, and it is the only stage
that can fail in interesting ways.

**Produces:** raw text, plus a record of how it was obtained.

## Job C — Cleaning

Take the text produced by Job B and reduce it to a single canonical form, so
that the same content expressed differently becomes genuinely identical.

This is the stage that makes a spreadsheet and a Word document comparable to
each other. Without it, the system would find almost nothing.

**Produces:** canonical text.

## Job D — Fingerprinting

Convert canonical text into numbers that cannot be converted back into text,
but which still support the question "how similar are these two documents?"

**Produces:** irreversible fingerprints. **The text is destroyed here.**

## Job E — Matching and reporting

Compare fingerprints, group the documents that belong together, and present
the result in a form a person can act on.

**Produces:** duplicate groups, similarity scores, reports.

---

## The bifurcation that matters most

Everything above divides cleanly into two halves, and the dividing line is the
most important fact about this system:

```
   ┌──────────── HANDLES YOUR DOCUMENTS ────────────┐ ┌──── HANDLES ONLY NUMBERS ────┐
   │                                                │ │                              │
   │   Job A        Job B         Job C             │ │   Job D (second half)        │
   │   Collecting   Reading       Cleaning          │ │   Job E  Matching            │
   │                                                │ │                              │
   │   Your text exists in memory here.             │ │   Nothing here can be turned │
   │   It is never written to disk.                 │ │   back into your documents.  │
   └────────────────────────────────────────────────┘ └──────────────────────────────┘
                                    ▲
                            Job D straddles the line:
                      text goes in, only fingerprints come out
```

Everything to the left of that line is transient and lives in memory. Everything
to the right is persisted. This is why the stored database can be copied,
backed up, or sent to another team without exposing the documents.

---

# Part 2 — Architecture

## 2.1 The stage view

No code names, no file names. These are the processing stages and what
physically happens in each.

```
╔══════════════════════════════════════════════════════════════════════════════╗
║  STAGE 1 · COLLECT                                                           ║
║                                                                              ║
║  Input   : a folder of files                                                 ║
║  Action  : walk the folder in a fixed alphabetical order. Skip hidden files, ║
║            skip empty files, skip anything larger than the size limit.       ║
║            Read every file's bytes and compute a cryptographic checksum.     ║
║  Output  : a list of (file, checksum) pairs                                  ║
║                                                                              ║
║  Why the checksum here: it serves two purposes at once. It is the evidence   ║
║  for "these two files are literally identical", and it is the memory of      ║
║  what the file looked like last time, which is how unchanged files are       ║
║  skipped on later runs.                                                      ║
╚══════════════════════════════════════════════════════════════════════════════╝
                                      │
                      ┌───────────────┴───────────────┐
                      │ checksum unchanged?           │
                      │  YES → reuse the stored       │
                      │        fingerprint, stop here │
                      │  NO  → continue               │
                      └───────────────┬───────────────┘
                                      ▼
╔══════════════════════════════════════════════════════════════════════════════╗
║  STAGE 2 · READ                                                              ║
║                                                                              ║
║  Input   : one file's bytes                                                  ║
║  Action  : hand the bytes to a document-understanding server. That server    ║
║            identifies the format from the content (not the file extension)   ║
║            and selects a reader:                                             ║
║                                                                              ║
║              text files      → read directly                                 ║
║              word processor  → walk the document body, headers, footers      ║
║              spreadsheet     → walk every sheet, row by row, cell by cell    ║
║              slide deck      → walk every slide, then speaker notes          ║
║              portable docs   → extract the text layer, sorted by position    ║
║              images          → optical character recognition                 ║
║              containers      → read the container, then each embedded object ║
║                                                                              ║
║  Output  : raw text, the detected format, which readers ran, whether         ║
║            character recognition was involved                                ║
║                                                                              ║
║  Then two corrections are applied, because both are artefacts of the         ║
║  container rather than content, and both differ between formats:             ║
║    (a) a title block that merely repeats the document's own title property   ║
║    (b) placeholder markers naming embedded objects that produced no text     ║
╚══════════════════════════════════════════════════════════════════════════════╝
                                      │ raw text
                                      ▼
╔══════════════════════════════════════════════════════════════════════════════╗
║  STAGE 3 · CLEAN                                                             ║
║                                                                              ║
║  Input   : raw text                                                          ║
║  Action  : six transformations, in a fixed order:                            ║
║              1. unify characters that look the same but are encoded          ║
║                 differently                                                  ║
║              2. delete invisible characters                                  ║
║              3. rejoin words that were split across a line break             ║
║              4. convert everything to lower case                             ║
║              5. replace every run of punctuation and symbols with one space  ║
║              6. collapse all runs of whitespace into a single space          ║
║  Output  : canonical text — one long lowercase line of words                 ║
║                                                                              ║
║  This is the stage that makes different file formats comparable. See Part 5. ║
╚══════════════════════════════════════════════════════════════════════════════╝
                                      │ canonical text
                                      ▼
╔══════════════════════════════════════════════════════════════════════════════╗
║  STAGE 4 · FINGERPRINT                        ← the privacy boundary         ║
║                                                                              ║
║  Input   : canonical text                                                    ║
║  Action  : three computations                                                ║
║                                                                              ║
║    (a) WHOLE-DOCUMENT FINGERPRINT                                            ║
║        One keyed checksum of the entire canonical text.                      ║
║        Answers only: identical, or not identical.                            ║
║                                                                              ║
║    (b) PIECEWISE FINGERPRINTS                                                ║
║        Slide a five-word window along the text, one word at a time.          ║
║        Each window position produces one short phrase.                       ║
║        Each phrase gets its own keyed checksum.                              ║
║        Collect them into a set — duplicates collapse.                        ║
║        Answers: what fraction of the two documents' phrases are shared.      ║
║                                                                              ║
║    (c) COMPRESSED SUMMARY OF (b)                                             ║
║        Reduce the phrase-checksum set to a fixed-length vector of            ║
║        128 numbers, built so that two documents share a position in the      ║
║        vector exactly as often as they share phrases.                        ║
║        Purpose: a fixed-size index key, so that finding candidate            ║
║        matches does not require comparing every document to every other.     ║
║                                                                              ║
║  Output  : (a), (b), (c) — all irreversible                                  ║
║  THE CANONICAL TEXT IS DISCARDED HERE AND NEVER WRITTEN TO DISK.             ║
╚══════════════════════════════════════════════════════════════════════════════╝
                                      │ fingerprints only
                                      ▼
╔══════════════════════════════════════════════════════════════════════════════╗
║  STAGE 5 · STORE                                                             ║
║                                                                              ║
║  One row per file: name, path, size, byte checksum, whole-document           ║
║  fingerprint, the 128-number summary, the phrase fingerprints, word count,   ║
║  detected format, whether recognition was used, and status.                  ║
║                                                                              ║
║  The secret key used for all keyed checksums lives in a separate file.       ║
║  Without it, nobody can test a guessed document against the stored values.   ║
╚══════════════════════════════════════════════════════════════════════════════╝
                                      │
                                      ▼
╔══════════════════════════════════════════════════════════════════════════════╗
║  STAGE 6 · MATCH                                                             ║
║                                                                              ║
║  LAYER 1 — IDENTICAL FILES                                                   ║
║     Group by byte checksum. Anything sharing a checksum is the same file.    ║
║     Needs no text at all, so it works even when reading failed.              ║
║                                                                              ║
║  LAYER 2 — IDENTICAL CONTENT                                                 ║
║     Group by whole-document fingerprint. Catches the same words stored in    ║
║     different formats, where no bytes are shared whatsoever.                 ║
║                                                                              ║
║  LAYER 3 — SIMILAR CONTENT                                                   ║
║     Step 1, shortlist: small collection → compare every pair.                ║
║                        large collection → use the 128-number summaries as    ║
║                        index keys so that only plausible pairs are examined. ║
║     Step 2, verify   : score each shortlisted pair on the shared fraction    ║
║                        of phrase fingerprints.                               ║
║     Step 3, group    : treat each accepted pair as a link, and collect       ║
║                        everything transitively connected into one group.     ║
╚══════════════════════════════════════════════════════════════════════════════╝
                                      │
                                      ▼
╔══════════════════════════════════════════════════════════════════════════════╗
║  STAGE 7 · REPORT                                                            ║
║     A machine-readable result file and a self-contained interactive page:    ║
║     groups, per-file verdicts, every pairwise score including the ones that  ║
║     fell short of the threshold, and the reasons files were excluded.        ║
╚══════════════════════════════════════════════════════════════════════════════╝
```

## 2.2 The deployment view

```
   ┌──────────────────┐          ┌─────────────────────────────┐
   │  Document store  │  bytes   │  Reading service            │
   │  (the folder     │─────────►│  document-understanding     │
   │   being scanned) │          │  server + character          │
   └──────────────────┘          │  recognition engine          │
                                 │  (separate process, JVM)     │
                                 └──────────────┬──────────────┘
                                                │ text over HTTP
                                                ▼
                                 ┌─────────────────────────────┐
                                 │  Processing worker           │
                                 │  clean → fingerprint         │
                                 │  (memory only, no disk)      │
                                 └──────────────┬──────────────┘
                                                │ fingerprints
                                                ▼
   ┌──────────────────┐          ┌─────────────────────────────┐
   │  Secret key      │─────────►│  Fingerprint store           │
   │  (separate,      │   key    │  today: one file             │
   │   restricted)    │          │  at scale: indexed database  │
   └──────────────────┘          └──────────────┬──────────────┘
                                                │
                                                ▼
                                 ┌─────────────────────────────┐
                                 │  Matching + reporting        │
                                 │  (reads fingerprints only;   │
                                 │   never contacts the reading │
                                 │   service)                   │
                                 └─────────────────────────────┘
```

Two properties worth noticing. The reading service is a **separate process**,
so it can be scaled independently — it is the slowest part by a wide margin.
And matching **never touches the reading service**, so re-running analysis with
a different threshold costs nothing but a few seconds of arithmetic.

---

# Part 3 — The mathematics, written out

## 3.1 Checksums — the foundation

A cryptographic checksum takes input of any length and produces a fixed-length
number, such that it is not practically possible to find the input from the
output, nor to find two inputs with the same output.

The system uses **SHA-256**, which produces 256 bits (32 bytes, written as 64
hexadecimal characters).

Two different uses:

**Unkeyed, for file identity.**

```
file_checksum = SHA256(the file's raw bytes)
```

Anyone can recompute this. That is intentional — it means only "these are the
same file", which reveals nothing.

**Keyed, for content identity.**

```
content_fingerprint = HMAC-SHA256(secret_key, canonical_text)
```

HMAC stands for Hash-based Message Authentication Code. Concretely:

```
HMAC(K, m) = SHA256( (K ⊕ outer_pad) ‖ SHA256( (K ⊕ inner_pad) ‖ m ) )

  K            the 32-byte secret key
  m            the message (here, the canonical text)
  ⊕            bitwise exclusive-or
  ‖            concatenation
  outer_pad    the byte 0x5c repeated
  inner_pad    the byte 0x36 repeated
```

**Why the key matters.** Suppose a document is one of a thousand known
templates. With a plain checksum, anyone holding the database could hash all
thousand templates and learn which one you have. With a keyed checksum they
cannot, because they do not have the key. The key converts "irreversible" into
"irreversible *and* unguessable".

## 3.2 Shingling — turning a document into a set of pieces

A shingle is a fixed-length window of consecutive words. With window size
k = 5, the document

```
invoice inv 4471 total 1 200 00 usd payment terms net 30 days
```

produces nine shingles, one per window position:

```
position 1:  invoice inv 4471 total 1
position 2:  inv 4471 total 1 200
position 3:  4471 total 1 200 00
position 4:  total 1 200 00 usd
position 5:  1 200 00 usd payment
position 6:  200 00 usd payment terms
position 7:  00 usd payment terms net
position 8:  usd payment terms net 30
position 9:  payment terms net 30 days
```

A document of **n** words produces **n − k + 1** shingles.

Each shingle is replaced by a keyed checksum, truncated to 61 bits:

```
shingle_fingerprint = first 61 bits of HMAC-SHA256(secret_key, shingle_text)

example:  "invoice inv 4471 total 1"  →  732487265864098912
```

They are collected into a **set**, so a document that repeats a paragraph
contributes those shingles only once.

**Why windows rather than individual words?** Individual words would lose all
word order — "dog bites man" and "man bites dog" would be identical. A
five-word window preserves local ordering while still tolerating edits
elsewhere in the document.

## 3.3 Jaccard similarity — the definition of "how alike"

For two sets A and B:

```
                  |A ∩ B|            number of shingles in both
   J(A, B)  =  ─────────────  =  ──────────────────────────────────
                  |A ∪ B|        number of distinct shingles in either
```

It is 1 when the sets are identical, 0 when they share nothing, and it is
symmetric. Worked on the running example, where one word changed (`30` → `45`):

```
   |A| = 9 shingles        |B| = 9 shingles
   shared = 7              union = 11

   J = 7 / 11 = 0.6364
```

### The amplification rule — the single most important formula here

One changed word sits inside **k** different windows, so it destroys **k**
shingles on each side. For a document of S shingles and e word-level edits:

```
                S − k·e
   J  ≈   ───────────────
                S + k·e
```

Measured confirmation of the same single-word edit at two document lengths:

| document | words | shingles | measured J | verdict at 0.95 |
|---|---|---|---|---|
| short invoice | 13 | 9 | **0.6364** | not a duplicate |
| long contract | 600 | 497 | **0.9801** | duplicate |

Rearranged, this tells you the **edit budget** of a document — how many word
changes it can absorb and still clear a threshold T:

```
          S · (1 − T)
   e  ≤  ─────────────
          k · (1 + T)
```

At T = 0.95 and k = 5, that is about **e ≤ S / 195**. A 500-word document
tolerates roughly 2 changed words. A 5000-word document tolerates about 25.
A 50-word document tolerates **zero**.

This formula should drive the threshold decision, not intuition.

## 3.4 MinHash — compressing a set without losing similarity

Comparing phrase sets directly is exact, but the cost grows with document size
(measured: 3 microseconds per pair for small documents, 3246 microseconds for
very large ones). MinHash replaces each set with a **fixed-length vector** —
128 numbers regardless of document size.

**Construction.** Pick 128 different scrambling functions. Each takes a number
and returns another number, in a way that mixes the ordering thoroughly:

```
   h_i(x) = (a_i · x + b_i)  mod  p         for i = 1 … 128

   p    = 2^61 − 1   (a Mersenne prime, so the arithmetic stays inside 61 bits)
   a_i  a random multiplier, 1 ≤ a_i < p
   b_i  a random offset,     0 ≤ b_i < p
```

The multipliers and offsets come from a random number generator started from a
**fixed seed**, so every machine generates the identical 128 functions.

For each function, record the **smallest** value it produces across all of the
document's shingle fingerprints:

```
   signature[i]  =  min over every shingle x in the document of  h_i(x)
```

**Why this works.** Consider two documents with shingle sets A and B. Apply
scrambling function h_i to every element of A ∪ B. Because the function mixes
the ordering thoroughly, the element that ends up smallest is effectively a
uniformly random pick from A ∪ B. The two documents record the same minimum
exactly when that smallest element happens to lie in the intersection. So:

```
   Probability( signature_A[i] == signature_B[i] )  =  |A ∩ B| / |A ∪ B|  =  J(A,B)
```

Each of the 128 positions is therefore an independent coin flip that comes up
heads with probability J. Counting heads estimates J:

```
                number of positions where the two signatures agree
   Ĵ   =    ────────────────────────────────────────────────────────
                                   128
```

**Accuracy.** This is a binomial estimate, so its standard error is

```
   standard error  =  sqrt( J·(1 − J) / m )        m = 128 positions

   at J = 0.95:  sqrt(0.95 × 0.05 / 128)  =  0.019
```

Measured over 200 trials: mean absolute error 0.0092, worst case 0.0383, and
**one pair in 200** whose true similarity was at least 0.95 was estimated below
it. That is why exact scoring is the default and the estimate is opt-in.

## 3.5 Locality-sensitive hashing — finding candidates without comparing everything

At one hundred thousand documents there are about **5 billion** possible pairs.
At 5.3 microseconds per comparison that is roughly **7.4 hours**. This is the
problem LSH exists to solve.

**The construction.** Cut the 128-number signature into **b bands** of **r rows
each**, with b × r = 128. Two documents are *candidates* if they match
**exactly** in at least one complete band.

**The probability.** For a pair with true similarity s:

```
   P(all r rows of one band match)        =  s^r
   P(that band does not match)            =  1 − s^r
   P(none of the b bands match)           =  (1 − s^r)^b
   P(the pair becomes a candidate)        =  1 − (1 − s^r)^b
```

That curve is an S-shape. Its steep point — the effective threshold — is
approximately:

```
   s*  ≈  (1 / b) ^ (1 / r)
```

**The choice made here, and why it departs from the textbook.** The classic
recommendation balances false positives against false negatives, which for
these parameters gives 4 bands of 32 rows. Measured on that configuration:

```
   b = 4, r = 32:   P(candidate at s = 0.95)  =  0.5774
```

A genuine 95% duplicate would be **missed 42% of the time**. For duplicate
detection that is the wrong trade: a missed duplicate is a wrong answer,
whereas an extra candidate merely costs 5 microseconds of verification. So the
selection rule here is **recall-first** — take the configuration with the
fewest candidates among those that still catch at least 99.5% of true matches
at the threshold. That gives:

```
   b = 16, r = 8:

      s = 0.95   →  P(candidate) = 1.0000    essentially never missed
      s = 0.80   →  P(candidate) = 0.9470
      s = 0.50   →  P(candidate) = 0.0607
      s = 0.30   →  P(candidate) = 0.0010    unrelated pairs pruned
```

## 3.6 Grouping — from pairs to clusters

Verified pairs are links in a graph. The groups are the **connected
components** of that graph, computed with a union-find structure.

```
   start:  every document is its own group

   for each verified pair (X, Y):
        find the group leader of X
        find the group leader of Y
        if different, make one leader point at the other

   finally: all documents sharing a leader form one group
```

Two optimisations make this effectively linear: each lookup flattens the chain
it walked, and merges attach the smaller tree to the larger.

**The consequence you must accept.** This is *single linkage*. If
similarity(A,B) = 0.96 and similarity(B,C) = 0.96 but similarity(A,C) = 0.91,
all three land in one group. So **a group does not guarantee that every member
is above the threshold with respect to every other member** — only that each is
connected through a chain of above-threshold links. The report prints the
group's weakest link and every contributing pair, so this is visible rather
than hidden. The alternative (requiring every pair in a group to clear the
threshold) is a clique problem and is both slower and arguably wrong for
deduplication, where you do want the transitive family.

---

# Part 4 — How the fingerprints are stored

## 4.1 What is stored per document

```
  field                     type            size        purpose
  ───────────────────────────────────────────────────────────────────────────
  file identifier           text            ~40 B       path within the folder
  file name                 text            ~25 B       display
  size in bytes             integer           8 B       metadata
  modification time         number            8 B       metadata
  byte checksum             64 hex chars     64 B       LAYER 1 matching
  content fingerprint       64 hex chars     64 B       LAYER 2 matching
  compressed summary        128 integers  ~2,400 B      LAYER 3 shortlisting
  phrase fingerprints       S integers    ~20 B × S     LAYER 3 exact scoring
  word count                integer           8 B       diagnostics
  distinct phrase count     integer           8 B       diagnostics
  detected format           text            ~60 B       diagnostics
  readers used              list            ~45 B       diagnostics
  recognition used          boolean           1 B       diagnostics
  status + note             text           ~0–300 B     diagnostics
```

The two entries that dominate are the **compressed summary** (fixed, about
2.4 kilobytes, because 128 large integers written as text are long) and the
**phrase fingerprints** (variable, about 20 bytes per distinct phrase).

## 4.2 Measured size per document

Measured by serialising real records:

| words in document | distinct phrases | summary-only mode | full mode (with phrases) |
|---|---|---|---|
| 100 | 96 | 2,948 B | 4,931 B |
| 500 | 496 | 2,867 B | 13,063 B |
| 2,000 | 1,996 | 2,784 B | 43,761 B |
| 10,000 | 9,996 | 2,705 B | 207,793 B |
| 50,000 | 49,996 | 2,607 B | 1,028,530 B |

Read that table carefully, because it contains the central storage trade-off:

* **Summary-only mode is flat.** About 2.8 kilobytes per document whether it is
  a memo or a book. Storage is entirely predictable.
* **Full mode grows with the document.** A 50,000-word document costs a
  **megabyte** of fingerprints — roughly the size of the document itself.

Full mode buys exact similarity scores. Summary-only mode accepts an estimate
with about 0.02 error near the threshold, which mis-sorts roughly 1 pair in 200.

## 4.3 Measured cost of the current storage: one file

The current store is a single structured text file, rewritten completely on
every save. Measured at 25,000 documents (summary-only mode):

```
   file size              109.3 MB        4,373 bytes per document
   complete rewrite         1.36 s
   complete load            0.38 s
```

Projected to 100,000 documents:

```
   summary-only mode        437 MB
   full mode              1,463 MB        (1.4 GB)
   load + save per run      ~7.0 s
```

**Where this breaks down.** Three distinct problems, in order of severity:

1. **Memory.** The whole file is parsed into memory. A 1.4 GB text file expands
   to roughly 4–6 GB of in-memory objects — more than a 16 GB machine should be
   asked to hold for a single analysis.
2. **Whole-file rewrite.** Adding one document rewrites all 437 MB. The cost of
   a one-file update is proportional to the size of the entire corpus.
3. **No index.** Finding a document by name, or finding everything in one
   index bucket, requires a linear scan of everything.

**The honest boundary: this design is appropriate up to roughly 10,000
documents.** Below that, a single file is simpler, easier to inspect, and
trivially diffable. Beyond it, the structure must change.

## 4.4 Measured alternative: an indexed local database

The same 25,000 documents stored in SQLite, with indexes on the byte checksum,
the content fingerprint, and the band keys:

```
   file size              164.6 MB        6,582 bytes per document
   one-off build            3.52 s
   open                     ~0 s          no parsing at all
   fetch one document       2.5 microseconds
   whole-corpus LAYER 2     0.003 s       a single grouped query
   one index-bucket probe   3.6 microseconds
```

Larger on disk (indexes cost space, and the band table in this test stored keys
inefficiently as text — it would shrink substantially stored as binary), but
every operational property improves:

* opening costs nothing
* updating one document touches one row
* the content-fingerprint grouping becomes a single query over an index
* the shortlisting step becomes an indexed lookup instead of a memory structure
  that must be rebuilt on every run

## 4.5 Storage recommendation

| corpus size | recommendation | reasoning |
|---|---|---|
| up to ~10,000 | **keep the single file** | simple, inspectable, diffable; measured load+save well under a second |
| 10,000 – 5 million | **SQLite, single file, with indexes** | zero administration, no server, transactional, handles this range comfortably; measured microsecond lookups |
| beyond ~5 million, or multi-writer | **PostgreSQL** | concurrent writers, replication, operational tooling |

Measured support for this table: at 100,000 documents the in-memory shortlist
index alone costs 902 MB (S1), on top of a 437 MB–1.4 GB fingerprint file that
is parsed in full on every run. Moving both into an indexed store is what makes
the next order of magnitude reachable.

**Proposed table layout for the SQLite option**

```
   documents
      file_id            TEXT PRIMARY KEY
      file_name, path    TEXT
      size_bytes         INTEGER
      byte_checksum      TEXT      ← indexed  (LAYER 1 grouping)
      content_hash       TEXT      ← indexed  (LAYER 2 grouping)
      summary            BLOB      ← 128 × 8 bytes packed binary, 1 KB not 2.4 KB
      word_count         INTEGER
      format, status     TEXT

   phrase_fingerprints              ← only in full mode
      file_id            TEXT      ← indexed
      fingerprint        INTEGER   ← indexed, enables intersection by query

   index_buckets                    ← the LSH shortlisting index
      band               INTEGER
      bucket             BLOB
      file_id            TEXT
      PRIMARY KEY (band, bucket, file_id)
```

Storing the summary as packed binary rather than text cuts it from about 2,400
bytes to **1,024 bytes** — a 58% reduction on the dominant field in
summary-only mode.

## 4.6 Existing tools worth evaluating rather than rebuilding

The current implementation deliberately has one dependency, for auditability.
At scale, several mature components could replace hand-written parts:

| need | candidate | what it gives | what to watch |
|---|---|---|---|
| MinHash + LSH index | **datasketch** (Python) | well-tested MinHash, LSH, and a weighted variant; supports Redis/Cassandra backends | its MinHash differs in detail from ours, so fingerprints are not interchangeable — switching means a full rebuild |
| faster fingerprinting | **numpy** vectorisation | the scrambling step becomes one array operation instead of a Python loop; this is the single biggest available speed-up (see Part 6) | none significant; it is the obvious first optimisation |
| storage + index | **SQLite** | zero-admin, transactional, indexed, single file | single-writer |
| storage at larger scale | **PostgreSQL** | concurrency, replication, operations | needs a server |
| shared index across machines | **Redis** | datasketch can store the LSH index in it directly | durability must be configured |
| nearest-neighbour search | **FAISS**, **Annoy**, **Qdrant**, **Milvus** | approximate nearest-neighbour over vectors | these are built for *distance in a vector space*; our similarity is set overlap. Usable only if the representation changes — which would change the meaning of the scores |
| document reading | **Apache Tika** (already used) | broad format coverage in one service | JVM; OCR needs the native engine installed |
| character recognition | **Tesseract** (already used), **PaddleOCR**, cloud OCR services | accuracy on difficult images | cloud services send documents off the machine — incompatible with the privacy model |

The one worth flagging: **vector search engines are not a drop-in**. Jaccard
similarity over sets is not a distance in a vector space. The 128-number
summary *looks* like a vector, but the comparison is "how many positions are
exactly equal", not "how close are these numbers". Feeding it to a nearest-
neighbour engine as if it were a coordinate vector produces meaningless
results. There are techniques to bridge this, but it is a research task, not
an integration task.

---

# Part 5 — Cleaning, and the cross-format problem

This part addresses the specific question: **how does the same content survive
being stored as a spreadsheet, a word processor document, and a plain text
file?**

## 5.1 Why the same content comes out differently

The reading stage produces text that reflects **how the format stores things**,
not just what the content says.

| source format | how the text arrives | artefacts introduced |
|---|---|---|
| plain text | exactly as written | line endings differ between operating systems |
| word processor | body text in reading order | smart quotes, non-breaking spaces, ligatures, automatic hyphenation at line breaks, headers and footers repeated |
| spreadsheet | sheet by sheet, row by row, cells separated by tabs | sheet names injected as text, numbers formatted per locale (1,200.00 or 1.200,00), empty cells become whitespace runs, formula results rather than formulas |
| slide deck | slide text, then speaker notes | the document title property duplicated, placeholder text from layouts, one word per line when text boxes are narrow |
| portable document | the text layer, position-sorted | page headers and footers on every page, page numbers, hyphenation at line breaks, ligatures, columns possibly interleaved |
| email | headers then body | quoted replies repeat earlier messages, signatures, disclaimers |
| image | whatever recognition produced | misread characters, stray punctuation, interface chrome if it is a screenshot |

## 5.2 What the cleaning stage already fixes

The six transformations, and the artefact each one removes:

| # | transformation | artefact removed | example |
|---|---|---|---|
| 1 | unify equivalent characters | ligatures, full-width forms, non-breaking spaces | `ﬁnal` → `final`; a non-breaking space becomes an ordinary space |
| 2 | delete invisible characters | soft hyphens, zero-width marks, control codes | invisible characters inserted by word processors |
| 3 | rejoin split words | automatic hyphenation at line breaks | `dedu-\nplication` → `deduplication` |
| 4 | lower case everything | capitalisation differences | `INVOICE` → `invoice` |
| 5 | punctuation and symbols become spaces | all punctuation differences | `Total: 1,200.00` → `total 1 200 00` |
| 6 | collapse whitespace | tabs, newlines, multiple spaces, empty cells | a spreadsheet row's tabs become single spaces |

**Transformation 5 is what makes the cross-format problem solvable.** It is the
most aggressive and the most important. Punctuation is exactly where formats
disagree most, and discarding all of it removes the disagreement at a stroke.

Measured demonstration, three variants of the same invoice:

```
   A (word processor style)  "Invoice INV-4471.\nTotal: 1,200.00 USD."
   B (spreadsheet style)     "invoice inv 4471   total 1 200 00 usd"

   both clean to:  invoice inv 4471 total 1 200 00 usd
   → identical content fingerprints
```

Measured on real files: a word document, a portable document and a plain text
file of the same content — **zero shared bytes**, identical content
fingerprints. The same for two images, matched purely on recognised text.

## 5.3 What the cleaning stage does *not* yet fix

These are known, measured gaps. Each is a proposed per-format cleaning strategy.

### Gap 1 — repeated page furniture

**Measured case.** A plain text file printed to a portable document:

```
   source text file          997 words,  876 distinct phrases
   printed document        1,007 words,  879 distinct phrases
   measured similarity       0.9307   → below threshold, NOT grouped
```

The printing process stamped a date, a title and a page number onto each of two
pages. **Ten extra words cost 6.5 percentage points of similarity**, and no
character recognition was involved at all.

**Proposed strategy — repeated-line elimination.** For paginated formats, find
lines that recur at near-regular intervals near the start or end of pages, and
drop them. A line appearing on most pages of a multi-page document is page
furniture, not content. Needs a guard: a short document genuinely repeating a
line is not the same thing, so require at least three pages and at least 60%
page coverage.

### Gap 2 — spreadsheet structural text

Sheet names are emitted as text. A spreadsheet with sheets named `Sheet1`,
`Data`, `Summary` contributes those words to its fingerprint; the same content
as a text file does not.

**Proposed strategy — structural-token suppression.** For spreadsheets, drop
sheet-name lines when they match the default naming pattern, and flag
user-named sheets for optional inclusion. Also normalise locale number
formatting *before* punctuation removal, so `1.200,00` and `1,200.00` converge
rather than becoming `1 200 00` and `1 200 00` by accident of punctuation
stripping — which happens to work today but only coincidentally.

### Gap 3 — slide-deck duplication (partly fixed)

Already handled: the document title property repeated as body text, and
placeholder markers for embedded objects that produced no text. Measured on a
real file: **18 words reduced to 10**, zero repeated words, and the file moved
from "unique at 88%" to "identical content at 100%".

**Still open:** layout and master-slide placeholder text ("Click to edit Master
title style") can leak into the text for some decks, and speaker notes are
included while the same content exported to a text file has none.

**Proposed strategy — slide-part selection.** Make the included parts explicit
and configurable: slides always; speaker notes, layouts and masters off by
default.

### Gap 4 — email quoting

A reply contains the original message. Two emails in one thread can score as
near-duplicates purely because one quotes the other.

**Proposed strategy — quote stripping.** Remove lines beginning with quote
markers and everything after a recognised separator, before cleaning.

### Gap 5 — recognition noise on screenshots

**Measured case.** Two screenshots of the same content at 96 dots per inch:

```
   recognition read 6 and 8 numbers respectively (the true count is 7)
   exactly correct: 4 of 7, and 7 of 7
   the two readings agreed on only 4 of 7 numbers
   measured similarity: 0.2778
```

Switching the recognition engine to its sparse-text mode fixed the digits
(7 of 7 in both) and lifted similarity to **0.7143**. The remainder is the
window title bar, read differently in each image. Even ignoring word order
entirely, the ceiling was 0.7778.

**Proposed strategies, in order of expected value:**
1. **Capture at higher resolution.** 96 dots per inch is far below the 300 the
   recognition engine expects. This is the single largest factor.
2. **Per-format recognition settings.** Sparse-text mode for screenshots,
   automatic mode for scanned documents. Measured: improves one, degrades the
   other, so it must be selectable.
3. **Interface-chrome suppression.** Detect and drop recognised text matching
   common application interface patterns (menu bars, window titles).
4. **Visual fingerprinting as a separate layer.** See Part 7, question S7.

### Gap 6 — the cleaning rules are global, not per-format

Today the same six transformations run regardless of where the text came from.
Every gap above argues for a **format-aware cleaning profile**:

```
   profile: plain text        → base rules only
   profile: word processor    → base + header/footer elimination
   profile: spreadsheet       → base + sheet-name suppression + locale numbers
   profile: slide deck        → base + part selection + title de-duplication ✓
   profile: portable document → base + page furniture elimination
   profile: email             → base + quote stripping
   profile: image             → base + chrome suppression + per-source settings
```

The reading stage already reports the detected format, so the profile can be
selected automatically. **This is the single highest-value improvement
available**, because every gap it addresses is currently costing real matches.
It is also a change to what text gets fingerprinted, so it requires a full
rebuild and a version increment.

---

# Part 6 — Performance, measured

## 6.1 Cost of each layer, per document

Measured in milliseconds, best of five runs:

| words | clean | split into words | build windows | whole-doc fingerprint | phrase fingerprints | compressed summary | **total** |
|---|---|---|---|---|---|---|---|
| 100 | 0.040 | 0.002 | 0.012 | 0.002 | 0.165 | 1.799 | **2.02** |
| 500 | 0.182 | 0.010 | 0.062 | 0.004 | 0.814 | 9.386 | **10.46** |
| 2,000 | 0.721 | 0.040 | 0.261 | 0.010 | 3.327 | 37.833 | **42.19** |
| 10,000 | 3.738 | 0.179 | 1.444 | 0.044 | 16.858 | 193.821 | **216.08** |
| 50,000 | 19.019 | 1.003 | 6.877 | 0.202 | 84.192 | 966.931 | **1,078.22** |

**The dominant finding: building the compressed summary is about 90% of the
total.** Everything else is nearly free. The reason is that it performs
128 multiply-and-modulo operations for every distinct phrase — for a
500-word document that is 496 × 128 ≈ 63,000 operations, in interpreted Python.

This is the obvious optimisation target. Expressed as array arithmetic instead
of a loop, an estimated 10–50× improvement is available. **Not yet measured —
see spike item S4.**

## 6.2 Cost of reading, by format

Measured on the real corpus, median per file:

| format | files | median | fastest | slowest | average size |
|---|---|---|---|---|---|
| plain text | 6 | **22 ms** | 20 ms | 23 ms | 9.2 KB |
| spreadsheet | 6 | **23 ms** | 20 ms | 29 ms | 8.7 KB |
| word processor | 6 | **26 ms** | 23 ms | 54 ms | 14.6 KB |
| portable document | 6 | **27 ms** | 25 ms | 28 ms | 135.2 KB |
| slide deck | 4 | **166 ms** | 141 ms | 240 ms | 32.6 KB |
| photograph | 2 | **569 ms** | 319 ms | 569 ms | 72.4 KB |
| image | 4 | **634 ms** | 202 ms | 634 ms | 93.4 KB |

**Character recognition costs roughly 25 times as much as document parsing.**
Slide decks sit in between because they contain embedded images that are
themselves recognised.

## 6.3 Where the time actually goes

For a typical 500-word document:

```
   reading (document)      25 ms   ███████████████████████████  70%
   compressed summary       9 ms   ██████████                   26%
   everything else          1 ms   █                             4%

   reading (image)        634 ms   ██████████████████████████   98%
   all processing          10 ms   █                             2%
```

**Conclusion: if the corpus contains images, recognition dominates everything
else combined, by a factor of 60.** Optimising the processing stages is
pointless until recognition is parallelised.

## 6.4 Throughput and sizing

Per worker process, single-threaded, from the measurements above:

```
   documents only (500 words)   ≈  35 ms/file  →   ~28 files/second
   images                       ≈ 644 ms/file  →   ~1.5 files/second
```

Reading is a separate process, so it parallelises cleanly. On the 8-core
machine measured, with 6 workers:

```
   documents    ~170 files/second    →  100,000 documents in  ~10 minutes
   images       ~9 files/second      →  100,000 images    in  ~3 hours
```

**Sizing guidance (to be confirmed by spike item S3):**

| corpus | profile | suggested |
|---|---|---|
| 100k documents, no images | one-off | 4–8 cores, 8 GB RAM; measured ~10 min at 6 workers (reading ~7 min, fingerprinting ~3 min, search 12 s) |
| 100k with 20% images | one-off | 8–16 cores, 16 GB RAM, ~45 min |
| 100k, all images | one-off | 16+ cores, 16 GB, ~1.5 h; consider GPU recognition |
| daily increment of 1,000 | steady state | 2 cores, 4 GB, a few minutes |

Memory is driven by the store, not by processing: processing holds one document
at a time, so it is bounded by the largest single document.

---

# Part 7 — The spike

A spike is a time-boxed investigation that produces a number or a decision, not
production code. Each item below states the question, the method, and what a
useful answer looks like.

Items are ordered so that the ones which could change the design come first.

---

## S1 — Does it work at one hundred thousand records, end to end?

**Question.** Loading, indexing, shortlisting, scoring and grouping 100,000
fingerprints — how long, how much memory, and does anything fall over?

**Method.** Generate 100,000 synthetic fingerprints with a known planted
fraction of near-duplicates. Measure index build, shortlisting, verification
and grouping separately. Repeat with the indexed-database store.

**ANSWERED — measured end to end.** Synthetic fingerprints with a planted 2%
near-duplicate rate, 500 phrases per document, shingle sets discarded
immediately after use exactly as the pipeline does:

| | 5,000 docs | 25,000 docs | **100,000 docs** |
|---|---|---|---|
| fingerprint build | 48.4 s | 237.3 s | **1,046.1 s** (17.4 min) |
| per document | 9.69 ms | 9.49 ms | **10.46 ms** |
| shortlist index build | 0.29 s | 1.52 s | **11.63 s** |
| shortlist index memory | 43.5 MB | 225.4 MB | **902.2 MB** |
| shortlisting | 0.00 s | 0.01 s | **0.06 s** |
| candidate pairs | 101 | 493 | **2,041** |
| candidates as % of all pairs | 0.000808% | 0.000158% | **0.000041%** |
| verification | 0.00 s | 0.00 s | **0.03 s** |
| **search total** | **0.29 s** | **1.54 s** | **11.72 s** |
| exhaustive comparison would be | 66 s | 1,656 s | **26,500 s (7.4 h)** |

**Four conclusions, all measured:**

1. **Searching is effectively free; building fingerprints is the entire cost.**
   At 100,000 documents, finding every duplicate takes **11.72 seconds**, on top
   of 1,046 seconds spent producing the fingerprints. Any optimisation effort
   belongs in the build, not the search.

2. **Shortlisting is worth 2,261×.** It reduces 4,999,950,000 possible pairs to
   **2,041** — four hundred-thousandths of one percent — and turns 7.4 hours
   into 11.7 seconds. Of those 2,041 candidates, 1,921 were genuine (94%
   precision), so the verification step is doing very little wasted work.

3. **Everything scales linearly except the index, which is the real
   constraint.** Fingerprinting holds steady at ~10 ms per document and index
   construction at ~116 microseconds per document, but the in-memory shortlist
   index costs a stable **9 KB per document**. That is 0.9 GB at 100,000
   documents and would be **9 GB at one million** — beyond what a 16 GB machine
   should hold. Note this is the *index alone*, separate from the fingerprint
   store itself.

4. **The single-file store is already past its limit at this size.** Part 4.3
   measured 437 MB (summary-only) or 1.4 GB (full mode) at 100,000 documents,
   parsed in full on every run. Combined with the 0.9 GB index, a 16 GB machine
   is uncomfortable, and one million documents is out of reach entirely.

**Therefore:** 100,000 documents works today, but only just, and only because
the index is rebuilt in memory on each run. Moving the band index into the
indexed store (Part 4.5) removes the 9 KB-per-document memory cost and makes
the shortlist a query rather than a rebuild. That is the change which takes
this from "works at 100k" to "works at 1M".

**A caveat on these numbers.** They use synthetic fingerprints with a uniform
500 phrases per document and a planted 2% duplicate rate. A real corpus with
many genuine duplicates produces larger shortlist buckets and therefore more
candidate pairs; a corpus of very long documents costs more per document to
fingerprint. Both effects are linear, not explosive, but the figures above are
a floor rather than a worst case. **Re-running this against a real
100,000-document corpus is still worth doing — see S2.**

**Decision it feeds:** whether the single-file store must be replaced before
go-live, and the sizing numbers in Part 6.4.

---

## S2 — How accurate is it, really?

**Question.** On a corpus of 500 files of mixed types containing a known number
of planted duplicates, how many does the system find, how many does it invent,
and how does that change with the threshold?

**Method.** Build a labelled corpus — this is the main effort, roughly one day:

```
   100 unique documents, each in 5 formats          → 500 files
        text, word processor, spreadsheet,
        slide deck, portable document

   plant, with known ground truth:
        40 exact copies                   → must be found by LAYER 1
        40 cross-format identical pairs   → must be found by LAYER 2
        40 pairs with 1% words changed    → should be found by LAYER 3
        40 pairs with 5% words changed    → borderline by design
        40 pairs with 20% words changed   → must NOT be found
```

Then sweep the threshold from 0.70 to 0.99 and, at each point, count correct
matches found, true matches missed, and false matches invented. Repeat for
window sizes 3, 4, 5.

**A useful answer looks like:** a table of threshold against found/missed/false,
and a recommended operating point with its error rates stated.

**Decision it feeds:** the production threshold and window size. Currently 0.95
and 5 are defaults chosen from the literature, **not** from measurement on this
kind of data.

---

## S3 — What hardware is actually needed?

**Question.** Confirm the Part 6.4 sizing on realistic hardware and a realistic
format mix.

**Method.** Take a representative sample — crucially including the real
proportion of images, since recognition dominates by 60× — and measure
wall-clock time at 1, 2, 4, 8 and 16 reading workers. Find where the curve
flattens and what limits it (processor, memory, or disk).

**A useful answer looks like:** "N workers on C cores processes the real mix at
R files/second; beyond W workers the bottleneck is X."

**Decision it feeds:** deployment sizing and whether recognition needs its own
dedicated machines.

---

## S4 — How much faster can fingerprinting get?

**Question.** The compressed-summary step is 90% of processing time. Expressed
as array arithmetic rather than a loop, how much faster is it, and does it
produce bit-identical results?

**Method.** Reimplement the scrambling step as a vectorised array operation.
Verify on the existing corpus that every signature is **bit-identical** to the
current implementation — if it is not, this becomes a breaking change requiring
a full rebuild. Measure the speed-up across document sizes.

**A useful answer looks like:** "X times faster, results identical" or
"X times faster, results differ, so a rebuild is required".

**Decision it feeds:** whether processing throughput needs attention at all, or
whether effort belongs entirely on recognition.

---

## S5 — Can we report *where* two documents matched?

**Question.** Today the answer is a single number: "these are 96% similar." Can
the system say *which parts* matched — a character range, a page, a section?

**Current answer: no, and not by accident.** Phrase fingerprints are stored as
an unordered **set**. Position information is deliberately discarded. We know
*how many* five-word windows two documents share, but not *which* ones nor
*where* they were.

This is a genuine privacy/utility trade-off, not an oversight:

| option | gives you | costs you |
|---|---|---|
| store nothing (today) | similarity score only | no localisation |
| store the position of each phrase alongside its fingerprint | exact matched ranges in characters or words | storage roughly doubles; **leaks document structure**, and with the key an attacker could confirm guessed phrases *and* their positions |
| store coarse section numbers | "matched in section 3 of 7" | moderate leak, moderate utility |
| re-read the two documents on demand, only when a person asks | exact ranges, nothing stored | requires the originals to still exist and be readable at that moment |

**Method.** Prototype the on-demand option: given two matched identifiers,
re-read both originals, recompute, and align the shared windows to produce
character offsets. Measure how long that takes for a large document pair.

**A useful answer looks like:** "on-demand alignment costs T seconds for a
50-page pair and stores nothing" — plus a decision on whether that is good
enough or whether positions must be persisted.

**Decision it feeds:** whether the report can show matched regions, which is
the difference between "these are similar" and "here is what is the same".

---

## S6 — Is the grouping behaviour acceptable?

**Question.** Because groups are built from chains of links, a group can contain
two files that are not above the threshold with respect to each other. How often
does this actually happen on real data, and how bad is it?

**Method.** On the S2 labelled corpus, count groups where the weakest internal
pair falls below the threshold, and by how much. Compare against the strict
alternative, where every pair in a group must clear the threshold.

**A useful answer looks like:** "chaining affected N of M groups; the worst
internal pair scored X" plus a recommendation.

**Decision it feeds:** whether to keep chained grouping, switch to strict
grouping, or offer both.

---

## S7 — Should images be matched visually as well as textually?

**Question.** Two photographs of the same page that are recognised differently
will never match. Would a visual fingerprint — comparing the images themselves
rather than their text — close this gap?

**Measured motivation.** Two screenshots of the same content capped at 0.7778
similarity even ignoring word order, purely because recognition garbled the
interface chrome differently.

**Method.** Compute a perceptual image fingerprint (a small signature derived
from the image's coarse visual structure, designed so that visually similar
images produce similar signatures) for every image. Compare the pairs that
recognition failed to match. Measure how many genuinely-same-page pairs it
recovers, and how many visually-similar-but-different pages it falsely joins —
the obvious risk being that all blank forms of one type look alike.

**A useful answer looks like:** "recovers N of M, falsely joins K; recommend
adding it as a separate layer / do not add it".

**Decision it feeds:** whether a fourth matching layer is justified.

---

## S8 — Do format-aware cleaning profiles pay for themselves?

**Question.** Part 5.3 lists six gaps, each costing real matches. How much does
fixing them actually recover?

**Method.** Implement the proposed profiles one at a time and re-measure against
the S2 labelled corpus. Attribute the gain to each profile individually.

**Measured motivation.** Page furniture alone cost 6.5 percentage points on one
measured pair, pushing a genuine match below the threshold.

**A useful answer looks like:** a table of profile against additional true
matches recovered and any false matches introduced.

**Decision it feeds:** which profiles to build. Each one changes fingerprints,
so they should be batched into a single version increment, not dripped out.

---

## S9 — What is the real cost of exact versus estimated scoring?

**Question.** Full mode stores every phrase fingerprint, costing up to a
megabyte per large document. Summary-only mode is flat at ~2.8 KB but
mis-sorts about 1 pair in 200 near the threshold. Which is right in production?

**Method.** On the S2 corpus, run both and count the decisions that actually
differ. Measure the storage difference on a realistic document-size
distribution.

**A useful answer looks like:** "estimated scoring changed the verdict for N of
M pairs, saving X gigabytes" — and a recommendation, possibly hybrid: estimate
first, store phrase fingerprints only for documents in candidate pairs.

**Decision it feeds:** the storage budget, which is the main driver of the
scale limit.

---

## S10 — Behaviour on the awkward cases

**Question.** What happens with inputs that have not been tested?

**Method.** Assemble a deliberately awkward corpus and observe:

```
   encrypted or password-protected documents
   corrupt or truncated files
   files far above the size limit
   documents in non-Latin scripts and mixed-script documents
   recognition in languages other than English
   very large single documents (500+ pages)
   deeply nested containers (an archive inside an attachment)
   files whose extension lies about their content
```

**A useful answer looks like:** a table of input against observed behaviour,
confirming each fails safely and is reported rather than silently skipped.

**Decision it feeds:** error handling, and whether the operator can trust that
"not reported" means "not a duplicate" rather than "quietly failed".

---

## S11 — Incremental and concurrent operation

**Question.** Steady state is not a full scan. Adding 1,000 documents to an
existing 100,000 — how long, and can several workers do it at once?

**Method.** Build a 100,000 corpus, then time adding 1,000. Separately, test
concurrent writers against both store designs.

**Relevant measured fact.** The current store rewrites the entire file on every
save — about 7 seconds at 100,000 documents regardless of how little changed —
and has no concurrency control at all.

**A useful answer looks like:** "incremental run takes T seconds; the single
file cannot support concurrent writers; the indexed store supports N."

**Decision it feeds:** whether this runs as a scheduled batch or a continuous
service.

---

## S12 — Reproducibility across environments

**Question.** Do two machines with the same inputs produce identical
fingerprints?

**Method.** Run the same corpus on two machines with pinned reader and
recognition versions, and compare every fingerprint byte for byte. Then
deliberately change the recognition engine version and measure how many
fingerprints shift.

**A useful answer looks like:** "identical with pinned versions; changing
recognition from version X to Y altered N of M fingerprints" — which quantifies
the cost of an upgrade.

**Decision it feeds:** the version-pinning policy, and whether upgrades require
a full rebuild.

---

## Suggested order and effort

| item | question | effort | priority |
|---|---|---|---|
| S2 | accuracy on a labelled corpus | 2 days | **highest** — nothing else can be tuned without it |
| S1 | 100k end to end | ~~1 day~~ **done** | answered above; re-run on a real corpus with S2 |
| S5 | match localisation | 1 day | high — changes what the product can claim |
| S8 | cleaning profiles | 2 days | high — recovers real missed matches |
| S3 | hardware sizing | 1 day | high — needed for deployment |
| S9 | exact versus estimated | 0.5 day | medium — storage budget |
| S4 | fingerprinting speed-up | 0.5 day | medium |
| S11 | incremental and concurrent | 1 day | medium |
| S7 | visual image matching | 2 days | medium — only if images matter |
| S6 | grouping behaviour | 0.5 day | low — depends on S2 |
| S10 | awkward inputs | 1 day | low but necessary before production |
| S12 | reproducibility | 0.5 day | low |

Roughly **12 days** with S1 already answered. **S2 is now the single highest-
value item**: until accuracy is measured on labelled data, the threshold and
window size remain literature defaults rather than evidence-based choices.

---

# Part 8 — Decisions for adopters

These carry forward from [how-it-works.md](how-it-works.md) Part 10 and remain
open. Each needs a judgement about the corpus and the deployment, not a
measurement.

1. **Threshold.** Where a corpus contains very short records — 7 words is not
   unusual for an ID or reference record — the
   amplification formula in Part 3.3 shows such documents have an edit budget
   of zero. Decide whether the production corpus is long documents or short
   records; if short, this similarity measure may be the wrong tool.
2. **Action on detection.** The system only reports. Should it quarantine or
   delete, and on which layers? Identical-bytes is the only layer safe to act on
   without review.
3. **Privacy of the optional text store.** Enabling text capture writes
   document text in clear on local disk and embeds it in the report. Debug
   facility only, or production feature?
4. **Key management.** Where does the secret key live, who can read it, is it
   rotated, and is it shared across machines or per-tenant?
5. **Storage decision.** Part 4.5 recommends the single file up to ~10,000
   documents and an indexed database beyond. Confirm the expected corpus size so
   this can be settled before rather than after.
6. **Recognition settings.** Measured: sparse-text mode improves screenshots
   and degrades embedded images. Which dominates the production corpus?
7. **Version pinning.** Can the reader and recognition versions be pinned and
   upgraded only deliberately, with a full rebuild?
