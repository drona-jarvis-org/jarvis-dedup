"""SharePoint / OneDrive via Microsoft Graph, against a fake Graph.

No tenant is contacted. What is pinned here is the behaviour that is easy
to get wrong and expensive to get wrong in production: paging, throttling,
ordering, hash handling and the no-download path.
"""
from __future__ import annotations

import json

import pytest

from jarvis_dedup.sources import open_source
from jarvis_dedup.sources.graph import GraphSource, _hash_of


class FakeResponse:
    def __init__(self, payload, status=200, headers=None):
        self._payload = payload
        self.status_code = status
        self.headers = headers or {}
        self.content = json.dumps(payload).encode() if payload is not None else b""

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeGraph:
    """Serves canned Graph responses and records what was asked for."""

    def __init__(self, routes: dict, downloads: dict | None = None):
        self.routes = routes
        self.downloads = downloads or {}
        self.requests: list[str] = []
        self.sleeps: list[float] = []

    def get(self, url, headers=None, timeout=None, **kw):
        self.requests.append(url)
        # Longest fragment first, so a specific route beats a general one -
        # a subfolder URL contains "children" too.
        for fragment in sorted(self.routes, key=len, reverse=True):
            if fragment in url:
                payload = self.routes[fragment]
                if isinstance(payload, list):           # a queue of replies
                    return payload.pop(0) if len(payload) > 1 else payload[0]
                if isinstance(payload, FakeResponse):
                    return payload
                return FakeResponse(payload)
        for fragment, body in self.downloads.items():
            if fragment in url:
                response = FakeResponse(None)
                response.content = body
                return response
        return FakeResponse({"value": []})

    def close(self):
        pass


def _file(name, size=10, etag="v1", hashes=None):
    entry = {"id": f"id-{name}", "name": name, "size": size, "eTag": etag,
             "file": {}}
    if hashes:
        entry["file"]["hashes"] = hashes
    return entry


def _source(fake, uri="onedrive://me/Docs"):
    return GraphSource(uri, token_provider=lambda: "token", session=fake)


# ----------------------------------------------------------------- listing
def test_lists_files_and_skips_folders():
    fake = FakeGraph({
        "children": {"value": [
            _file("b.pdf"), _file("a.docx"),
            {"id": "f1", "name": "subdir", "folder": {"childCount": 1}},
        ]},
        "subdir:/children": {"value": [_file("nested.txt")]},
    })
    items = list(_source(fake).list())
    # Children are sorted by name, and a folder is descended where it sorts:
    # "subdir" comes after "b.pdf", so its contents come last.
    assert [i.name for i in items] == ["a.docx", "b.pdf", "nested.txt"]
    nested = next(i for i in items if i.name == "nested.txt")
    assert nested.key == "subdir/nested.txt", "nesting must show in the key"


def test_paging_follows_nextlink():
    fake = FakeGraph({
        "children": {"value": [_file("one.txt")],
                     "@odata.nextLink": "https://graph/next-page"},
        "next-page": {"value": [_file("two.txt")]},
    })
    names = [i.name for i in _source(fake).list()]
    assert names == ["one.txt", "two.txt"], "second page was not fetched"


def test_item_carries_id_and_version():
    fake = FakeGraph({"children": {"value": [_file("x.pdf", etag="abc")]}})
    item = next(iter(_source(fake).list()))
    assert item.extra["id"] == "id-x.pdf"
    assert item.version == "abc"


# -------------------------------------------------------------- throttling
def test_retry_after_is_obeyed(monkeypatch):
    """Graph says how long to wait. Guessing instead gets apps blocked."""
    slept: list[float] = []
    monkeypatch.setattr("jarvis_dedup.sources.graph.time.sleep", slept.append)

    replies = [
        FakeResponse({}, status=429, headers={"Retry-After": "7"}),
        FakeResponse({"value": [_file("after.txt")]}),
    ]
    fake = FakeGraph({"children": replies})
    assert [i.name for i in _source(fake).list()] == ["after.txt"]
    assert slept == [7.0], f"expected a 7s wait from Retry-After, got {slept}"


def test_throttling_eventually_gives_up(monkeypatch):
    monkeypatch.setattr("jarvis_dedup.sources.graph.time.sleep", lambda s: None)
    always = FakeResponse({}, status=429, headers={"Retry-After": "1"})
    fake = FakeGraph({"children": [always]})
    with pytest.raises(RuntimeError, match="kept throttling"):
        list(_source(fake).list())


