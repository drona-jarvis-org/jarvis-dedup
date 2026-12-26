"""The extracted-text store, across every shipped backend.

This is the one subsystem that writes document text to disk, so the tests
care about two things a normal store would not:

  * every backend must behave identically through the facade, since the
    privacy-relevant logic (truncation, digest binding) lives there
  * `delete()` must genuinely remove the text, including any sidecar a
    backend leaves behind — it backs `purge-text`, which is a privacy
    control, not a convenience
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from jarvis_dedup.textstore import (
    DEFAULT_MAX_CHARS,
    TextBackend,
    TextStore,
    available_text_backends,
    open_text_backend,
    parse_text_dsn,
    register_text_backend,
)

BACKENDS = ["json", "sqlite"]


def _dsn(kind: str, tmp_path: Path) -> str:
    return f"{kind}://{tmp_path / ('texts.json' if kind == 'json' else 'texts.db')}"


@pytest.fixture(params=BACKENDS)
def store(request, tmp_path: Path) -> TextStore:
    return TextStore(_dsn(request.param, tmp_path))


# ---------------------------------------------------------------------------
# DSN resolution
# ---------------------------------------------------------------------------
def test_bare_path_picks_a_backend_by_extension():
    assert parse_text_dsn("db/extracted_text.json")[0] == "json"
    assert parse_text_dsn("db/texts.db")[0] == "sqlite"
    assert parse_text_dsn("db/texts.sqlite3")[0] == "sqlite"
    # Unknown extension falls back to the readable default rather than failing.
    assert parse_text_dsn("db/texts.unknown")[0] == "json"


def test_explicit_scheme_wins_over_extension():
    scheme, base, _ = parse_text_dsn("sqlite:///tmp/texts.json")
    assert scheme == "sqlite"
    assert base == "sqlite:///tmp/texts.json"


def test_query_options_are_split_out():
    scheme, base, options = parse_text_dsn("json:///tmp/t.json?max_chars=10")
    assert scheme == "json"
    assert "?" not in base
    assert options == {"max_chars": "10"}


def test_both_backends_are_registered():
    assert {"json", "sqlite"} <= set(available_text_backends())


def test_unknown_scheme_names_the_alternatives():
    with pytest.raises(ValueError, match="no text-store backend registered"):
        open_text_backend("nosuchscheme://host/db")


def test_a_custom_backend_can_be_registered():
    class MemoryBackend(TextBackend):
        scheme = "memory"
        store: dict[str, dict] = {}

        def load(self):
            return dict(self.store)

        def save(self, data):
            type(self).store = dict(data)

        def delete(self):
            type(self).store = {}
            return True

        def exists(self):
            return bool(self.store)

    register_text_backend("memory", MemoryBackend)
    assert "memory" in available_text_backends()

    store = TextStore("memory://anywhere")
    store.put("a.txt", "hello world", "hello world", "deadbeef")
    store.save()

    assert TextStore("memory://anywhere").load().get("a.txt")["raw"] == "hello world"


def test_registering_a_non_backend_is_refused():
    class NotABackend:
        pass
    with pytest.raises(TypeError, match="does not subclass TextBackend"):
        register_text_backend("bogus", NotABackend)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# behaviour, identical across backends
# ---------------------------------------------------------------------------
def test_round_trip(store: TextStore):
    store.put("a.txt", "raw text", "raw text normalised", "abc123")
    store.save()

    reloaded = TextStore(store.dsn).load()
    entry = reloaded.get("a.txt")
    assert entry["raw"] == "raw text"
    assert entry["normalized"] == "raw text normalised"
    assert entry["file_sha256"] == "abc123"
    assert entry["truncated"] is False
    assert len(reloaded) == 1


def test_missing_store_loads_empty(tmp_path: Path):
    for kind in BACKENDS:
        assert len(TextStore(_dsn(kind, tmp_path / kind)).load()) == 0


def test_text_is_truncated_at_max_chars(tmp_path: Path):
    for kind in BACKENDS:
        store = TextStore(_dsn(kind, tmp_path / kind), max_chars=10)
        store.put("big.txt", "x" * 500, "y" * 500)
        store.save()

        entry = TextStore(_dsn(kind, tmp_path / kind), max_chars=10).load().get("big.txt")
        assert entry["raw"] == "x" * 10
        assert entry["normalized"] == "y" * 10
        assert entry["raw_chars"] == 500        # the true length is kept
        assert entry["truncated"] is True


def test_max_chars_defaults_to_the_documented_constant(tmp_path: Path):
    assert TextStore(tmp_path / "t.json").max_chars == DEFAULT_MAX_CHARS == 200_000


def test_drop_removes_entries(store: TextStore):
    store.put("a.txt", "a", "a")
    store.put("b.txt", "b", "b")
    store.drop({"a.txt"})
    store.save()

    reloaded = TextStore(store.dsn).load()
    assert reloaded.get("a.txt") is None
    assert reloaded.get("b.txt") is not None


def test_a_dropped_entry_does_not_survive_a_save(store: TextStore):
    """The text of a removed file must not linger in the backend."""
    store.put("secret.txt", "classified contents", "classified contents")
    store.save()
    store.drop({"secret.txt"})
    store.save()

    assert len(TextStore(store.dsn).load()) == 0


def test_reconcile_splits_fresh_from_stale(store: TextStore):
    store.put("same.txt", "t", "t", "digest-1")
    store.put("changed.txt", "t", "t", "digest-old")
    store.put("nodigest.txt", "t", "t", "")       # captured before digests

    fresh, stale = store.reconcile({
        "same.txt": {"file_sha256": "digest-1"},
        "changed.txt": {"file_sha256": "digest-new"},
        "nodigest.txt": {"file_sha256": "digest-2"},
    })

    assert set(fresh) == {"same.txt"}
    # An entry we cannot prove current counts as stale rather than being shown.
    assert set(stale) == {"changed.txt", "nodigest.txt"}


def test_delete_removes_everything(store: TextStore):
    store.put("a.txt", "sensitive", "sensitive")
    store.save()
    assert store.exists()

    assert store.delete() is True
    assert len(store) == 0
    assert TextStore(store.dsn).exists() is False
    # Deleting again is not an error, it just reports nothing was there.
    assert TextStore(store.dsn).delete() is False


def test_delete_leaves_no_readable_sidecar(tmp_path: Path):
    """SQLite's -wal can hold text after the .db is gone; it must not."""
    dsn = _dsn("sqlite", tmp_path)
    store = TextStore(dsn)
    store.put("a.txt", "classified contents", "classified contents")
    store.save()
    store.delete()

    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith("texts.db")]
    assert leftovers == [], f"text survived deletion in {leftovers}"


