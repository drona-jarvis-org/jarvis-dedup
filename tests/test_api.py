"""The public API.

These tests exist to pin the surface a third party imports. Internals may be
rearranged freely; anything asserted here is a promise.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import jarvis_dedup
from jarvis_dedup import (
    Comparison,
    Deduper,
    compare_bytes,
    compare_files,
    compare_texts,
)
from jarvis_dedup.api import DISTINCT, IDENTICAL, NEAR_DUPLICATE, SAME_CONTENT
from jarvis_dedup.extract import Extraction

# Long enough to shingle meaningfully; repetition would collapse the shingle
# set and make similarity scores misleading.
BASE = " ".join(f"clause{i} states that party{i} shall deliver item{i}" for i in range(60))
ONE_EDIT = BASE.replace("item7 ", "widget7 ", 1)
UNRELATED = " ".join(f"lorem{i} ipsum{i} dolor{i}" for i in range(60))


class StubExtractor:
    """Canned text per file name, for both path and bytes entry points."""

    def __init__(self, mapping: dict[str, str], ocr: set[str] | None = None):
        self.mapping = mapping
        self.ocr = ocr or set()

    def _make(self, name: str) -> Extraction:
        return Extraction(
            text=self.mapping.get(name, ""),
            content_type="image/png" if name in self.ocr else "text/plain",
            ocr_used=name in self.ocr,
        )

    def extract(self, path: Path) -> Extraction:
        return self._make(path.name)

    def extract_bytes(self, data: bytes, name: str = "document") -> Extraction:
        return self._make(name)


# ---------------------------------------------------------------- compare_texts
def test_identical_text_is_same_content():
    result = compare_texts(BASE, BASE)
    assert isinstance(result, Comparison)
    assert result.tier == SAME_CONTENT


def test_a_single_edit_stays_near_duplicate_at_the_default_threshold():
    result = compare_texts(BASE, ONE_EDIT)
    assert result.tier == NEAR_DUPLICATE
    assert 0.95 <= result.similarity < 1.0


def test_unrelated_text_is_distinct():
    result = compare_texts(BASE, UNRELATED)
    assert result.tier == DISTINCT
    assert result.similarity == 0.0


def test_threshold_is_what_decides_near_versus_distinct():
    """The same pair, two thresholds, two verdicts - nothing else changed."""
    assert compare_texts(BASE, ONE_EDIT, threshold=0.99).tier == DISTINCT
    assert compare_texts(BASE, ONE_EDIT, threshold=0.50).tier == NEAR_DUPLICATE


def test_formatting_differences_do_not_matter():
    """Normalisation is why a PDF and a DOCX of one document match."""
    reflowed = BASE.upper().replace(" ", "\n")
    assert compare_texts(BASE, reflowed).tier == SAME_CONTENT


def test_comparison_is_truthy_only_when_it_is_a_duplicate():
    assert bool(compare_texts(BASE, BASE)) is True
    assert bool(compare_texts(BASE, UNRELATED)) is False


def test_empty_text_is_distinct_and_says_why():
    result = compare_texts("", BASE)
    assert result.tier == DISTINCT
    assert "no comparable text" in result.note


def test_approx_scores_without_shingle_sets():
    """--approx has an API twin, and it still lands in the right tier."""
    assert compare_texts(BASE, BASE, approx=True).tier == SAME_CONTENT
    assert compare_texts(BASE, UNRELATED, approx=True).tier == DISTINCT


def test_comparison_is_immutable():
    result = compare_texts(BASE, BASE)
    with pytest.raises(AttributeError):
        result.tier = "tampered"  # type: ignore[misc]


# ---------------------------------------------------------------- compare_files
def test_compare_files_detects_byte_identical(tmp_path):
    a = tmp_path / "a.txt"
    a.write_text(BASE, encoding="utf-8")
    b = tmp_path / "b.txt"
    b.write_text(BASE, encoding="utf-8")
    stub = StubExtractor({"a.txt": BASE, "b.txt": BASE})

    result = compare_files(a, b, extractor=stub)
    assert result.tier == IDENTICAL
    assert result.same_bytes is True


def test_compare_files_is_format_blind(tmp_path):
    """Different bytes, different extension, same text -> same-content."""
    pdf = tmp_path / "contract.pdf"
    pdf.write_bytes(b"%PDF-1.7 totally different container bytes")
    docx = tmp_path / "contract.docx"
    docx.write_bytes(b"PK\x03\x04 a zip, not a pdf")
    stub = StubExtractor({"contract.pdf": BASE, "contract.docx": BASE})

    result = compare_files(pdf, docx, extractor=stub)
    assert result.tier == SAME_CONTENT
    assert result.same_bytes is False
    assert result.same_content is True


def test_compare_files_reports_ocr(tmp_path):
    scan = tmp_path / "scan.png"
    scan.write_bytes(b"\x89PNG fake")
    text = tmp_path / "typed.txt"
    text.write_text(BASE, encoding="utf-8")
    stub = StubExtractor({"scan.png": BASE, "typed.txt": BASE}, ocr={"scan.png"})

    assert compare_files(scan, text, extractor=stub).ocr_used is True


def test_compare_files_writes_nothing(tmp_path):
    """The headline privacy promise of the one-shot API."""
    a = tmp_path / "a.txt"
    a.write_text(BASE, encoding="utf-8")
    b = tmp_path / "b.txt"
    b.write_text(UNRELATED, encoding="utf-8")
    before = {p for p in tmp_path.rglob("*")}

    compare_files(a, b, extractor=StubExtractor({"a.txt": BASE, "b.txt": UNRELATED}))

    assert {p for p in tmp_path.rglob("*")} == before, (
        "compare_files created a file; it must persist nothing"
    )


def test_each_call_uses_a_fresh_key():
    """Two runs of the same comparison must not be correlatable.

    Asserting os.urandom is random would prove nothing. What matters is that
    the *fingerprints* differ between calls: if the key were fixed, or drawn
    from the corpus store, someone holding output from two separate runs
    could tell they concerned the same document. They cannot.
    """
    from jarvis_dedup.api import _ephemeral_key, _prepare
    from jarvis_dedup.fingerprint import Permutations

    perms = Permutations.build(128, 1)
    first = _prepare(BASE, _ephemeral_key(), perms, 5)
    second = _prepare(BASE, _ephemeral_key(), perms, 5)

    assert first.fingerprint.content_hash != second.fingerprint.content_hash
    assert first.shingle_hashes != second.shingle_hashes
    # ...yet the verdict is unchanged, because both sides share one key.
    assert compare_texts(BASE, BASE).tier == SAME_CONTENT


def test_compare_bytes_needs_no_filesystem():
    stub = StubExtractor({"left": BASE, "right": BASE})
    result = compare_bytes(b"one", b"two", extractor=stub)
    assert result.tier == SAME_CONTENT
    assert result.same_bytes is False


# ---------------------------------------------------------------- Deduper
@pytest.fixture
def corpus(tmp_path):
    """A workspace with three documents: a pair and an outlier."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "original.txt").write_text(BASE, encoding="utf-8")
    (docs / "edited.txt").write_text(ONE_EDIT, encoding="utf-8")
    (docs / "other.txt").write_text(UNRELATED, encoding="utf-8")
    stub = StubExtractor({
        "original.txt": BASE, "edited.txt": ONE_EDIT, "other.txt": UNRELATED,
    })
    return tmp_path, docs, stub


