"""Tests for the configuration layer: defaults, file, environment, precedence."""

from pathlib import Path

import pytest

from jarvis_dedup.config import ENV_VARS, Config, FingerprintParams, TikaConfig


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Config reads the real environment; isolate every test from it."""
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_defaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = Config.from_env()
    assert cfg.near_threshold == 0.95
    assert cfg.max_file_mb == 200
    assert cfg.lsh_min_files == 500
    assert cfg.params.shingle_size == 5
    assert cfg.tika.url == "http://localhost:9998"
    assert all(v == "default" for v in cfg.sources.values())


def test_environment_overrides_defaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JARVIS_DEDUP_THRESHOLD", "0.80")
    monkeypatch.setenv("JARVIS_DEDUP_MAX_FILE_MB", "42")
    monkeypatch.setenv("JARVIS_DEDUP_FOLLOW_SYMLINKS", "true")
    cfg = Config.from_env()
    assert cfg.near_threshold == 0.80          # coerced to float
    assert cfg.max_file_mb == 42               # coerced to int
    assert cfg.follow_symlinks is True         # coerced to bool
    assert cfg.sources["near_threshold"] == "env:JARVIS_DEDUP_THRESHOLD"


def test_config_file_overrides_defaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "jarvis-dedup.toml").write_text(
        '[tool.jarvis_dedup]\nnear_threshold = 0.70\nmax_file_mb = 7\n')
    cfg = Config.from_env()
    assert cfg.near_threshold == 0.70
    assert cfg.max_file_mb == 7
    assert cfg.sources["near_threshold"].startswith("file:")


def test_environment_beats_config_file(tmp_path, monkeypatch):
    """The documented precedence: env > file > default."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "jarvis-dedup.toml").write_text(
        '[tool.jarvis_dedup]\nnear_threshold = 0.70\nmax_file_mb = 7\n')
    monkeypatch.setenv("JARVIS_DEDUP_THRESHOLD", "0.99")
    cfg = Config.from_env()
    assert cfg.near_threshold == 0.99          # env wins
    assert cfg.max_file_mb == 7                # file still applies
    assert cfg.sources["near_threshold"] == "env:JARVIS_DEDUP_THRESHOLD"
    assert cfg.sources["max_file_mb"].startswith("file:")


