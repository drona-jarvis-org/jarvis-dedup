"""End-to-end pipeline test with a stub Tika extractor.

The stub stands in for the Tika Server so the suite runs without Java/Docker.
Everything downstream of extraction is the real code path.
"""

import json
from pathlib import Path

import pytest

from jarvis_dedup.config import Config, FingerprintParams, TikaConfig
from jarvis_dedup.dedup import run_dedup
from jarvis_dedup.extract import Extraction
from jarvis_dedup.pipeline import discover_files, scan
from jarvis_dedup.report import build_report, render_text
from jarvis_dedup.store import FingerprintStore, load_or_create_key


def _invoice(lines: int = 60, changed_line: int | None = None) -> str:
    """A realistic multi-line invoice (~450 tokens).

    Documents must be long enough for a single-word edit to stay above 0.95:
    with 5-word shingles one edited word perturbs 5 shingles, so a 450-token
    document tolerates roughly two word-level edits at that threshold.
    """
    head = (
        "ACME Corporation Invoice INV-4471 dated 12 March 2026.\n"
        "Bill to: Globex Industries, 221 Harbour Road, Singapore 049315.\n"
        "Payment terms net 30. Remit to account 8891-2210.\n"
    )
    body = []
    for i in range(lines):
        quantity = 2 if i == changed_line else 1
        body.append(
            f"Line {i:03d}: platform subscription tier {i}, "
            f"quantity {quantity}, unit price {100 + i}.00 USD, tax 18 percent."
        )
    tail = "Total due 72000.00 USD. Thank you for your business."
    return head + "\n".join(body) + "\n" + tail


INVOICE = _invoice()
# Same words, different punctuation / case / whitespace -> exact content dup.
INVOICE_REFLOWED = INVOICE.upper().replace(" ", "\n").replace(".", " . ")
# One quantity changed on one line -> near duplicate, above 0.95.
INVOICE_EDITED = _invoice(changed_line=17)
UNRELATED = " ".join(f"lorem{i} ipsum{i} dolor{i}" for i in range(200))


class StubExtractor:
    """Returns canned text per file name; records what it was asked for."""

    def __init__(self, mapping: dict[str, str], ocr: set[str] | None = None):
        self.mapping = mapping
        self.ocr = ocr or set()
        self.calls: list[str] = []

    def version(self) -> str:
        return "Apache Tika 2.9.2 (stub)"

    def ocr_available(self) -> bool:
        return True

    def extract(self, path: Path) -> Extraction:
        self.calls.append(path.name)
        return Extraction(
            text=self.mapping.get(path.name, ""),
            content_type="image/png" if path.name in self.ocr else "text/plain",
            parsers=["TesseractOCRParser"] if path.name in self.ocr else ["TXTParser"],
            ocr_used=path.name in self.ocr,
        )


@pytest.fixture
def project(tmp_path: Path):
    files = {
        "invoice_original.txt": INVOICE,
        "invoice_copy.txt": INVOICE,              # byte-identical
        "invoice_scan.png": INVOICE_REFLOWED,     # OCR, exact content dup
        "invoice_v2.txt": INVOICE_EDITED,         # near duplicate
        "notes.txt": UNRELATED,
    }
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    for name, text in files.items():
        # The .png holds text bytes: extraction is stubbed, bytes only need to differ.
        (input_dir / name).write_text(text, encoding="utf-8")

    config = Config(
        root=tmp_path,
        tika=TikaConfig(url="http://stub"),
    )
    key = load_or_create_key(config.key_path)
    store = FingerprintStore(config.db_path, config.params, key).load()
    extractor = StubExtractor(files, ocr={"invoice_scan.png"})
    return config, store, key, extractor


def test_discover_skips_hidden_and_marker_files(tmp_path: Path):
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / ".hidden").write_text("h")
    (tmp_path / ".gitkeep").write_text("")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.txt").write_text("b")
    assert [p.name for p in discover_files(tmp_path)] == ["a.txt", "b.txt"]


def test_end_to_end_grouping(project):
    config, store, key, extractor = project
    stats = scan(config, store, key, extractor)
    store.save()

    assert stats.discovered == 5
    assert stats.fingerprinted == 5
    assert stats.ocr_files == 1

    result = run_dedup(
        list(store.ok_records()),
        threshold=config.near_threshold,
        num_perm=config.params.num_perm,
        use_exact_jaccard=True,
    )

    assert [g.members for g in result.byte_identical] == [
        ["invoice_copy.txt", "invoice_original.txt"]
    ]
    # The OCR'd image joins the exact-content group despite different bytes.
    assert [g.members for g in result.content_identical] == [
        ["invoice_copy.txt", "invoice_original.txt", "invoice_scan.png"]
    ]
    near = result.near_duplicate
    assert len(near) == 1
    assert "invoice_v2.txt" in near[0].members
    assert "notes.txt" not in near[0].members

    report = build_report(
        result, store.files, config.near_threshold, config.params.num_perm,
        store.data["params"], "stub",
    )
    text = render_text(report)
    assert "invoice_v2.txt" in text
    assert report["totals"]["files_with_ocr"] == 1


def test_db_stores_no_plaintext(project):
    config, store, key, extractor = project
    scan(config, store, key, extractor)
    store.save()

    raw = config.db_path.read_text(encoding="utf-8")
    for secret in ("ACME", "acme", "INV-4471", "8891-2210", "subscription", "lorem"):
        assert secret not in raw, f"{secret!r} leaked into the fingerprint db"

    record = store.get("invoice_original.txt")
    assert set(record) >= {"content_hash", "minhash", "file_sha256", "token_count"}
    assert len(record["content_hash"]) == 64
    assert len(record["minhash"]) == config.params.num_perm


