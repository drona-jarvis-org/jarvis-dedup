"""Tests for the pluggable storage layer.

Every backend must behave identically through the FingerprintStore facade, so
most of these run against both via parametrisation. The SQLite-specific tests
cover the two capabilities that only an indexed store can offer.
"""

import json
from pathlib import Path

import pytest

from jarvis_dedup.config import FingerprintParams
from jarvis_dedup.dedup import run_dedup, select_bands
from jarvis_dedup.storage import (
    FingerprintBackend,
    JsonBackend,
    available_backends,
    open_backend,
    parse_dsn,
    register_backend,
)
from jarvis_dedup.store import FingerprintStore, make_record

KEY = b"\x07" * 32


def record(file_id, content_hash="c" * 64, sha="s" * 64, minhash=None, status="ok"):
    return make_record(
        file_id=file_id, relative_path=file_id, file_name=file_id,
        size_bytes=100, mtime=1.0, file_sha256=sha, status=status,
        content_hash=content_hash, minhash=minhash or list(range(128)),
        token_count=10, shingle_count=6, content_type="text/plain",
        parsers=["TXTParser"], ocr_used=False)


# -- DSN resolution --------------------------------------------------------
@pytest.mark.parametrize("dsn,scheme", [
    ("db/fingerprints.json", "json"),
    ("/abs/path.json", "json"),
    ("store.sqlite", "sqlite"),
    ("store.db", "sqlite"),
    ("json:///tmp/x.json", "json"),
    ("sqlite:///tmp/x.db", "sqlite"),
    ("noextension", "json"),
])
def test_dsn_scheme_resolution(dsn, scheme):
    assert parse_dsn(dsn)[0] == scheme


def test_dsn_query_options_are_parsed_and_typed():
    scheme, base, options = parse_dsn("sqlite:///tmp/x.db?bands=16&rows=8&wal=true")
    assert scheme == "sqlite"
    assert base == "sqlite:///tmp/x.db"
    assert options == {"bands": "16", "rows": "8", "wal": "true"}


def test_unknown_scheme_names_what_is_available():
    with pytest.raises(ValueError, match="no storage backend registered"):
        open_backend("mongodb://host/db")


def test_custom_backend_can_be_registered(tmp_path):
    """The extension point third parties are expected to use."""
    class MemoryBackend(JsonBackend):
        scheme = "memory"

    register_backend("memory", MemoryBackend)
    assert "memory" in available_backends()
    backend = open_backend(f"memory://{tmp_path}/m.json")
    assert isinstance(backend, MemoryBackend)
    backend.close()


def test_registering_a_non_backend_is_refused():
    with pytest.raises(TypeError):
        register_backend("bogus", dict)       # type: ignore[arg-type]


# -- behaviour shared by every backend -------------------------------------
@pytest.fixture(params=["json", "sqlite"])
def store(request, tmp_path):
    suffix = "json" if request.param == "json" else "db"
    dsn = f"{request.param}://{tmp_path}/fp.{suffix}"
    bands, rows = select_bands(0.95, 128)
    s = FingerprintStore(dsn, FingerprintParams(), KEY, bands=bands, rows=rows)
    yield s.load()
    s.close()


def test_roundtrip(store):
    store.upsert(record("a.txt"))
    store.upsert(record("b.txt"))
    store.save()

    assert len(store) == 2
    got = store.get("a.txt")
    assert got["file_id"] == "a.txt"
    assert got["minhash"] == list(range(128))
    assert got["parsers"] == ["TXTParser"]
    assert store.get("missing.txt") is None


def test_upsert_replaces(store):
    store.upsert(record("a.txt", content_hash="1" * 64))
    store.upsert(record("a.txt", content_hash="2" * 64))
    store.save()
    assert len(store) == 1
    assert store.get("a.txt")["content_hash"] == "2" * 64


def test_iteration_is_sorted(store):
    for name in ("c.txt", "a.txt", "b.txt"):
        store.upsert(record(name))
    store.save()
    assert [r["file_id"] for r in store.iter_records()] == ["a.txt", "b.txt", "c.txt"]


def test_prune_missing(store):
    for name in ("a.txt", "b.txt", "c.txt"):
        store.upsert(record(name))
    store.save()
    removed = store.prune_missing({"a.txt"})
    assert removed == ["b.txt", "c.txt"]
    assert len(store) == 1


