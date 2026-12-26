"""Sources: local, fsspec, and the registry that picks between them."""
from __future__ import annotations

import pytest

from jarvis_dedup.sources import (
    FsspecSource,
    LocalSource,
    Source,
    SourceItem,
    available_sources,
    open_source,
    register_source,
)
from jarvis_dedup.sources.fsspec_source import _hash_of, is_remote_uri

fsspec = pytest.importorskip("fsspec", reason="remote sources are an optional extra")


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    (tmp_path / "sub" / "b.txt").write_text("beta", encoding="utf-8")
    (tmp_path / ".hidden").write_text("no", encoding="utf-8")
    (tmp_path / ".DS_Store").write_text("no", encoding="utf-8")
    return tmp_path


# ------------------------------------------------------------------- local
def test_local_source_walks_recursively_and_skips_noise(tree):
    keys = [i.key for i in LocalSource(tree).list()]
    assert keys == ["a.txt", "sub/b.txt"]


def test_local_source_order_is_deterministic(tree):
    assert [i.key for i in LocalSource(tree).list()] == \
           [i.key for i in LocalSource(tree).list()]


def test_local_source_does_not_follow_symlinks(tree, tmp_path):
    target = tmp_path / "outside.txt"
    target.write_text("elsewhere", encoding="utf-8")
    try:
        (tree / "sub" / "link.txt").symlink_to(target)
    except (OSError, NotImplementedError):  # pragma: no cover - Windows
        pytest.skip("symlinks unavailable")

    assert "sub/link.txt" not in [i.key for i in LocalSource(tree).list()]
    assert "sub/link.txt" in [
        i.key for i in LocalSource(tree, follow_symlinks=True).list()
    ]


def test_local_source_version_changes_when_a_file_does(tree):
    import os
    import time

    first = {i.key: i.version for i in LocalSource(tree).list()}
    time.sleep(0.01)
    path = tree / "a.txt"
    path.write_text("alpha changed", encoding="utf-8")
    os.utime(path, None)
    second = {i.key: i.version for i in LocalSource(tree).list()}

    assert first["a.txt"] != second["a.txt"]
    assert first["sub/b.txt"] == second["sub/b.txt"], "untouched file churned"


def test_local_source_reads_bytes(tree):
    source = LocalSource(tree)
    item = next(i for i in source.list() if i.key == "a.txt")
    assert source.read(item) == b"alpha"


def test_missing_directory_is_an_explicit_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="input directory not found"):
        list(LocalSource(tmp_path / "nope").list())


# ------------------------------------------------------------------ fsspec
def test_fsspec_and_local_agree_on_what_is_there(tree):
    """The equivalence the whole remote story rests on."""
    local = {i.key: i for i in LocalSource(tree).list()}
    remote = {i.key: i for i in FsspecSource(f"file://{tree}").list()}

    assert set(local) == set(remote)
    for key in local:
        assert local[key].size == remote[key].size


def test_fsspec_reads_the_same_bytes(tree):
    local, remote = LocalSource(tree), FsspecSource(f"file://{tree}")
    local_items = {i.key: i for i in local.list()}
    for item in remote.list():
        assert remote.read(item) == local.read(local_items[item.key])


def test_fsspec_listing_is_sorted(tree):
    keys = [i.key for i in FsspecSource(f"file://{tree}").list()]
    assert keys == sorted(keys), "fsspec promises no order; we must impose one"


# -------------------------------------------------------------- uri parsing
@pytest.mark.parametrize("target", [
    "smb://server/share", "sftp://host/path", "s3://bucket/key",
    "https://example.com/docs",
])
def test_uris_are_recognised_as_remote(target):
    assert is_remote_uri(target)


@pytest.mark.parametrize("target", [
    "input", "/mnt/share", "./docs", r"C:\Users\me\docs", "relative/path",
])
def test_plain_paths_are_not_remote(target):
    assert not is_remote_uri(target), f"{target} must stay local"


def test_a_windows_drive_letter_is_not_a_protocol():
    """`C:\\docs` has a colon but is not a URI. Getting this wrong would
    send every Windows absolute path to fsspec."""
    assert not is_remote_uri(r"C:\docs")
    assert isinstance(open_source(r"C:\docs"), LocalSource)


# ------------------------------------------------------------- s3 etag care
def test_multipart_etags_are_refused_as_hashes():
    """A multipart S3 ETag is a digest of digests, not of the content.

    Treating it as a content hash would declare unrelated objects
    byte-identical, which is the worst failure this tool can have.
    """
    assert _hash_of({"ETag": '"d41d8cd98f00b204e9800998ecf8427e"'}) == \
           "md5:d41d8cd98f00b204e9800998ecf8427e"
    assert _hash_of({"ETag": '"d41d8cd98f00b204e9800998ecf8427e-7"'}) == ""
    assert _hash_of({"ETag": '"tooshort"'}) == ""
    assert _hash_of({}) == ""


# ---------------------------------------------------------------- registry
def test_open_source_picks_local_for_a_path(tree):
    assert isinstance(open_source(tree), LocalSource)


def test_open_source_picks_fsspec_for_a_uri(tree):
    assert isinstance(open_source(f"file://{tree}"), FsspecSource)


def test_a_registered_scheme_wins_over_fsspec(tree):
    class Fake(Source):
        scheme = "fake"

        def __init__(self, uri, **kw):
            self.uri = uri

        def list(self):
            return iter([SourceItem(key="x", name="x")])

        def open(self, item):
            raise NotImplementedError

    register_source("faketest", Fake)
    assert "faketest" in available_sources()
    assert isinstance(open_source("faketest://anything"), Fake)


def test_sources_are_context_managers(tree):
    with LocalSource(tree) as source:
        assert list(source.list())


def test_delta_falls_back_to_a_full_listing(tree):
    """A source that cannot do better must still answer the delta call."""
    items, token = LocalSource(tree).delta()
    assert [i.key for i in items] == ["a.txt", "sub/b.txt"]
    assert token == ""


def test_source_item_exposes_its_hash_algorithm():
    assert SourceItem(key="k", name="n", content_hash="sha256:abc").hash_algorithm \
           == "sha256"
    assert SourceItem(key="k", name="n").hash_algorithm == ""