def _deduper(tmp_path, stub, **kw):
    import os

    os.environ["JARVIS_DEDUP_ROOT"] = str(tmp_path)
    return Deduper(store=str(tmp_path / "fp.json"), root=str(tmp_path),
                   extractor=stub, **kw)


def test_deduper_indexes_and_counts(corpus):
    tmp_path, docs, stub = corpus
    with _deduper(tmp_path, stub) as dd:
        stats = dd.add_folder(docs)
        assert stats.fingerprinted == 3
        assert len(dd) == 3


def test_find_similar_ranks_identical_above_near(corpus):
    tmp_path, docs, stub = corpus
    with _deduper(tmp_path, stub) as dd:
        dd.add_folder(docs)
        hits = dd.find_similar(docs / "original.txt")

    assert hits, "the query document is itself in the corpus; it must match"
    assert hits[0].tier in (IDENTICAL, SAME_CONTENT)
    assert all(h.similarity >= 0.95 for h in hits)
    assert "other.txt" not in [Path(h.path).name for h in hits]


def test_find_similar_does_not_index_the_query(corpus):
    """Asking a question must not change the answer to the next one."""
    tmp_path, docs, stub = corpus
    outside = tmp_path / "outside.txt"
    outside.write_text(BASE, encoding="utf-8")
    stub.mapping["outside.txt"] = BASE

    with _deduper(tmp_path, stub) as dd:
        dd.add_folder(docs)
        before = len(dd)
        dd.find_similar(outside)
        assert len(dd) == before


