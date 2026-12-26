"""Irreversible fingerprints.

Nothing in this module can be inverted back into document text:

* ``content_hash`` - HMAC-SHA256 over the normalized text. Keyed, so an
  attacker who steals the JSON DB cannot even confirm a *guessed* document
  without also stealing the key file.
* ``minhash`` - a vector of `num_perm` 61-bit minima over HMAC-hashed word
  shingles. It supports an unbiased estimate of Jaccard similarity while
  discarding which shingles produced each minimum.

Determinism: given the same key, the same params and the same normalized text,
every value here is bit-for-bit reproducible on any machine and any Python
build. No PRNG without an explicit seed, no set/dict iteration order, no
hash randomisation (``hash()`` is never used).
"""

from __future__ import annotations

import hashlib
import hmac
import random
from dataclasses import dataclass

# Mersenne prime 2**61 - 1. Universal hashing over this field keeps every
# permuted value inside 61 bits, so signatures stay JSON-friendly integers.
_MERSENNE = (1 << 61) - 1
_MAX_HASH = _MERSENNE - 1


def content_hash(normalized_text: str, key: bytes) -> str:
    """Keyed digest of the whole normalized document -> exact-duplicate key."""
    return hmac.new(key, normalized_text.encode("utf-8"), hashlib.sha256).hexdigest()


def file_hash(path, chunk_size: int = 1 << 20) -> str:
    """Unkeyed SHA-256 of the raw bytes -> byte-identical-file detection.

    Unkeyed on purpose: this one is about file identity, is useful across
    machines, and reveals nothing beyond "these two files are the same file".
    """
    with open(path, "rb") as handle:
        return stream_hash(handle, chunk_size)


def stream_hash(handle, chunk_size: int = 1 << 20) -> str:
    """Same digest as :func:`file_hash`, over an already-open binary stream.

    Remote sources (SMB, SFTP, object stores, Graph) hand back a file-like
    object, not a path. Chunked so a multi-gigabyte object never has to be
    resident to be hashed.
    """
    digest = hashlib.sha256()
    while chunk := handle.read(chunk_size):
        digest.update(chunk)
    return digest.hexdigest()


def bytes_hash(data: bytes) -> str:
    """Same digest as :func:`file_hash`, over bytes already in hand."""
    return hashlib.sha256(data).hexdigest()


def shingle_hash(shingle: str, key: bytes) -> int:
    """Keyed 61-bit hash of one shingle."""
    mac = hmac.new(key, shingle.encode("utf-8"), hashlib.sha256).digest()
    return int.from_bytes(mac[:8], "big") & _MAX_HASH


@dataclass(frozen=True)
class Permutations:
    """The (a, b) coefficient family for h_i(x) = (a_i * x + b_i) mod p."""

    a: tuple[int, ...]
    b: tuple[int, ...]

    @classmethod
    def build(cls, num_perm: int, seed: int) -> Permutations:
        # random.Random(seed) with an int seed is specified by CPython and
        # stable across versions/platforms, which is what determinism needs.
        rng = random.Random(seed)
        a = tuple(rng.randint(1, _MERSENNE - 1) for _ in range(num_perm))
        b = tuple(rng.randint(0, _MERSENNE - 1) for _ in range(num_perm))
        return cls(a, b)


def minhash_signature(
    shingle_hashes: set[int], perms: Permutations
) -> list[int]:
    """MinHash signature of a shingle-hash set.

    For each permutation i, keep min over all shingles of (a_i*x + b_i) mod p.
    P(sig_a[i] == sig_b[i]) == Jaccard(A, B), so the fraction of matching
    positions is an unbiased estimator of the Jaccard similarity.
    """
    n = len(perms.a)
    if not shingle_hashes:
        return [_MAX_HASH] * n
    signature = [_MAX_HASH] * n
    a_coeffs, b_coeffs = perms.a, perms.b
    for x in shingle_hashes:
        for i in range(n):
            value = (a_coeffs[i] * x + b_coeffs[i]) % _MERSENNE
            if value < signature[i]:
                signature[i] = value
    return signature


def minhash_jaccard(sig_a: list[int], sig_b: list[int]) -> float:
    """Estimated Jaccard similarity from two equal-length signatures."""
    if len(sig_a) != len(sig_b):
        raise ValueError("signatures of different length are not comparable")
    if not sig_a:
        return 0.0
    matches = sum(1 for x, y in zip(sig_a, sig_b, strict=True) if x == y)
    return matches / len(sig_a)


def exact_jaccard(set_a: set[int], set_b: set[int]) -> float:
    """True Jaccard over stored shingle-hash sets (opt-in, no estimation)."""
    if not set_a and not set_b:
        return 1.0
    union = len(set_a | set_b)
    return (len(set_a & set_b) / union) if union else 0.0


def minhash_error(num_perm: int) -> float:
    """Standard error of the MinHash estimate: 1 / sqrt(num_perm)."""
    return num_perm ** -0.5


@dataclass(frozen=True)
class Fingerprint:
    content_hash: str
    minhash: list[int]
    token_count: int
    shingle_count: int
    shingle_hashes: list[int] | None = None


def fingerprint_text(
    normalized_text: str,
    tokens: list[str],
    shingle_list: list[str],
    key: bytes,
    perms: Permutations,
    store_shingle_hashes: bool = False,
) -> Fingerprint:
    hashes = {shingle_hash(s, key) for s in shingle_list}
    return Fingerprint(
        content_hash=content_hash(normalized_text, key),
        minhash=minhash_signature(hashes, perms),
        token_count=len(tokens),
        shingle_count=len(hashes),
        # sorted() so the JSON DB is byte-stable across runs
        shingle_hashes=sorted(hashes) if store_shingle_hashes else None,
    )
