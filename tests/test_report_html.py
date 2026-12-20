"""Tests for the analysis rows, the text store and the HTML report."""

import json
import os
from pathlib import Path

import pytest
from test_pipeline import (
    INVOICE,
    INVOICE_EDITED,
    INVOICE_REFLOWED,
    UNRELATED,
    StubExtractor,
)

from jarvis_dedup import cli
from jarvis_dedup.config import Config
from jarvis_dedup.dedup import run_dedup
from jarvis_dedup.html_report import render_html
from jarvis_dedup.pipeline import scan
from jarvis_dedup.report import build_report
from jarvis_dedup.store import FingerprintStore, load_or_create_key
from jarvis_dedup.textstore import TextStore

FILES = {
    "invoice_original.txt": INVOICE,
    "invoice_copy.txt": INVOICE,
    "invoice_scan.png": INVOICE_REFLOWED,
    "invoice_v2.txt": INVOICE_EDITED,
    "notes.txt": UNRELATED,
}


def build(tmp_path: Path, with_text: bool):
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    for name, text in FILES.items():
        (input_dir / name).write_text(text, encoding="utf-8")

    config = Config(root=tmp_path)
    key = load_or_create_key(config.key_path)
    store = FingerprintStore(config.db_path, config.params, key)
    texts = TextStore(config.text_path) if with_text else None
    scan(config, store, key, StubExtractor(FILES, ocr={"invoice_scan.png"}),
         text_store=texts)

    result = run_dedup(list(store.files.values()), config.near_threshold,
                       config.params.num_perm, use_exact_jaccard=True)
    report = build_report(result, store.files, config.near_threshold,
                          config.params.num_perm, store.data["params"], "stub")
    return config, store, texts, report


# -- text store ------------------------------------------------------------
def test_text_store_roundtrip_and_permissions(tmp_path: Path):
    config, _, texts, _ = build(tmp_path, with_text=True)
    texts.save()

    assert config.text_path.exists()
    if os.name != "nt":
        # Windows has no POSIX mode bits; the file is covered by directory
        # ACLs there instead. See SECURITY.md.
        assert oct(config.text_path.stat().st_mode)[-3:] == "600"

    reloaded = TextStore(config.text_path).load()
    assert len(reloaded) == 5
    entry = reloaded.get("invoice_original.txt")
    assert "ACME Corporation" in entry["raw"]          # the real extracted text
    assert "acme corporation" in entry["normalized"]   # and its hashed form
    assert entry["truncated"] is False


def test_text_store_truncates_huge_documents(tmp_path: Path):
    store = TextStore(tmp_path / "t.json", max_chars=100)
    store.put("big.txt", "x" * 5000, "y" * 5000)
    entry = store.get("big.txt")
    assert len(entry["raw"]) == 100
    assert entry["raw_chars"] == 5000
    assert entry["truncated"] is True


def test_fingerprint_db_stays_text_free_even_with_text_capture(tmp_path: Path):
    """The whole point of keeping the two stores separate."""
    config, store, texts, _ = build(tmp_path, with_text=True)
    store.save()
    texts.save()

    db_raw = config.db_path.read_text(encoding="utf-8")
    for secret in ("ACME", "INV-4471", "Globex", "subscription"):
        assert secret not in db_raw
    # ...while the opt-in store does hold it.
    assert "ACME" in config.text_path.read_text(encoding="utf-8")


# -- analysis rows ---------------------------------------------------------
def test_file_rows_carry_every_tier_verdict(tmp_path: Path):
    _, _, _, report = build(tmp_path, with_text=False)
    rows = {r["file_id"]: r for r in report["files"]}
    assert len(rows) == 5

    original = rows["invoice_original.txt"]
    assert original["verdict"] == "byte_identical"
    assert original["percent"] == 100.0
    assert "invoice_copy.txt" in original["byte_group"]
    assert "invoice_scan.png" in original["content_group"]
    assert "invoice_v2.txt" in original["near_group"]

    v2 = rows["invoice_v2.txt"]
    assert v2["verdict"] == "near_duplicate"
    assert 95.0 <= v2["percent"] < 100.0
    assert v2["byte_group"] == []

    notes = rows["notes.txt"]
    assert notes["verdict"] == "unique"
    assert notes["duplicate_of"] == []
    # A unique file still reports its closest neighbour, for threshold tuning.
    assert notes["best_match"] is not None
    assert notes["best_match_percent"] < 95.0