def test_rescan_reuses_fingerprints_and_prunes(project):
    config, store, key, extractor = project
    scan(config, store, key, extractor)
    extractor.calls.clear()

    stats = scan(config, store, key, extractor)
    assert stats.reused == 5
    assert extractor.calls == []  # nothing re-extracted

    (config.input_dir / "notes.txt").unlink()
    stats = scan(config, store, key, extractor)
    assert stats.pruned == 1
    assert store.get("notes.txt") is None


def test_changed_file_is_reextracted(project):
    config, store, key, extractor = project
    scan(config, store, key, extractor)
    before = store.get("notes.txt")["content_hash"]

    (config.input_dir / "notes.txt").write_text(UNRELATED + " appended tail", encoding="utf-8")
    extractor.mapping["notes.txt"] = UNRELATED + " appended tail"
    extractor.calls.clear()
    scan(config, store, key, extractor)

    assert extractor.calls == ["notes.txt"]
    assert store.get("notes.txt")["content_hash"] != before


def test_store_rejects_param_drift(project, tmp_path):
    config, store, key, extractor = project
    scan(config, store, key, extractor)
    store.save()

    drifted = FingerprintStore(
        config.db_path, FingerprintParams(shingle_size=7), key
    )
    with pytest.raises(ValueError, match="different fingerprint params"):
        drifted.load()


def test_store_rejects_foreign_key(project):
    config, store, key, extractor = project
    scan(config, store, key, extractor)
    store.save()

    other = FingerprintStore(config.db_path, config.params, b"\xff" * 32)
    with pytest.raises(ValueError, match="different HMAC key"):
        other.load()


def test_empty_and_unparseable_files_are_recorded(tmp_path: Path):
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    (input_dir / "zero.txt").write_text("")
    (input_dir / "blank_scan.png").write_text("binary-ish bytes")

    config = Config(root=tmp_path)
    key = load_or_create_key(config.key_path)
    store = FingerprintStore(config.db_path, config.params, key)
    extractor = StubExtractor({"blank_scan.png": "   \n\t  "}, ocr={"blank_scan.png"})

    stats = scan(config, store, key, extractor)
    assert stats.fingerprinted == 0
    assert stats.empty == 2
    assert store.get("zero.txt")["status"] == "empty"
    assert store.get("blank_scan.png")["status"] == "empty_text"
    # Files with no text never enter grouping.
    assert list(store.ok_records()) == []


def test_db_is_valid_json_and_stable(project):
    config, store, key, extractor = project
    scan(config, store, key, extractor)
    store.save()
    first = json.loads(config.db_path.read_text())
    store.save()
    second = json.loads(config.db_path.read_text())
    assert first["files"] == second["files"]
    assert first["schema_version"] == 1


def test_byte_identical_detected_without_any_text(tmp_path: Path):
    """An image that OCR could not read is still a duplicate of its own copy.

    Regression: files whose extraction yielded no text used to be filtered out
    before grouping, so two identical un-OCR'd scans were reported as unique.
    """
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    blob = b"\x89PNG\r\n\x1a\n" + b"pretend-image-bytes" * 50
    (input_dir / "scan.png").write_bytes(blob)
    (input_dir / "scan copy.png").write_bytes(blob)
    (input_dir / "other.png").write_bytes(blob + b"different")

    config = Config(root=tmp_path)
    key = load_or_create_key(config.key_path)
    store = FingerprintStore(config.db_path, config.params, key)
    # No OCR available -> Tika returns nothing for every image.
    extractor = StubExtractor({}, ocr={"scan.png", "scan copy.png", "other.png"})

    stats = scan(config, store, key, extractor)
    assert stats.fingerprinted == 0
    assert list(store.ok_records()) == []

    result = run_dedup(
        list(store.files.values()),
        threshold=config.near_threshold,
        num_perm=config.params.num_perm,
    )
    assert [g.members for g in result.byte_identical] == [["scan copy.png", "scan.png"]]
    assert result.content_identical == []
    assert result.near_duplicate == []

    report = build_report(
        result, store.files, config.near_threshold, config.params.num_perm,
        store.data["params"], "stub",
    )
    assert report["totals"]["files_without_text"] == 3
    assert "yielded NO text" in render_text(report)


def test_tika_settings_id_changes_with_ocr_settings():
    from jarvis_dedup.config import TikaConfig
    base = TikaConfig()
    assert base.settings_id() == TikaConfig().settings_id()
    assert base.settings_id() != TikaConfig(ocr_page_seg_mode="11").settings_id()
    assert base.settings_id() != TikaConfig(ocr_language="eng+deu").settings_id()


def test_page_seg_mode_header_only_sent_when_set():
    from jarvis_dedup.config import TikaConfig
    assert "X-Tika-OCRpageSegMode" not in TikaConfig().headers()
    assert TikaConfig(ocr_page_seg_mode="11").headers()["X-Tika-OCRpageSegMode"] == "11"


def test_settings_id_does_not_block_reporting(tmp_path: Path):
    """Reporting never re-extracts, so OCR settings must not gate it."""
    from jarvis_dedup.config import FingerprintParams
    built_with = FingerprintParams(tika_settings_id="aaaaaaaaaaaa")
    reading_with = FingerprintParams(tika_settings_id="zzzzzzzzzzzz")
    assert reading_with.incompatible_with(built_with.to_dict()) == []

    # ...but a genuine fingerprint-affecting change still blocks.
    drifted = FingerprintParams(shingle_size=7, tika_settings_id="aaaaaaaaaaaa")
    assert drifted.incompatible_with(built_with.to_dict()) == ["shingle_size"]
