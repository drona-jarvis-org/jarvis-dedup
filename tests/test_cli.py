"""CLI wiring test: runs `jarvis-dedup run` with the Tika client swapped out."""

import json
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

FILES = {
    "invoice_original.txt": INVOICE,
    "invoice_copy.txt": INVOICE,
    "invoice_scan.png": INVOICE_REFLOWED,
    "invoice_v2.txt": INVOICE_EDITED,
    "notes.txt": UNRELATED,
}


@pytest.fixture
def project(tmp_path: Path, monkeypatch):
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    for name, text in FILES.items():
        (input_dir / name).write_text(text, encoding="utf-8")

    monkeypatch.setattr(
        cli, "TikaExtractor", lambda config: StubExtractor(FILES, ocr={"invoice_scan.png"})
    )
    # Logging is configured once per process; let each test start clean.
    monkeypatch.setattr(cli, "_LOG_PATH", None)
    return tmp_path


def test_run_writes_db_report_and_log(project, capsys):
    code = cli.main(["--root", str(project), "run"])
    assert code == 0

    out = capsys.readouterr().out
    assert "JARVIS DEDUP REPORT" in out
    assert "T2  NEAR DUPLICATES  >= 95%" in out

    db = json.loads((project / "db" / "fingerprints.json").read_text())
    assert len(db["files"]) == 5
    assert db["params"]["num_perm"] == 128

    report = json.loads((project / "reports" / "latest.json").read_text())
    assert report["totals"]["byte_identical_groups"] == 1
    assert report["totals"]["content_identical_groups"] == 1
    assert report["totals"]["near_duplicate_groups"] == 1
    assert report["totals"]["files_with_ocr"] == 1

    near = report["near_duplicate_groups"][0]
    assert {m["file_name"] for m in near["members"]} >= {
        "invoice_original.txt",
        "invoice_v2.txt",
    }

    logs = list((project / "logs").glob("run_*.log"))
    assert len(logs) == 1
    log_text = logs[0].read_text()
    assert "ACME" not in log_text and "8891-2210" not in log_text


def test_report_only_needs_no_tika(project, monkeypatch):
    assert cli.main(["--root", str(project), "scan"]) == 0

    def boom(_config):
        raise AssertionError("report must not contact Tika")

    monkeypatch.setattr(cli, "TikaExtractor", boom)
    monkeypatch.setattr(cli, "_LOG_PATH", None)
    assert cli.main(["--root", str(project), "report"]) == 0


def test_threshold_is_honoured(project, monkeypatch):
    assert cli.main(["--root", str(project), "scan"]) == 0
    monkeypatch.setattr(cli, "_LOG_PATH", None)
    assert cli.main(["--root", str(project), "report", "--threshold", "0.999"]) == 0
    report = json.loads((project / "reports" / "latest.json").read_text())
    assert report["totals"]["near_duplicate_groups"] == 0


def test_stats_command(project, capsys):
    assert cli.main(["--root", str(project), "scan"]) == 0
    capsys.readouterr()
    assert cli.main(["--root", str(project), "stats"]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["files"] == 5
    assert stats["ocr_files"] == 1
    assert stats["by_status"] == {"ok": 5}