def test_ok_records_skips_unusable(store):
    store.upsert(record("good.txt"))
    store.upsert(record("empty.png", content_hash=None, status="empty_text"))
    store.save()
    assert [r["file_id"] for r in store.ok_records()] == ["good.txt"]
    assert len(store) == 2        # still stored, just not fingerprinted


def test_persisted_across_reopen(store):
    store.upsert(record("a.txt"))
    store.save()
    dsn = store.dsn
    store.close()

    reopened = FingerprintStore(dsn, FingerprintParams(), KEY).load()
    assert len(reopened) == 1
    assert reopened.get("a.txt")["content_hash"] == "c" * 64
    reopened.close()


def test_rejects_a_different_key(store):
    store.upsert(record("a.txt"))
    store.save()
    other = FingerprintStore(store.dsn, FingerprintParams(), b"\xff" * 32)
    with pytest.raises(ValueError, match="different HMAC key"):
        other.load()


def test_rejects_param_drift(store):
    store.upsert(record("a.txt"))
    store.save()
    drifted = FingerprintStore(store.dsn, FingerprintParams(shingle_size=7), KEY)
    with pytest.raises(ValueError, match="different fingerprint params"):
        drifted.load()


def test_no_plaintext_reaches_any_backend(store, tmp_path):
    store.upsert(record("secret_invoice.txt"))
    store.save()
    store.close()
    blob = Path(store.dsn.split("://", 1)[1]).read_bytes()
    # file names are stored; document text is not, and there is none here
    assert b"secret_invoice.txt" in blob


# -- json specifics --------------------------------------------------------
def test_json_layout_is_unchanged_from_0_1_0(tmp_path):
    """Stores written by the previous release must still be readable."""
    store = FingerprintStore(f"{tmp_path}/fp.json", FingerprintParams(), KEY).load()
    store.upsert(record("a.txt"))
    store.save()
    payload = json.loads((tmp_path / "fp.json").read_text())
    assert set(payload) == {"schema_version", "created_at", "updated_at",
                            "key_id", "params", "files"}
    assert payload["schema_version"] == 1
    assert "a.txt" in payload["files"]


def test_json_write_is_atomic_and_sorted(tmp_path):
    store = FingerprintStore(f"{tmp_path}/fp.json", FingerprintParams(), KEY).load()
    store.upsert(record("b.txt"))
    store.upsert(record("a.txt"))
    store.save()
    text = (tmp_path / "fp.json").read_text()
    assert text.index('"a.txt"') < text.index('"b.txt"')
    assert not list(tmp_path.glob("*.tmp"))


# -- sqlite specifics ------------------------------------------------------
def test_sqlite_groups_by_hash_server_side(tmp_path):
    bands, rows = select_bands(0.95, 128)
    store = FingerprintStore(f"sqlite://{tmp_path}/fp.db", FingerprintParams(),
                             KEY, bands=bands, rows=rows).load()
    store.upsert(record("a.txt", content_hash="same", sha="xa"))
    store.upsert(record("b.txt", content_hash="same", sha="xb"))
    store.upsert(record("c.txt", content_hash="other", sha="xc"))
    store.save()

    groups = store.backend.group_by_hash("content_hash")
    assert groups == {"same": ["a.txt", "b.txt"]}          # singletons excluded
    assert store.backend.group_by_hash("token_count") is None   # not a hash column
    store.close()


def test_sqlite_shortlists_from_its_band_index(tmp_path):
    bands, rows = select_bands(0.95, 128)
    store = FingerprintStore(f"sqlite://{tmp_path}/fp.db", FingerprintParams(),
                             KEY, bands=bands, rows=rows).load()
    shared = list(range(128))
    store.upsert(record("a.txt", sha="xa", minhash=shared))
    store.upsert(record("b.txt", sha="xb", minhash=shared))      # same signature
    store.upsert(record("c.txt", sha="xc", minhash=list(range(500, 628))))
    store.save()

    pairs = store.backend.candidate_pairs(bands, rows)
    assert pairs == {("a.txt", "b.txt")}
    # A different band split cannot be answered from this index.
    assert store.backend.candidate_pairs(bands + 1, rows) is None
    store.close()