def test_find_similar_accepts_plain_text(corpus):
    tmp_path, docs, stub = corpus
    with _deduper(tmp_path, stub) as dd:
        dd.add_folder(docs)
        assert dd.find_similar(BASE), "text query should match the indexed copy"
        assert not dd.find_similar("nothing like the corpus at all")


def test_deduper_groups_the_corpus(corpus):
    tmp_path, docs, stub = corpus
    with _deduper(tmp_path, stub) as dd:
        dd.add_folder(docs)
        result = dd.groups()
    assert len(result.near_duplicate) == 1
    assert len(result.near_duplicate[0].members) == 2


def test_add_folder_does_not_prune_other_folders(corpus):
    """The CLI prunes; a library caller assembling a corpus must not."""
    tmp_path, docs, stub = corpus
    second = tmp_path / "more"
    second.mkdir()
    (second / "extra.txt").write_text(UNRELATED + " tail", encoding="utf-8")
    stub.mapping["extra.txt"] = UNRELATED + " tail"

    with _deduper(tmp_path, stub) as dd:
        dd.add_folder(docs)
        dd.add_folder(second)
        assert len(dd) == 4, "indexing a second folder dropped the first"


def test_deduper_is_a_context_manager_that_persists(corpus):
    tmp_path, docs, stub = corpus
    with _deduper(tmp_path, stub) as dd:
        dd.add_folder(docs)
    with _deduper(tmp_path, stub) as reopened:
        assert len(reopened) == 3, "the store did not survive close()"


# ---------------------------------------------------------------- surface
def test_package_exports_the_documented_names():
    for name in ("compare_files", "compare_texts", "compare_bytes",
                 "Deduper", "Comparison", "Match"):
        assert name in jarvis_dedup.__all__
        assert hasattr(jarvis_dedup, name)


def test_comparison_tiers_are_the_documented_four():
    assert {IDENTICAL, SAME_CONTENT, NEAR_DUPLICATE, DISTINCT} == {
        "identical", "same-content", "near-duplicate", "distinct",
    }


# ------------------------------------------------- sources + no-download path
class _CountingSource:
    """A source that records every read, so skipped downloads are visible."""

    scheme = "fake"
    BODY = b"a contract clause repeated " * 200

    def __init__(self, items):
        self._items = items
        self.downloads: list[str] = []

    def list(self):
        return iter(self._items)

    def read(self, item):
        self.downloads.append(item.key)
        return self.BODY if item.key != "other.txt" else b"something else"

    def open(self, item):  # pragma: no cover - read() is what Deduper uses
        raise NotImplementedError

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


def _graph_like_items():
    from jarvis_dedup.sources import SourceItem

    same = "quickxor:aaaa"
    return [
        SourceItem(key="original.txt", name="original.txt", size=99,
                   content_hash=same, version="v1"),
        SourceItem(key="copy.txt", name="copy.txt", size=99,
                   content_hash=same, version="v1"),
        SourceItem(key="other.txt", name="other.txt", size=20,
                   content_hash="quickxor:bbbb", version="v1"),
    ]


