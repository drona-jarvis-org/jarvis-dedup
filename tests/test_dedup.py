import random

from jarvis_dedup.dedup import (
    UnionFind,
    _collision_prob,
    band_keys,
    run_dedup,
    select_bands,
)
from jarvis_dedup.fingerprint import (
    Permutations,
    content_hash,
    minhash_signature,
    shingle_hash,
)
from jarvis_dedup.normalize import normalize_text, shingles, tokenize

KEY = b"\x03" * 32
NUM_PERM = 128
PERMS = Permutations.build(NUM_PERM, seed=1)


def record(file_id: str, text: str, file_bytes: str | None = None) -> dict:
    normalized = normalize_text(text)
    hashes = {shingle_hash(s, KEY) for s in shingles(tokenize(normalized), 5)}
    return {
        "file_id": file_id,
        "file_name": file_id,
        "path": file_id,
        "status": "ok",
        "file_sha256": file_bytes or f"bytes-of-{file_id}",
        "content_hash": content_hash(normalized, KEY),
        "minhash": minhash_signature(hashes, PERMS),
        "shingle_hashes": sorted(hashes),
        "token_count": len(normalized.split()),
        "size_bytes": len(text),
    }


def words(n: int, prefix: str = "w") -> list[str]:
    return [f"{prefix}{i}" for i in range(n)]


def test_union_find_components():
    uf = UnionFind(["a", "b", "c", "d", "e"])
    uf.union("a", "b")
    uf.union("b", "c")
    uf.union("d", "e")
    assert uf.groups() == [["a", "b", "c"], ["d", "e"]]


def test_union_find_skips_singletons():
    assert UnionFind(["a", "b"]).groups() == []


def test_select_bands_meets_recall_target():
    bands, rows = select_bands(0.95, 128)
    assert bands * rows == 128
    # A true 0.95 pair must almost never be missed at candidate generation.
    assert _collision_prob(0.95, bands, rows) >= 0.995
    # ...while clearly unrelated pairs are still pruned.
    assert _collision_prob(0.30, bands, rows) < 0.05


def test_band_keys_partition_the_signature():
    signature = list(range(128))
    keys = band_keys(signature, 8, 16)
    assert len(keys) == 8
    flattened = [v for _, band in keys for v in band]
    assert flattened == signature


def test_byte_identical_group():
    records = [
        record("a.txt", "hello there", file_bytes="same"),
        record("b.txt", "hello there", file_bytes="same"),
        record("c.txt", "different content entirely here", file_bytes="other"),
    ]
    result = run_dedup(records, 0.95, NUM_PERM)
    assert [g.members for g in result.byte_identical] == [["a.txt", "b.txt"]]


def test_exact_content_duplicates_across_formats():
    # Same words, different container/formatting -> different bytes, same text.
    records = [
        record("report.pdf", "Quarterly Revenue Report 2026 \u2014 Total: 1,200 USD."),
        record("report.docx", "quarterly   revenue report 2026 total 1 200 usd"),
        record("unrelated.txt", " ".join(words(50, "x"))),
    ]
    result = run_dedup(records, 0.95, NUM_PERM)
    assert result.byte_identical == []
    assert [g.members for g in result.content_identical] == [
        ["report.docx", "report.pdf"]
    ]


def test_near_duplicate_detected_and_exact_group_excluded():
    rng = random.Random(7)
    base = words(1000)
    mutated = base[:]
    # A 5-word shingle window means one edited word perturbs 5 shingles, so a
    # 0.2% word edit lands around 0.98 Jaccard - just inside the 0.95 band.
    for index in rng.sample(range(len(base)), 2):
        mutated[index] = f"changed{index}"

    records = [
        record("v1.txt", " ".join(base)),
        record("v2.txt", " ".join(mutated)),
        record("copy.txt", " ".join(base)),          # exact dup of v1
        record("other.txt", " ".join(words(1000, "q"))),
    ]
    result = run_dedup(records, 0.95, NUM_PERM, use_exact_jaccard=True)

    assert [g.members for g in result.content_identical] == [["copy.txt", "v1.txt"]]
    near = result.near_duplicate
    assert len(near) == 1
    assert near[0].members == ["copy.txt", "v1.txt", "v2.txt"]
    assert near[0].similarity_min >= 0.95
    assert "other.txt" not in near[0].members


def test_below_threshold_is_not_grouped():
    rng = random.Random(11)
    base = words(300)
    mutated = base[:]
    for index in rng.sample(range(len(base)), 90):  # ~30% edit
        mutated[index] = f"changed{index}"
    records = [record("a.txt", " ".join(base)), record("b.txt", " ".join(mutated))]
    result = run_dedup(records, 0.95, NUM_PERM, use_exact_jaccard=True)
    assert result.near_duplicate == []


def test_results_are_stable_across_runs():
    records = [
        record("a.txt", " ".join(words(200))),
        record("b.txt", " ".join(words(200))),
    ]
    first = run_dedup(records, 0.95, NUM_PERM)
    second = run_dedup(list(reversed(records)), 0.95, NUM_PERM)
    assert [g.members for g in first.content_identical] == [
        g.members for g in second.content_identical
    ]