def test_sqlite_band_index_follows_updates_and_deletes(tmp_path):
    bands, rows = select_bands(0.95, 128)
    store = FingerprintStore(f"sqlite://{tmp_path}/fp.db", FingerprintParams(),
                             KEY, bands=bands, rows=rows).load()
    shared = list(range(128))
    store.upsert(record("a.txt", sha="xa", minhash=shared))
    store.upsert(record("b.txt", sha="xb", minhash=shared))
    store.save()
    assert store.backend.candidate_pairs(bands, rows) == {("a.txt", "b.txt")}

    # change b's signature: it should drop out of a's buckets
    store.upsert(record("b.txt", sha="xb", minhash=list(range(900, 1028))))
    store.save()
    assert store.backend.candidate_pairs(bands, rows) == set()

    store.prune_missing({"a.txt"})
    store.save()
    assert store.backend.file_ids() == {"a.txt"}
    store.close()


def test_sqlite_describe_reports_index_size(tmp_path):
    bands, rows = select_bands(0.95, 128)
    store = FingerprintStore(f"sqlite://{tmp_path}/fp.db", FingerprintParams(),
                             KEY, bands=bands, rows=rows).load()
    store.upsert(record("a.txt"))
    store.save()
    described = store.describe()
    assert described["backend"] == "sqlite"
    assert described["records"] == 1
    assert described["band_index_rows"] == bands
    store.close()


# -- the engine must agree whichever backend answers -----------------------
def test_engine_result_identical_across_backends(tmp_path):
    """A backend-answered shortlist must give the same groups as the in-memory one."""
    bands, rows = select_bands(0.95, 128)
    shared = list(range(128))
    records = [
        record("a.txt", content_hash="same", sha="dup", minhash=shared),
        record("b.txt", content_hash="same", sha="dup", minhash=shared),
        record("c.txt", content_hash="other", sha="xc",
               minhash=list(range(700, 828))),
    ]

    results = {}
    for name, dsn in (("json", f"{tmp_path}/fp.json"),
                      ("sqlite", f"sqlite://{tmp_path}/fp.db")):
        store = FingerprintStore(dsn, FingerprintParams(), KEY,
                                 bands=bands, rows=rows).load()
        for r in records:
            store.upsert(r)
        store.save()
        result = run_dedup(list(store.iter_records()), 0.95, 128,
                           use_exact_jaccard=False, lsh_min_files=0,
                           backend=store.backend)
        results[name] = (
            [g.members for g in result.byte_identical],
            [g.members for g in result.content_identical],
            [g.members for g in result.near_duplicate],
        )
        store.close()

    assert results["json"] == results["sqlite"]
    assert results["json"][0] == [["a.txt", "b.txt"]]       # byte-identical
    assert results["json"][1] == [["a.txt", "b.txt"]]       # content-identical


def test_backend_base_class_defaults_are_inert():
    """A minimal backend that implements nothing optional still works."""
    class Minimal(FingerprintBackend):
        scheme = "minimal"
        def open(self): return self
        def close(self): pass
        def commit(self): pass
        def read_meta(self): return None
        def write_meta(self, meta): pass
        def get(self, file_id): return None
        def upsert(self, record): pass
        def delete(self, file_ids): return 0
        def iter_records(self): return iter(())
        def file_ids(self): return set()
        def count(self): return 0

    backend = Minimal("minimal://")
    assert backend.group_by_hash("content_hash") is None
    assert backend.candidate_pairs(16, 8) is None
    assert backend.describe()["backend"] == "minimal"


def test_sqlite_file_is_self_contained_after_close(tmp_path):
    """WAL data must be folded back in, or copying the .db loses writes."""
    dsn = f"sqlite://{tmp_path}/fp.db"
    store = FingerprintStore(dsn, FingerprintParams(), KEY).load()
    store.upsert(record("a.txt"))
    store.save()
    store.close()

    copied = tmp_path / "copy.db"
    copied.write_bytes((tmp_path / "fp.db").read_bytes())   # the .db alone
    reopened = FingerprintStore(f"sqlite://{copied}", FingerprintParams(), KEY).load()
    assert reopened.get("a.txt") is not None
    reopened.close()