def test_a_source_hash_avoids_downloading_the_twin(tmp_path):
    """The claim that makes tenant-scale scanning affordable.

    When a source vouches that two items have the same content hash, the
    second must not be transferred. On a large SharePoint tenant this is
    most of the duplicates for none of the egress - so if it ever silently
    stops working, the feature is pointless rather than merely slower.
    """
    source = _CountingSource(_graph_like_items())
    with _deduper(tmp_path, StubExtractor({})) as dd:
        dd.extractor = StubExtractor({
            "original.txt": BASE, "other.txt": UNRELATED,
        })
        indexed = dd.add_source(source)

    assert indexed == 3
    assert source.downloads == ["original.txt", "other.txt"]
    assert "copy.txt" not in source.downloads


def test_the_untransferred_twin_still_gets_the_right_fingerprint(tmp_path):
    source = _CountingSource(_graph_like_items())
    with _deduper(tmp_path, StubExtractor({})) as dd:
        dd.extractor = StubExtractor({
            "original.txt": BASE, "other.txt": UNRELATED,
        })
        dd.add_source(source)
        records = {r["file_name"]: r for r in dd._store.ok_records()}

    assert records["copy.txt"]["content_hash"] == records["original.txt"]["content_hash"]
    assert records["copy.txt"]["minhash"] == records["original.txt"]["minhash"]
    assert records["other.txt"]["content_hash"] != records["original.txt"]["content_hash"]


def test_a_skipped_download_says_so_in_the_record(tmp_path):
    """A reader must be able to tell an inherited row from an extracted one."""
    source = _CountingSource(_graph_like_items())
    with _deduper(tmp_path, StubExtractor({})) as dd:
        dd.extractor = StubExtractor({"original.txt": BASE, "other.txt": UNRELATED})
        dd.add_source(source)
        records = {r["file_name"]: r for r in dd._store.ok_records()}

    assert records["copy.txt"]["extracted"] is False
    assert records["copy.txt"]["source_hash"] == "quickxor:aaaa"
    assert records["original.txt"].get("extracted") is not False


def test_unchanged_items_are_not_refetched(tmp_path):
    """The version token is what makes a re-scan cheap."""
    items = _graph_like_items()
    with _deduper(tmp_path, StubExtractor({})) as dd:
        dd.extractor = StubExtractor({"original.txt": BASE, "other.txt": UNRELATED})
        dd.add_source(_CountingSource(items))

    second = _CountingSource(items)
    with _deduper(tmp_path, StubExtractor({})) as dd:
        dd.extractor = StubExtractor({"original.txt": BASE, "other.txt": UNRELATED})
        indexed = dd.add_source(second)

    assert indexed == 0, "nothing changed, so nothing should be re-indexed"
    assert second.downloads == [], "an unchanged corpus must transfer nothing"


def test_a_long_text_query_is_not_mistaken_for_a_path(corpus):
    """Regression: find_similar(text) raised OSError on Python 3.10-3.13.

    Telling a path from text with `Path(x).is_file()` is unsafe for
    arbitrary text: past the filesystem's name limit it raises
    ENAMETOOLONG instead of answering False. Python 3.14 swallows it,
    which is exactly why this escaped local testing and failed on every
    CI runner.
    """
    tmp_path, docs, stub = corpus
    enormous = BASE * 20  # far beyond any filesystem's name limit

    with _deduper(tmp_path, stub) as dd:
        dd.add_folder(docs)
        dd.find_similar(enormous)          # must not raise
        assert dd.find_similar(BASE)       # and must still match


@pytest.mark.parametrize("text", [
    "a" * 5000,                    # too long to be a name
    "line one\nline two",          # newlines never appear in a path
    "",                            # empty
])
def test_text_that_cannot_be_a_path_is_treated_as_text(text):
    from jarvis_dedup.api import _as_existing_file

    assert _as_existing_file(text) is None


def test_a_real_path_is_still_recognised(tmp_path):
    from jarvis_dedup.api import _as_existing_file

    real = tmp_path / "doc.txt"
    real.write_text("hello", encoding="utf-8")
    assert _as_existing_file(str(real)) == real
    assert _as_existing_file(real) == real
    assert _as_existing_file(tmp_path / "missing.txt") is None