def test_explicit_config_path_is_used(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    other = tmp_path / "elsewhere.toml"
    other.write_text('[tool.jarvis_dedup]\nmax_file_mb = 123\n')
    assert Config.from_env(other).max_file_mb == 123


def test_broken_config_file_is_ignored_not_fatal(tmp_path, monkeypatch):
    """A bad file must not stop a scheduled run."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "jarvis-dedup.toml").write_text("this is not : valid toml [[[")
    cfg = Config.from_env()
    assert cfg.near_threshold == 0.95


def test_nested_sections_reach_tika_and_fingerprint(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "jarvis-dedup.toml").write_text(
        '[tool.jarvis_dedup.tika]\nocr_language = "eng+hin"\npdf_ocr_dpi = 400\n'
        '[tool.jarvis_dedup.fingerprint]\nshingle_size = 3\n')
    cfg = Config.from_env()
    assert cfg.tika.ocr_language == "eng+hin"
    assert cfg.tika.pdf_ocr_dpi == 400
    assert cfg.params.shingle_size == 3


def test_tika_env_overrides(monkeypatch):
    monkeypatch.setenv("JARVIS_DEDUP_OCR_PSM", "11")
    monkeypatch.setenv("JARVIS_DEDUP_PDF_OCR_DPI", "600")
    monkeypatch.setenv("JARVIS_DEDUP_PDF_SORT_BY_POSITION", "false")
    tika = TikaConfig.from_env()
    assert tika.ocr_page_seg_mode == "11"
    assert tika.pdf_ocr_dpi == 600
    assert tika.pdf_sort_by_position is False
    assert tika.headers()["X-Tika-OCRpageSegMode"] == "11"


def test_fingerprint_env_overrides(monkeypatch):
    monkeypatch.setenv("JARVIS_DEDUP_SHINGLE_SIZE", "3")
    monkeypatch.setenv("JARVIS_DEDUP_STORE_SHINGLE_HASHES", "false")
    params = FingerprintParams.from_env()
    assert params.shingle_size == 3
    assert params.store_shingle_hashes is False


def test_store_dsn_relative_path_resolves_against_root(tmp_path):
    cfg = Config(root=tmp_path, store_dsn="db/fp.json")
    assert cfg.store_dsn == str(tmp_path / "db/fp.json")


def test_store_dsn_with_scheme_is_left_alone(tmp_path):
    cfg = Config(root=tmp_path, store_dsn="sqlite:///var/lib/fp.db")
    assert cfg.store_dsn == "sqlite:///var/lib/fp.db"


def test_db_path_property_is_backwards_compatible(tmp_path):
    """0.1.0 exposed db_path; it must keep working."""
    cfg = Config(root=tmp_path)
    assert cfg.db_path == tmp_path / "db/fingerprints.json"
    cfg.db_path = tmp_path / "other.json"
    assert cfg.store_dsn == str(tmp_path / "other.json")


def test_effective_covers_every_setting(tmp_path):
    effective = Config(root=tmp_path).effective()
    for key in ("root", "input_dir", "store_dsn", "near_threshold",
                "lsh_min_files", "tika.url", "fingerprint.shingle_size"):
        assert key in effective


def test_every_env_var_is_documented():
    """ENV_VARS is what `config --env` prints; it must not drift from the code."""
    import re

    source = Path(__file__).parent.parent / "src/jarvis_dedup"
    used: set[str] = set()
    for path in source.rglob("*.py"):
        text = path.read_text(encoding="utf-8")   # not the Windows default
        used.update(re.findall(r"JARVIS_DEDUP_[A-Z0-9_]+", text))
    undocumented = used - set(ENV_VARS)
    assert not undocumented, f"undocumented environment variables: {undocumented}"


def test_documented_env_vars_appear_in_the_docs():
    doc = (Path(__file__).parent.parent / "docs/configuration.md").read_text()
    missing = [name for name in ENV_VARS if name not in doc]
    assert not missing, f"env vars missing from docs/configuration.md: {missing}"


# -- the CLI surface -------------------------------------------------------
def test_config_command_runs(tmp_path, monkeypatch, capsys):
    """Regression: `config --env` once crashed on a missing import."""
    from jarvis_dedup import cli

    monkeypatch.setattr(cli, "_LOG_PATH", None)
    assert cli.main(["--root", str(tmp_path), "config"]) == 0
    out = capsys.readouterr().out
    assert "effective configuration" in out
    assert "near_threshold" in out
    # Both registries are reported: the fingerprint store and the text store
    # are separately pluggable, and `config` must say so for each.
    assert "fingerprint store backends" in out
    assert "text store backends" in out


def test_config_env_command_lists_every_variable(tmp_path, monkeypatch, capsys):
    from jarvis_dedup import cli

    monkeypatch.setattr(cli, "_LOG_PATH", None)
    monkeypatch.setenv("JARVIS_DEDUP_THRESHOLD", "0.9")
    assert cli.main(["--root", str(tmp_path), "config", "--env"]) == 0
    out = capsys.readouterr().out
    for name in ENV_VARS:
        assert name in out
    assert "* JARVIS_DEDUP_THRESHOLD" in out      # marked as set


def test_version_flag(capsys):
    from jarvis_dedup import __version__, cli

    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_toml_parser_is_available_on_every_supported_python():
    """Regression: Python 3.10 has no tomllib, which silently disabled
    config files until the `tomli` backport was declared as a dependency."""
    from jarvis_dedup import config as config_module

    assert config_module.tomllib is not None, (
        "no TOML parser available - config files would be silently ignored"
    )
