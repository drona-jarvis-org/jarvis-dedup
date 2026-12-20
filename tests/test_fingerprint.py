import random

from jarvis_dedup.fingerprint import (
    Permutations,
    content_hash,
    exact_jaccard,
    minhash_error,
    minhash_jaccard,
    minhash_signature,
    shingle_hash,
)
from jarvis_dedup.normalize import normalize_text, shingles, tokenize

KEY = b"\x01" * 32
OTHER_KEY = b"\x02" * 32
PERMS = Permutations.build(128, seed=1)


def sig(text: str, perms: Permutations = PERMS, key: bytes = KEY) -> list[int]:
    tokens = tokenize(normalize_text(text))
    hashes = {shingle_hash(s, key) for s in shingles(tokens, 5)}
    return minhash_signature(hashes, perms)


def test_content_hash_is_deterministic_and_keyed():
    assert content_hash("hello world", KEY) == content_hash("hello world", KEY)
    assert content_hash("hello world", KEY) != content_hash("hello world", OTHER_KEY)
    assert content_hash("hello world", KEY) != content_hash("hello worlds", KEY)
    assert len(content_hash("x", KEY)) == 64


def test_permutations_are_reproducible():
    assert Permutations.build(64, seed=7) == Permutations.build(64, seed=7)
    assert Permutations.build(64, seed=7) != Permutations.build(64, seed=8)


def test_identical_text_gives_identical_signature():
    assert sig("alpha beta gamma delta epsilon zeta") == sig(
        "ALPHA  beta, gamma - delta epsilon zeta."
    )


def test_minhash_estimates_true_jaccard():
    rng = random.Random(42)
    words = [f"w{i}" for i in range(400)]
    base = " ".join(words)
    # Replace ~2% of the words -> similarity comfortably above 0.95.
    mutated = words[:]
    for index in rng.sample(range(len(words)), 8):
        mutated[index] = f"z{index}"
    estimate = minhash_jaccard(sig(base), sig(" ".join(mutated)))

    a = {shingle_hash(s, KEY) for s in shingles(tokenize(normalize_text(base)), 5)}
    b = {
        shingle_hash(s, KEY)
        for s in shingles(tokenize(normalize_text(" ".join(mutated))), 5)
    }
    truth = exact_jaccard(a, b)
    assert abs(estimate - truth) <= 3 * minhash_error(128)


def test_unrelated_documents_score_low():
    a = sig(" ".join(f"alpha{i}" for i in range(300)))
    b = sig(" ".join(f"beta{i}" for i in range(300)))
    assert minhash_jaccard(a, b) < 0.05


def test_exact_jaccard_edges():
    assert exact_jaccard(set(), set()) == 1.0
    assert exact_jaccard({1, 2}, set()) == 0.0
    assert exact_jaccard({1, 2, 3}, {2, 3, 4}) == 0.5


def test_empty_signature_has_full_length():
    assert len(minhash_signature(set(), PERMS)) == 128
