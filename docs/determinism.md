# Is it 100% deterministic and foolproof?

Short answer: **the dedup engine is 100% deterministic. The Tika + OCR stage in
front of it is not, and no system can make it so.** The honest claim is:

> Given identical extracted text, jarvis_dedup produces identical results every
> time, on every machine. Whether two files with the same *content* produce the
> same *text* is decided by Tika and Tesseract, not by this project.

---

## 1. What IS fully deterministic

| Stage | Deterministic? | Why |
|---|---|---|
| SHA-256 of file bytes | Yes, absolutely | Pure function of the bytes |
| Normalisation (v1) | Yes | Pure function; no locale, no randomness |
| `content_hash` (HMAC-SHA256) | Yes | Pure function of (key, text) |
| Shingle hashes | Yes | Same |
| MinHash permutations | Yes | `random.Random(seed=1)`, fixed by CPython spec |
| MinHash signature | Yes | Deterministic minimum over a set |
| Exact Jaccard | Yes | Set arithmetic |
| LSH banding | Yes | Fixed band/row split, sorted iteration |
| Grouping (union-find) | Yes | Inputs and outputs sorted at every step |
| Report ordering | Yes | Sorted by group and member id |

Deliberate choices that protect this:
- `hash()` is never used (Python randomises it per process).
- No `set`/`dict` iteration order ever reaches an output — everything is sorted.
- No floating-point comparison other than `>= threshold` on a value derived
  from integer counts.
- Fingerprint params are written into the DB, and a run that would compare
  fingerprints built under different rules **fails loudly** instead of silently
  producing wrong groups.

`tests/test_dedup.py::test_results_are_stable_across_runs` and
`test_pipeline.py::test_db_is_valid_json_and_stable` lock this in.

---

## 2. What is NOT deterministic: Tika and OCR

### 2a. Tika text extraction — deterministic *per environment*, not across them

Same file + same Tika version + same parser config → same text. But:

| Variable | Effect |
|---|---|
| Tika version (2.9 vs 3.0) | PDFBox/POI upgrades change spacing, ligature handling, table flattening |
| PDF reading order | Content-stream order is arbitrary; we force `X-Tika-PDFsortByPosition=true` for a stable geometric order |
| Embedded attachments | Order is stable, but whether they're extracted depends on config |
| `maxStringLength` / truncation limits | Large documents can be cut differently |

**Mitigation in this project:** every extraction knob is pinned in
`TikaConfig.headers()`, and the DB records the parsers used. Pin one Tika
version for a corpus. If you upgrade Tika, run `--rebuild` — otherwise you are
comparing old fingerprints against new ones.

### 2b. OCR — the genuinely weak link

Tesseract is deterministic in the narrow sense (same image bytes + same version
+ same config → same text), but that guarantee is almost useless in practice,
because **the same visual content rarely produces the same image bytes**:

| Scenario | Same text out? |
|---|---|
| Same PNG file, twice | Yes |
| Same PNG, different Tesseract version | **Often no** — 4.x vs 5.x LSTM models differ |
| Same PNG, different `--oem`/`--psm`/DPI | **No** |
| PNG vs JPEG of the same page | **Usually no** — JPEG artifacts change glyph edges |
| Scan at 200 DPI vs 300 DPI | **No** |
| Same page scanned twice on the same scanner | **No** — noise, skew, lighting |
| Photo of a screen vs the original file | **No** |
| Same page, different language pack | **No** |

Typical OCR character error rates: **0.5–2% on clean 300 DPI text, 5–20% on
phone photos, skewed scans, or low contrast.** A single character error changes
a word, and one changed word perturbs 5 shingles.

### 2c. What this means for your two tiers

**Exact-duplicate tier (T1) on OCR'd content: NOT reliable.**
Two different scans of the same page will almost never produce a byte-identical
`content_hash`. T1 works for digital-native text (a `.docx` and the `.pdf`
printed from it will match after normalisation). For scans, treat T1 as a bonus,
not a guarantee.

**95% tier (T2) on OCR'd content: reliable within limits.** This is exactly
what the near-duplicate tier exists for. But be aware of the amplification:

```
5-word shingles ⇒ one wrong word perturbs 5 shingles (both sides)
Jaccard ≈ (S − 5e) / (S + 5e)     S = shingle count, e = word errors

400-token doc, 1 OCR word error  → J ≈ 0.975   ✓ caught
400-token doc, 3 OCR word errors → J ≈ 0.928   ✗ missed at 0.95
100-token doc, 1 OCR word error  → J ≈ 0.905   ✗ missed at 0.95
```

**A measured example from this repo.** `invoice_original.txt` was printed to
PDF with macOS `cupsfilter` and both were scanned by Tika 3.0.0:

