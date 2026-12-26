"""The text-in HTTP service.

The property that matters most here is negative: **nothing in this file may
require Tika.** A caller who already has the text should never need an
extractor, and the only way to keep that true is to assert it.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from jarvis_dedup.api import Deduper
from jarvis_dedup.service import MAX_BODY_BYTES, build_server

CONTRACT = " ".join(f"clause{i} states that party{i} delivers item{i}" for i in range(80))
EDITED = CONTRACT.replace("item7 ", "widget7 ", 1)
OTHER = " ".join(f"lorem{i} ipsum{i} dolor{i}" for i in range(80))


class ExplodingExtractor:
    """Any use of Tika is a test failure, not a slow path."""

    def extract(self, path):
        raise AssertionError("the service must never extract; it is given text")

    def extract_bytes(self, data, name="document"):
        raise AssertionError("the service must never extract; it is given text")


@pytest.fixture
def service(tmp_path):
    deduper = Deduper(store=str(tmp_path / "fp.json"), root=str(tmp_path),
                      extractor=ExplodingExtractor())
    server = build_server(deduper, "127.0.0.1", 0)   # 0 -> any free port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield base
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def get(base, route):
    try:
        with urllib.request.urlopen(f"{base}{route}", timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def post(base, route, payload):
    request = urllib.request.Request(
        f"{base}{route}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def post_raw(base, route, body: bytes, length: str | None = None):
    request = urllib.request.Request(f"{base}{route}", data=body)
    if length is not None:
        request.add_header("Content-Length", length)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


# ------------------------------------------------------------------ health
def test_health_reports_an_empty_corpus(service):
    status, body = get(service, "/health")
    assert status == 200
    assert body["status"] == "ok"
    assert body["documents"] == 0
    assert body["tika_required"] is False


# ----------------------------------------------------------------- compare
def test_compare_scores_two_texts(service):
    status, body = post(service, "/compare", {"left": CONTRACT, "right": EDITED})
    assert status == 200
    assert body["tier"] == "near-duplicate"
    assert body["is_duplicate"] is True
    assert body["similarity"] >= 0.95


def test_compare_recognises_identical_text(service):
    _, body = post(service, "/compare", {"left": CONTRACT, "right": CONTRACT})
    assert body["tier"] == "same-content"


def test_compare_rejects_unrelated_text(service):
    _, body = post(service, "/compare", {"left": CONTRACT, "right": OTHER})
    assert body["tier"] == "distinct"
    assert body["is_duplicate"] is False


def test_compare_honours_a_supplied_threshold(service):
    strict = post(service, "/compare",
                  {"left": CONTRACT, "right": EDITED, "threshold": 0.999})[1]
    loose = post(service, "/compare",
                 {"left": CONTRACT, "right": EDITED, "threshold": 0.5})[1]
    assert strict["tier"] == "distinct"
    assert loose["tier"] == "near-duplicate"


# ------------------------------------------------------------- index/check
def test_index_then_check_finds_it(service):
    status, body = post(service, "/index", {"id": "c-1", "text": CONTRACT})
    assert status == 201
    assert body["documents"] == 1

    status, body = post(service, "/check", {"text": EDITED})
    assert status == 200
    assert body["count"] == 1
    assert body["matches"][0]["file_id"] == "c-1"
    assert body["matches"][0]["tier"] == "near-duplicate"


def test_check_finds_nothing_in_an_empty_corpus(service):
    _, body = post(service, "/check", {"text": CONTRACT})
    assert body["count"] == 0
    assert body["matches"] == []


def test_check_does_not_index_the_query(service):
    post(service, "/index", {"id": "c-1", "text": CONTRACT})
    post(service, "/check", {"text": OTHER})
    assert get(service, "/health")[1]["documents"] == 1


def test_check_respects_limit(service):
    for n in range(4):
        post(service, "/index", {"id": f"c-{n}", "text": CONTRACT})
    assert post(service, "/check", {"text": CONTRACT, "limit": 2})[1]["count"] == 2


def test_indexed_text_survives_and_is_countable(service):
    post(service, "/index", {"id": "a", "text": CONTRACT})
    post(service, "/index", {"id": "b", "text": OTHER})
    assert get(service, "/stats")[1]["documents"] == 2


# ----------------------------------------------------------- bad behaviour
@pytest.mark.parametrize("payload,missing", [
    ({"left": "only one side"}, "right"),
    ({"right": "only one side"}, "left"),
    ({"left": 1, "right": 2}, "not strings"),
])
def test_compare_rejects_a_malformed_body(service, payload, missing):
    status, body = post(service, "/compare", payload)
    assert status == 400
    assert "error" in body


def test_index_requires_both_id_and_text(service):
    assert post(service, "/index", {"text": CONTRACT})[0] == 400
    assert post(service, "/index", {"id": "x"})[0] == 400
    assert post(service, "/index", {"id": "", "text": CONTRACT})[0] == 400


def test_check_requires_a_string(service):
    assert post(service, "/check", {"text": 42})[0] == 400


def test_body_that_is_not_json_is_refused(service):
    status, body = post_raw(service, "/check", b"this is not json")
    assert status == 400
    assert "error" in body


def test_an_empty_body_is_refused(service):
    assert post_raw(service, "/check", b"")[0] == 400


def test_an_oversized_body_is_refused_by_its_header(service):
    """The cap must be enforced from Content-Length, before the read.

    Reading first and checking afterwards would let one request exhaust
    memory, which is the whole point of having a cap.
    """
    status, body = post_raw(service, "/check", b"{}",
                            length=str(MAX_BODY_BYTES + 1))
    assert status == 413
    assert "exceeds" in body["error"]


def test_unknown_routes_404_and_say_what_exists(service):
    status, body = get(service, "/nope")
    assert status == 404
    assert "/check" in body["routes"]
    assert post(service, "/also-nope", {"text": "x"})[0] == 404


# ------------------------------------------------------- the real guarantee
def test_the_whole_service_runs_without_tika(service):
    """Every route, against an extractor that raises if touched."""
    post(service, "/index", {"id": "doc", "text": CONTRACT})
    post(service, "/check", {"text": EDITED})
    post(service, "/compare", {"left": CONTRACT, "right": OTHER})
    get(service, "/health")
    get(service, "/stats")
    # ExplodingExtractor would have failed the test by now.


def test_text_indexed_by_the_service_matches_the_library(tmp_path):
    """A corpus built through the service is not a different corpus.

    add_text must derive the same fingerprint the library derives from the
    same text, or stores built by the two routes could not be mixed.
    """
    from jarvis_dedup.api import _prepare
    from jarvis_dedup.fingerprint import Permutations

    dd = Deduper(store=str(tmp_path / "fp.json"), root=str(tmp_path),
                 extractor=ExplodingExtractor())
    dd.add_text("doc", CONTRACT)
    stored = next(iter(dd._store.ok_records()))

    expected = _prepare(CONTRACT, dd.key,
                        Permutations.build(dd.config.params.num_perm,
                                           dd.config.params.minhash_seed),
                        dd.config.params.shingle_size)
    assert stored["content_hash"] == expected.fingerprint.content_hash
    assert stored["minhash"] == expected.fingerprint.minhash
    dd.close()


def test_add_text_claims_no_byte_hash(tmp_path):
    """No bytes were seen, so file_sha256 must not imply one."""
    dd = Deduper(store=str(tmp_path / "fp.json"), root=str(tmp_path),
                 extractor=ExplodingExtractor())
    dd.add_text("doc", CONTRACT)
    record = next(iter(dd._store.ok_records()))
    assert record["file_sha256"] == ""
    assert record["extracted"] is False
    dd.close()