@pytest.mark.skipif(os.name == "nt", reason="Windows ignores POSIX mode bits")
def test_stored_text_is_readable_only_by_the_owner(tmp_path: Path):
    for kind in BACKENDS:
        store = TextStore(_dsn(kind, tmp_path / kind))
        store.put("a.txt", "sensitive", "sensitive")
        store.save()
        store.close()
        assert oct(store.path.stat().st_mode)[-3:] == "600", kind


def test_constructing_a_store_touches_no_storage(tmp_path: Path):
    """The backend opens lazily, so `purge-text` on a missing store is quiet."""
    for kind in BACKENDS:
        path = tmp_path / f"{kind}-untouched"
        TextStore(_dsn(kind, path))
        assert not path.exists()


@pytest.mark.parametrize("kind", BACKENDS)
def test_the_file_lands_exactly_where_the_dsn_says(kind: str, tmp_path: Path):
    """A scheme must be stripped, not treated as part of the path.

    Regression test. Both backends used to pass `sqlite:///abs/path` straight
    into `Path()`, which is a *relative* path, so the store was created under
    a directory literally named `sqlite:` in the working directory. Every
    other test missed it because they compared the wrong path to the wrong
    path - so this one pins the absolute location explicitly.
    """
    expected = tmp_path / ("texts.json" if kind == "json" else "texts.db")
    store = TextStore(f"{kind}://{expected}")

    assert store.path == expected

    store.put("a.txt", "hello", "hello")
    store.save()
    store.close()

    assert expected.is_file(), f"{kind} store did not land at {expected}"
    # Nothing scheme-named left anywhere near the working directory.
    assert not Path(f"{kind}:").exists()


def test_a_bare_relative_path_is_left_alone(tmp_path: Path):
    """Only a recognised scheme is stripped; an ordinary path is untouched."""
    assert TextStore("db/extracted_text.json").path == Path("db/extracted_text.json")


def test_describe_names_backend_and_location(store: TextStore):
    described = store.describe()
    assert described.split(":")[0] in {"json", "sqlite"}
    assert "texts" in described
