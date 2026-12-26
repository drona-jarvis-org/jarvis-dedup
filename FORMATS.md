# Supported formats

Apache Tika is the only text source in jarvis-dedup, so what this tool can
read is what your Tika server can read — over 1,600 media types.

Claiming all of them would be dishonest. "Tika ships a parser" and "we have
run this through the pipeline and checked the result" are different
statements, so formats are reported in three tiers and the distinction is
kept everywhere it appears: here, in `jarvis-dedup formats`, in the README,
and in [`src/jarvis_dedup/formats.py`](src/jarvis_dedup/formats.py), which is
the single source all of them come from.

```bash
jarvis-dedup formats          # the tiers below; works offline
jarvis-dedup formats --live   # also asks YOUR server what it really supports
```

---

## The important thing first: matching is format-blind

Extraction cares about formats. **Matching does not.**

Once text has been extracted and normalised, a `.docx` and a `.pdf` of the
same document are the same string, and the same string produces the same
hash. Nothing downstream of extraction knows what the file was.

That is why this works:

```
contract.docx   ─┐
contract.pdf    ─┼─→  extract → normalise → one identical content hash
contract.txt    ─┤
scan_of_it.png  ─┘    (the .png gets there via OCR)
```

Four files, **zero bytes in common**, one exact-content group.

So the lists below are about *reading* files. They are not a list of which
pairs can match — any file this tool can read can match any other file it
can read, regardless of format.

---

## Tier 1 — Verified

Exercised by this repository's own test suite. **If one of these breaks, CI
fails** — and you can re-verify that from a clean checkout.

| extension | notes |
|---|---|
| `.txt` | any encoding Tika detects |
| `.pdf` | text layer where there is one; OCR where there is not |
| `.docx` | Word |
| `.pptx` | slide text; duplicated title metadata is removed (see below) |
| `.png` | **OCR** |
| `.jpg` `.jpeg` | **OCR** |

A test (`tests/test_formats.py`) refuses to let an extension sit in this tier
unless something in `tests/` or `scripts/` exercises it.

That test deliberately ignores `input/`. It is gitignored, so it holds
whatever documents you happen to have locally — counting it would make the
tier pass on your machine and mean nothing to anyone else. An earlier version
did exactly that, and CI caught `.xlsx` sitting here on the strength of one
private corpus. It is now in Tier 2, which is the truthful place for it.

## Tier 2 — Supported

Tika ships a parser and the format is in common use. Expected to work; not
pinned by a test in this repository.

| extension | notes |
|---|---|
| `.xlsx` | Excel — cell values, every sheet. Checked by hand on a real corpus; not pinned by CI |
| `.doc` `.xls` `.ppt` | legacy Microsoft Office |
| `.odt` `.ods` `.odp` | OpenDocument |
| `.rtf` | |
| `.html` `.htm` | tags stripped, text kept |
| `.xml` | |
| `.csv` `.tsv` | |
| `.md` | |
| `.epub` | |
| `.eml` | email body and headers |
| `.msg` | Outlook |
| `.zip` `.tar` `.gz` `.7z` | archives are walked; each entry extracted in document order |

If you depend on one of these, the honest advice is to check it on your own
corpus first — and a pull request moving it to Tier 1, with a fixture, is
very welcome.

## Tier 3 — Declared

Everything else Tika advertises: **1,682 media types across 84 parsers** in
Tika 3.0.0. Ask your own server rather than trusting that number:

```bash
jarvis-dedup formats --live
```

---

## OCR

Images reach text *only* through OCR. Tika's `TesseractOCRParser` handles:

```
.png  .jpg  .jpeg  .tif  .tiff  .bmp  .gif  .jp2  .jpx  .ppm
```

**This is the single most common setup problem.** A Tika server built
without Tesseract does not fail on an image — it quietly returns empty text,
so every scanned document looks blank and simply never matches anything.

Check before you trust a result:

```bash
jarvis-dedup doctor
```

`docker compose up -d` uses an image with Tesseract already in it. If you
run the JAR instead, install Tesseract yourself (`brew install tesseract`,
`apt install tesseract-ocr`).

### Getting better OCR

| situation | try |
|---|---|
| screenshots, sparse or non-paragraph text | `--ocr-psm 11` |
| non-English documents | `--ocr-language eng+hin` (any Tesseract language) |
| low-resolution scans | raise `JARVIS_DEDUP_PDF_OCR_DPI` above `300` |
| OCR-heavy corpus matching poorly | lower `--threshold`; see [README](README.md#choosing-a-threshold) |

OCR is also by far the slowest thing the pipeline does — a measured 634 ms
per image against 22 ms for a text file. That is what `--workers` is for.

---

## Format-specific handling

Most formats need nothing special. Two do.

**PowerPoint (`.pptx`)** stores the first slide's text in `docProps`
metadata as well as in the slide itself, so Tika returns it twice. The same
document saved as `.txt` has it once — which would break cross-format
matching and drag short documents below the threshold. jarvis-dedup detects
and removes the duplicated block. Safeguards: the title must be at least two
words, must appear at least twice, and only one copy is ever removed, so it
cannot delete text that appears nowhere else.

**Embedded resources** — a slide thumbnail or a logo that yields no text
still produces a block containing its own path, like
`/docProps/thumbnail.jpeg`. That is container plumbing, not document text,
and it differs between formats, so it is stripped before hashing.

Both are versioned by `EXTRACTOR_VERSION`. Changing either invalidates
existing fingerprints, and the store records the version so a later run
refuses to compare across the change rather than returning quiet nonsense.

---

## Normalisation — why formats stop mattering

After extraction, every document goes through the same steps before it is
hashed. This is what absorbs the differences between containers:

| step | removes |
|---|---|
| Unicode NFKC | ligatures, full-width forms, compatibility characters |
| strip soft hyphens, zero-width and control characters | invisible noise PDFs and Word love to add |
| rejoin hyphenated line breaks | `infor-\nmation` → `information` |
| casefold | `CONTRACT` vs `Contract` |
| collapse non-alphanumerics to single spaces | punctuation, bullets, tabs, cell separators |
| collapse runs of whitespace | layout, line wrapping, column widths |

The last two are what make a spreadsheet cell, a Word paragraph and a line
of a text file converge on the same string.

Versioned as `NORMALIZER_VERSION`. See
[docs/how-it-works.md](docs/how-it-works.md) for worked examples.

---

## Files that produce no text

Not an error, and worth understanding:

| case | what happens |
|---|---|
| zero-byte file | recorded with status `empty` |
| image, no Tesseract on the server | status `empty_text` — **fix your server** |
| image genuinely containing no text | status `empty_text` |
| file over `max_file_mb` (default 200) | status `skipped` |
| Tika cannot parse it | status `error`, with the reason recorded |

**These files are still deduplicated by content hash.** Byte-identical
matching (T0) needs no text at all, so two identical PNGs that nobody could
OCR still correctly match each other. Only the text-based tiers skip them.

`jarvis-dedup stats` breaks the store down by status.
