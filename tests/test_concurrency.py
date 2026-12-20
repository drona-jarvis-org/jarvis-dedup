"""Parallel extraction must change the clock, not the answer.

Two separate guarantees are covered here:

  1. `workers` is a performance knob only. Whatever its value, the store that
     a scan leaves behind is identical — same records, same order, same
     bytes. This is the property that lets the default be "use lots of
     threads" without putting determinism at risk, and it is the one that
     would silently rot if someone later moved a store write into a worker.

  2. A Tika request that fails transiently is retried, and one that fails
     permanently is not retried forever. Over a multi-hour scan a single
     dropped connection must not be enough to mark a document failed.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
import requests

from jarvis_dedup.config import Config, TikaConfig
from jarvis_dedup.extract import Extraction, TikaExtractor, TikaUnavailable
from jarvis_dedup.pipeline import scan
from jarvis_dedup.store import FingerprintStore, load_or_create_key


# ---------------------------------------------------------------------------
# 1. determinism under parallelism
# ---------------------------------------------------------------------------
class SlowJitterExtractor:
    """Stub whose replies arrive out of submission order, on purpose.

    Sleeping for a time that shrinks as the file index grows means later
    files tend to finish first. If the commit phase ever started writing in
    completion order instead of discovery order, this is what would catch it.
    """

    def __init__(self, mapping: dict[str, str], total: int):
        self.mapping = mapping
        self.total = total
        self.concurrent = 0
        self.peak = 0
        self._lock = threading.Lock()

    def version(self) -> str:
        return "Apache Tika 3.0.0 (stub)"

    def ocr_available(self) -> bool:
        return True

    def extract(self, path: Path) -> Extraction:
        with self._lock:
            self.concurrent += 1
            self.peak = max(self.peak, self.concurrent)
        try:
            index = int(path.stem.split("_")[-1])
            time.sleep((self.total - index) * 0.004)
            return Extraction(
                text=self.mapping[path.name],
                content_type="text/plain",
                parsers=["TXTParser"],
            )
        finally:
            with self._lock:
                self.concurrent -= 1


def _corpus(n: int = 12) -> dict[str, str]:
    """n documents, a third of them exact duplicates of an earlier one."""
    docs = {}
    for i in range(n):
        source = i - 3 if i % 3 == 0 and i >= 3 else i
        docs[f"doc_{i:03d}.txt"] = (
            f"Report section {source}. "
            + " ".join(f"term{source}x{j} value{j}" for j in range(80))
        )
    return docs


def _run_with(tmp_path: Path, workers: int,
              key: bytes | None = None) -> tuple[dict, int, bytes]:
    """Scan the same corpus at a given worker count; return the stored JSON.

    The HMAC key must be shared across runs being compared: content hashes
    are keyed, so two runs with two freshly generated keys differ for a
    reason that has nothing to do with threading.
    """
    root = tmp_path / f"run{workers}"
    input_dir = root / "input"
    input_dir.mkdir(parents=True)
    docs = _corpus()
    for name, text in docs.items():
        (input_dir / name).write_text(text, encoding="utf-8")

    config = Config(root=root, tika=TikaConfig(url="http://stub"))
    if key is None:
        key = load_or_create_key(config.key_path)
    store = FingerprintStore(config.db_path, config.params, key).load()
    extractor = SlowJitterExtractor(docs, total=len(docs))

    stats = scan(config, store, key, extractor, workers=workers)
    store.save()
    assert stats.fingerprinted == len(docs)

    data = json.loads(Path(config.db_path).read_text(encoding="utf-8"))
    # Fields that legitimately differ between two runs of the same corpus and
    # say nothing about threading: wall-clock stamps, and the mtime of files
    # that each run wrote afresh a moment apart.
    data.pop("updated_at", None)
    data.pop("created_at", None)
    for record in data["files"].values():
        for volatile in ("mtime", "fingerprinted_at"):
            assert volatile in record, f"{volatile} vanished; this scrub hides it"
            record.pop(volatile)
    return data, extractor.peak, key


def test_worker_count_does_not_change_the_store(tmp_path: Path):
    """1 worker and 8 workers must leave exactly the same database."""
    serial, serial_peak, key = _run_with(tmp_path, workers=1)
    parallel, parallel_peak, _ = _run_with(tmp_path, workers=8, key=key)

    # The test is only meaningful if the threads actually overlapped.
    assert serial_peak == 1, "the serial run was not serial"
    assert parallel_peak > 1, "the parallel run never ran two extractions at once"

    assert serial == parallel

    # Insertion order too, not just equality of the mapping: a store read back
    # in a different order would produce differently ordered report groups.
    assert list(serial["files"]) == list(parallel["files"])

    # Spelled out, because this is the claim the docs make: every fingerprint
    # a reader might compare is identical across worker counts.
    for fid, record in serial["files"].items():
        other = parallel["files"][fid]
        for field in ("content_hash", "file_sha256", "minhash",
                      "shingle_hashes", "token_count", "shingle_count"):
            assert record.get(field) == other.get(field), f"{fid}.{field}"


def test_records_are_committed_in_discovery_order(tmp_path: Path):
    """Out-of-order completion must not reorder the store."""
    data, peak, _ = _run_with(tmp_path, workers=8)
    assert peak > 1
    assert list(data["files"]) == sorted(data["files"])


def test_single_worker_path_still_works(tmp_path: Path):
    """workers=1 skips the pool entirely; that branch needs covering too."""
    data, peak, _ = _run_with(tmp_path, workers=1)
    assert peak == 1
    assert len(data["files"]) == 12


# ---------------------------------------------------------------------------
# 2. retry behaviour
# ---------------------------------------------------------------------------
class Reply:
    def __init__(self, status: int, payload=None, text: str = ""):
        self.status_code = status
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no payload")
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class ScriptedSession:
    """Plays back a fixed list of outcomes, one per request."""

    def __init__(self, script: list):
        self.script = list(script)
        self.calls = 0

    def request(self, method, url, **kwargs):
        self.calls += 1
        outcome = self.script.pop(0) if self.script else Reply(200, [{}])
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _extractor(script: list, retries: int = 3) -> TikaExtractor:
    config = TikaConfig(
        url="http://stub",
        max_retries=retries,
        retry_backoff_seconds=0.001,      # keep the suite fast
        retry_backoff_max_seconds=0.002,
    )
    return TikaExtractor(config, session=ScriptedSession(script))


DOC = [{"X-TIKA:content": "hello world", "Content-Type": "text/plain"}]


def test_transient_connection_error_is_retried(tmp_path: Path):
    path = tmp_path / "a.txt"
    path.write_text("hello world")
    extractor = _extractor([
        requests.ConnectionError("connection reset"),
        Reply(200, DOC),
    ])
    assert extractor.extract(path).text == "hello world"
    assert extractor.session.calls == 2


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retryable_status_codes_are_retried(tmp_path: Path, status: int):
    path = tmp_path / "a.txt"
    path.write_text("hello world")
    extractor = _extractor([Reply(status), Reply(200, DOC)])
    assert extractor.extract(path).text == "hello world"
    assert extractor.session.calls == 2


def test_non_retryable_status_is_not_retried(tmp_path: Path):
    """A 422 means the document is bad, not the connection. Retrying is waste."""
    path = tmp_path / "a.txt"
    path.write_text("x")
    extractor = _extractor([Reply(422)])
    with pytest.raises(Exception, match="422"):
        extractor.extract(path)
    assert extractor.session.calls == 1


def test_retries_are_bounded(tmp_path: Path):
    """Persistent failure gives up after max_retries, it does not loop."""
    path = tmp_path / "a.txt"
    path.write_text("x")
    extractor = _extractor([requests.ConnectionError("down")] * 10, retries=3)
    with pytest.raises(TikaUnavailable, match="after 4 attempt"):
        extractor.extract(path)
    assert extractor.session.calls == 4          # 1 initial + 3 retries


def test_retries_can_be_disabled(tmp_path: Path):
    path = tmp_path / "a.txt"
    path.write_text("x")
    extractor = _extractor([requests.ConnectionError("down")] * 3, retries=0)
    with pytest.raises(TikaUnavailable):
        extractor.extract(path)
    assert extractor.session.calls == 1


def test_request_body_is_reopened_for_each_attempt(tmp_path: Path):
    """A retry must send the file again, not an already-consumed stream.

    This is the subtle one: `requests` reads the handle during the failed
    attempt, so reusing it would silently PUT an empty body on the retry and
    Tika would return no text for a perfectly good document.
    """
    path = tmp_path / "a.txt"
    path.write_text("hello world")
    bodies: list[bytes] = []

    class RecordingSession(ScriptedSession):
        def request(self, method, url, **kwargs):
            handle = kwargs.get("data")
            bodies.append(handle.read() if handle is not None else b"")
            return super().request(method, url, **kwargs)

    config = TikaConfig(url="http://stub", max_retries=2,
                        retry_backoff_seconds=0.001,
                        retry_backoff_max_seconds=0.002)
    extractor = TikaExtractor(
        config,
        session=RecordingSession([Reply(503), Reply(200, DOC)]),
    )
    extractor.extract(path)

    assert bodies == [b"hello world", b"hello world"]


def test_backoff_is_bounded_and_jittered():
    """Delays grow but never exceed the cap, and are not all identical."""
    config = TikaConfig(url="http://stub", retry_backoff_seconds=1.0,
                        retry_backoff_max_seconds=4.0)
    extractor = TikaExtractor(config, session=ScriptedSession([]))
    samples = [extractor._backoff(attempt) for attempt in range(8)
               for _ in range(10)]
    assert all(0.0 <= d <= 4.0 for d in samples)
    assert len(set(samples)) > 1, "full jitter should not return a constant"


def test_each_thread_gets_its_own_session():
    """requests.Session is not documented as thread-safe, so it must not be shared."""
    extractor = TikaExtractor(TikaConfig(url="http://stub"))
    # Hold the objects, not their ids: CPython recycles an address as soon as
    # a finished thread's session is collected, which would make four
    # distinct sessions look like three.
    seen: list[object] = []
    lock = threading.Lock()

    def grab():
        session = extractor.session
        # Same thread, second access: must hand back the very same object.
        assert extractor.session is session
        with lock:
            seen.append(session)

    threads = [threading.Thread(target=grab) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len({id(s) for s in seen}) == 4, "sessions were shared across threads"


def test_injected_session_is_shared_on_purpose():
    """Test stubs pass a session in; that one is used as given."""
    stub = ScriptedSession([])
    extractor = TikaExtractor(TikaConfig(url="http://stub"), session=stub)
    assert extractor.session is stub