def test_a_long_retry_after_is_capped(monkeypatch):
    """A hostile or buggy header must not park the scan for an hour."""
    slept: list[float] = []
    monkeypatch.setattr("jarvis_dedup.sources.graph.time.sleep", slept.append)
    replies = [
        FakeResponse({}, status=503, headers={"Retry-After": "99999"}),
        FakeResponse({"value": []}),
    ]
    list(_source(FakeGraph({"children": replies})).list())
    assert slept == [120], "Retry-After should be capped at 120s"


# ------------------------------------------------------------------ hashes
def test_quickxor_is_recognised():
    assert _hash_of({"file": {"hashes": {"quickXorHash": "AbC="}}}) == "quickxor:abc="


def test_sha256_wins_over_weaker_hashes():
    got = _hash_of({"file": {"hashes": {
        "quickXorHash": "xx", "sha1Hash": "yy", "sha256Hash": "ZZ",
    }}})
    assert got == "sha256:zz"


def test_no_hash_is_empty_not_a_guess():
    assert _hash_of({"file": {}}) == ""
    assert _hash_of({}) == ""


def test_hash_algorithm_travels_with_the_value():
    """quickxor:abc and sha1:abc must never compare equal."""
    fake = FakeGraph({"children": {"value": [
        _file("a.bin", hashes={"quickXorHash": "SAME"}),
    ]}})
    item = next(iter(_source(fake).list()))
    assert item.content_hash == "quickxor:same"
    assert item.hash_algorithm == "quickxor"


# ------------------------------------------------------------------- uris
def test_onedrive_uri_resolves_without_a_network_call():
    fake = FakeGraph({})
    assert _source(fake, "onedrive://me/Docs")._root() == "me/drive/root:/Docs:"
    assert _source(fake, "onedrive://me")._root() == "me/drive/root"
    assert _source(fake, "onedrive://user@x.com/F")._root() == \
        "users/user@x.com/drive/root:/F:"
    assert fake.requests == [], "resolving a OneDrive path should need no call"


def test_sharepoint_uri_resolves_the_site():
    fake = FakeGraph({"sites/": {"id": "site-123"}})
    source = _source(fake, "sharepoint://contoso.sharepoint.com/sites/Legal")
    assert source._root() == "sites/site-123/drive/root"
    assert any("sites/contoso.sharepoint.com" in r for r in fake.requests)


def test_the_site_lookup_happens_once():
    fake = FakeGraph({"sites/": {"id": "s1"}, "children": {"value": []}})
    source = _source(fake, "sharepoint://host/sites/X")
    list(source.list())
    list(source.list())
    assert sum("sites/host" in r for r in fake.requests) == 1


def test_an_unknown_scheme_is_refused():
    with pytest.raises(ValueError, match="not a Graph URI"):
        _source(FakeGraph({}), "dropbox://x/y")._root()


def test_registry_routes_graph_schemes():
    for uri in ("onedrive://me/x", "sharepoint://host/sites/y"):
        assert isinstance(
            open_source(uri, token_provider=lambda: "t", session=FakeGraph({})),
            GraphSource,
        )


# ------------------------------------------------------------------ delta
def test_delta_returns_a_token_for_next_time():
    fake = FakeGraph({"delta": {
        "value": [_file("changed.txt")],
        "@odata.deltaLink": "https://graph/delta?token=XYZ",
    }})
    items, token = _source(fake).delta()
    assert [i.name for i in items] == ["changed.txt"]
    assert token.endswith("token=XYZ")


def test_delta_ignores_deletions_and_folders():
    fake = FakeGraph({"delta": {"value": [
        _file("kept.txt"),
        {"id": "d", "name": "gone.txt", "file": {}, "deleted": {"state": "deleted"}},
        {"id": "f", "name": "dir", "folder": {}},
    ]}})
    items, _ = _source(fake).delta()
    assert [i.name for i in items] == ["kept.txt"]


# --------------------------------------------------------------- downloads
def test_content_is_fetched_by_item_id():
    fake = FakeGraph({"children": {"value": [_file("doc.txt")]}},
                     downloads={"id-doc.txt/content": b"the bytes"})
    source = _source(fake)
    item = next(iter(source.list()))
    assert source.read(item) == b"the bytes"


def test_open_gives_a_readable_stream():
    fake = FakeGraph({"children": {"value": [_file("doc.txt")]}},
                     downloads={"id-doc.txt/content": b"streamed"})
    source = _source(fake)
    item = next(iter(source.list()))
    with source.open(item) as handle:
        assert handle.read() == b"streamed"