def test_pair_scores_include_sub_threshold_near_misses(tmp_path: Path):
    _, _, _, report = build(tmp_path, with_text=False)
    pairs = report["pair_scores"]
    assert pairs, "expected scored pairs"
    # Descending by similarity, and both sides of the threshold are present.
    assert pairs == sorted(pairs, key=lambda p: -p["similarity"])
    assert any(p["above_threshold"] for p in pairs)
    assert any(not p["above_threshold"] for p in pairs)
    assert all("percent" in p and "method" in p for p in pairs)


# -- html ------------------------------------------------------------------
def test_html_without_text_says_so_and_embeds_none(tmp_path: Path):
    _, _, _, report = build(tmp_path, with_text=False)
    html = render_html(report, texts=None)

    assert "<!DOCTYPE html>" in html
    assert "No document text is embedded" in html
    assert "ACME" not in html
    assert '"texts": null' in html or '"texts":null' in html


def test_html_with_text_warns_and_embeds(tmp_path: Path):
    _, _, texts, report = build(tmp_path, with_text=True)
    html = render_html(report, texts=texts.data)

    assert "Contains extracted document text" in html
    assert "ACME" in html
    for file_id in FILES:
        assert file_id in html
    # group sections and the analysis payload are all present
    assert "T0 &middot; Byte-identical" in html
    assert "T1 &middot; Exact content duplicates" in html
    assert "Near misses" in html
    assert "window.__DEDUP__" in html


def test_html_escapes_markup_in_file_names_and_text(tmp_path: Path):
    """Names and text are attacker-controlled; neither may become live markup.

    The records are built directly rather than from files on disk: Windows
    forbids < and > in filenames, but a name like this can still reach the
    report from another platform, a database, or an archive member.
    """
    from jarvis_dedup.store import make_record

    nasty = "<img src=x onerror=alert(1)>.txt"
    payload_text = "hello world " * 50 + " </script><script>alert(2)</script>"

    config = Config(root=tmp_path)
    key = load_or_create_key(config.key_path)
    store = FingerprintStore(config.db_path, config.params, key).load()
    texts = TextStore(config.text_path)

    for name in (nasty, "twin.txt"):          # identical -> a group is rendered
        store.upsert(make_record(
            file_id=name, relative_path=name, file_name=name, size_bytes=600,
            mtime=1.0, file_sha256="d" * 64, status="ok",
            content_hash="e" * 64, minhash=list(range(128)),
            token_count=105, shingle_count=100, content_type="text/plain",
            parsers=["TXTParser"], ocr_used=False))
        texts.put(name, payload_text, payload_text, "d" * 64)
    store.save()

    result = run_dedup(list(store.iter_records()), 0.95, config.params.num_perm)
    report = build_report(result, store.files, 0.95, config.params.num_perm,
                          store.data["params"], "stub")
    html = render_html(report, texts=texts.data)

    start = html.index("window.__DEDUP__")
    end = html.index("</script>", start)
    payload, body = html[start:end], html[:start] + html[end:]

    # 1. the data is present in the embedded JSON ...
    assert nasty in payload
    assert "alert(2)" in payload
    # 2. ... but cannot terminate the <script> block, the only way out of a
    #    JavaScript string literal.
    assert "</script>" not in payload
    assert "<\\/script>" in payload
    # 3. and in the server-rendered group listing it is escaped text.
    assert report["byte_identical_groups"], "expected a group to render"
    assert "<img src=x" not in body
    assert "&lt;img src=x onerror=alert(1)&gt;.txt" in body