```
invoice_original.txt   997 tokens,  876 distinct shingles
invoice_printed.pdf   1007 tokens,  879 distinct shingles
exact Jaccard = 0.9307   ->  NOT grouped at a 0.95 threshold
```

The PDF is the same invoice, but the print pipeline stamped a date/title/page
footer onto each of 2 pages. Ten extra tokens cost 0.065 of similarity. No OCR
was involved — this is pure format conversion. Headers, footers, page numbers,
watermarks and "confidential" banners all do this. Plan for it: either strip
boilerplate before fingerprinting, or use a lower threshold for cross-format
comparison.

**Consequences you must plan for:**
- Short documents (< ~200 tokens) are fragile at a 0.95 threshold. One OCR slip
  drops them out of the group.
- Long documents are robust — a 5000-token doc tolerates ~25 word errors.
- If your corpus is mostly phone photos or poor scans, **0.95 is too strict**.
  Use `--threshold 0.85` and/or `--shingle-size 3` (3-word shingles amplify an
  error by 3 instead of 5).

---

## 3. Limits inside the dedup engine itself

These are deterministic but still worth knowing — they are design trade-offs,
not bugs.

**Similarity scoring is exact by default.** `store_shingle_hashes` defaults to
`True`, so T2 compares real Jaccard values, not estimates. With `--approx` you
get MinHash estimates instead, measured over 200 trials at 128 permutations:

```
mean |error| = 0.0092    max |error| = 0.0383
true J ≥ 0.95 but estimated < 0.95:  1 in 200 pairs  (0.5% miss rate)
```

So `--approx` saves disk but is *not* exact at a 0.95 cutoff. At 512
permutations the miss rate went to 0/200, at 4× the signature size.

**LSH candidate generation.** Below 500 documents every pair is compared
directly — zero recall loss. Above 500, MinHash LSH prunes candidates with
16 bands × 8 rows: recall at J=0.95 is ≈1.0000, and pairs at J=0.30 collide
only ~5% of the time. It is *probabilistic but fixed*: the same corpus always
yields the same candidate set, because the signatures are deterministic. It is
not adversarially safe — a crafted document could evade banding.

**Single-linkage grouping.** Groups are connected components: if
sim(A,B) = 0.96 and sim(B,C) = 0.96 but sim(A,C) = 0.91, all three land in one
group. This is standard for dedup (you want the transitive cluster) but it means
*the group minimum can be below your threshold*. The report prints
`min_similarity` and every verified pair so you can see this.

**Normalisation is lossy on purpose.** `"Total: 1,200"` and `"total 1 200"`
normalise identically. Two documents that differ only in punctuation are
reported as exact duplicates. If punctuation is meaningful for you, that is a
false positive — change `normalize_text` and bump `NORMALIZER_VERSION`.

**Hash collisions.** SHA-256/HMAC-SHA256 collisions are not a practical concern.
The 61-bit shingle hashes could collide at roughly one pair in 2×10⁹ shingles,
which nudges a similarity score by ~1/S — far below the threshold's resolution.

---

## 4. The verdict, by requirement

| Requirement | Verdict |
|---|---|
| Deterministic given the same extracted text | **Yes, 100%** |
| Same result on another machine, same Tika version, digital-native files | **Yes** |
| Same result after a Tika/Tesseract upgrade | **No** — re-run `--rebuild` |
| Exact duplicates found for digital-native files | **Yes** |
| Exact duplicates found across two different scans of one page | **No** — inherent to OCR |
| ≥95% duplicates found for digital-native files | **Yes, exactly** (exact Jaccard, brute force below 500 files) |
| ≥95% duplicates found for clean 300 DPI scans | **Mostly** — fails on short documents |
| ≥95% duplicates found for phone photos / poor scans | **Unreliable at 0.95** — lower the threshold |
| No plaintext stored anywhere | **Yes** — asserted by a test against the real DB |

## 5. If you need it stricter

1. **Pin the stack.** One Tika version, one Tesseract version, one language
   pack, fixed DPI. Record them and rebuild when they change.
2. **Preprocess scans** before OCR — deskew, binarise, fixed 300 DPI. This is
   the single biggest lever on OCR stability.
3. **Lower the threshold for OCR'd corpora** (0.85) or use `--shingle-size 3`.
4. **Add a second signal.** Perceptual image hashing (pHash/dHash) on the
   rendered page would catch visually identical scans that OCR disagrees on.
   Not implemented here — this project is text-only by design.
5. **Never auto-delete on T2.** Treat near-duplicate groups as review
   candidates. T0 (byte-identical) is the only tier safe to act on blindly.