# -- cli -------------------------------------------------------------------
@pytest.fixture
def project(tmp_path: Path, monkeypatch):
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    for name, text in FILES.items():
        (input_dir / name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(
        cli, "TikaExtractor",
        lambda config: StubExtractor(FILES, ocr={"invoice_scan.png"}))
    monkeypatch.setattr(cli, "_LOG_PATH", None)
    return tmp_path


def test_cli_writes_html_by_default(project):
    assert cli.main(["--root", str(project), "run"]) == 0
    html = (project / "reports" / "latest.html").read_text(encoding="utf-8")
    assert "jarvis_dedup report" in html
    assert "No document text is embedded" in html
    assert not (project / "db" / "extracted_text.json").exists()


def test_cli_with_text_then_purge(project, monkeypatch, capsys):
    assert cli.main(["--root", str(project), "run", "--with-text"]) == 0
    text_path = project / "db" / "extracted_text.json"
    assert text_path.exists()
    assert "ACME" in (project / "reports" / "latest.html").read_text(encoding="utf-8")

    monkeypatch.setattr(cli, "_LOG_PATH", None)
    assert cli.main(["--root", str(project), "purge-text"]) == 0
    assert not text_path.exists()
    assert "deleted" in capsys.readouterr().out

    # Report regenerated after the purge no longer carries text.
    monkeypatch.setattr(cli, "_LOG_PATH", None)
    assert cli.main(["--root", str(project), "report"]) == 0
    assert "ACME" not in (project / "reports" / "latest.html").read_text(encoding="utf-8")


def test_cli_no_html_flag(project):
    assert cli.main(["--root", str(project), "run", "--no-html"]) == 0
    assert not (project / "reports" / "latest.html").exists()
    assert (project / "reports" / "latest.json").exists()


def test_json_report_carries_analysis_sections(project):
    assert cli.main(["--root", str(project), "run"]) == 0
    report = json.loads((project / "reports" / "latest.json").read_text())
    assert len(report["files"]) == 5
    assert report["pair_scores"]
    assert report["pair_scores_truncated"] is False


def test_stale_text_is_not_shown_after_a_file_changes(project, monkeypatch):
    """Regression: a changed file used to show its OLD text, silently.

    The text store persists across runs, so a later run without --with-text
    would happily embed text captured from an earlier version of the file.
    """
    assert cli.main(["--root", str(project), "run", "--with-text"]) == 0
    html = (project / "reports" / "latest.html").read_text(encoding="utf-8")
    assert "ACME" in html

    # Change one file; re-scan WITHOUT --with-text so its text is never refreshed.
    changed = project / "input" / "notes.txt"
    changed.write_text(UNRELATED + " SENTINEL-APPENDED", encoding="utf-8")
    monkeypatch.setattr(
        cli, "TikaExtractor",
        lambda config: StubExtractor(
            {**FILES, "notes.txt": UNRELATED + " SENTINEL-APPENDED"},
            ocr={"invoice_scan.png"}))
    monkeypatch.setattr(cli, "_LOG_PATH", None)
    assert cli.main(["--root", str(project), "run"]) == 0

    texts = json.loads((project / "db" / "extracted_text.json").read_text())["texts"]
    assert "SENTINEL-APPENDED" not in texts["notes.txt"]["raw"]  # store is stale

    # The stale entry's text is withheld from the report; the rest is kept.
    html = (project / "reports" / "latest.html").read_text(encoding="utf-8")
    assert "lorem0" not in html      # notes.txt text, withheld as stale
    assert "ACME" in html            # invoice text, still provably current
    assert "notes.txt" in html       # the file itself is still listed


def test_reconcile_classifies_fresh_and_stale(tmp_path: Path):
    store = TextStore(tmp_path / "t.json")
    store.put("a.txt", "A", "a", file_sha256="aaa")
    store.put("b.txt", "B", "b", file_sha256="bbb")
    store.put("c.txt", "C", "c")  # captured before digests were tracked
    records = {
        "a.txt": {"file_sha256": "aaa"},          # unchanged
        "b.txt": {"file_sha256": "CHANGED"},      # file was edited
        "c.txt": {"file_sha256": "ccc"},          # unprovable
    }
    fresh, stale = store.reconcile(records)
    assert set(fresh) == {"a.txt"}
    assert set(stale) == {"b.txt", "c.txt"}
