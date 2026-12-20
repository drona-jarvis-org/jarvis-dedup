"""The dedup engine: grouping over fingerprints only.

Three tiers, cheapest first:

  T0  byte-identical      equal SHA-256 of the raw file bytes
  T1  content-identical   equal HMAC-SHA256 of the normalized text
                          (different container, same words - e.g. a .docx and
                          the .pdf printed from it)
  T2  near-identical      estimated Jaccard >= threshold (default 0.95)

T2 avoids the O(n^2) comparison with MinHash LSH: signatures are cut into
`b` bands of `r` rows, a band is a candidate key, and only files that collide
in at least one band are ever compared. Two documents with similarity s collide
with probability 1 - (1 - s^r)^b, which is a sharp S-curve around the
threshold.

Groups are connected components over the surviving pairs (single-linkage).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import combinations

from .fingerprint import exact_jaccard, minhash_jaccard


# --------------------------------------------------------------------------
# union-find
# --------------------------------------------------------------------------
class UnionFind:
    def __init__(self, items: Iterable[str]) -> None:
        self.parent = {item: item for item in items}

    def find(self, item: str) -> str:
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[item] != root:  # path compression
            self.parent[item], item = root, self.parent[item]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra

    def groups(self) -> list[list[str]]:
        buckets: dict[str, list[str]] = {}
        for item in self.parent:
            buckets.setdefault(self.find(item), []).append(item)
        # sorted for a deterministic report
        return sorted(
            (sorted(members) for members in buckets.values() if len(members) > 1),
            key=lambda members: members[0],
        )


# --------------------------------------------------------------------------
# LSH band selection
# --------------------------------------------------------------------------
def select_bands(
    threshold: float, num_perm: int, target_recall: float = 0.995
) -> tuple[int, int]:
    """Pick (bands, rows) that recall at least `target_recall` at `threshold`.

    A pair with similarity s collides in at least one band with probability
    1 - (1 - s**r)**b. Deeper bands (large r) mean fewer candidate pairs but
    also miss genuine duplicates: the textbook "optimal" split for t=0.95 and
    128 permutations is 4x32, which recalls only ~58% of true 0.95 pairs.

    Duplicate detection cares far more about misses than about wasted work -
    every candidate is verified afterwards anyway - so we take the *fewest
    candidates* among the splits that still clear the recall target, and fall
    back to the highest-recall split if none do.
    """
    divisors = [b for b in range(1, num_perm + 1) if num_perm % b == 0]
    qualifying = [
        (b, num_perm // b)
        for b in divisors
        if _collision_prob(threshold, b, num_perm // b) >= target_recall
    ]
    if qualifying:
        # Largest r == deepest bands == fewest candidate pairs.
        return max(qualifying, key=lambda br: br[1])
    return max(
        ((b, num_perm // b) for b in divisors),
        key=lambda br: _collision_prob(threshold, br[0], br[1]),
    )


def _collision_prob(s: float, b: int, r: int) -> float:
    """Probability that a pair with similarity s shares at least one band."""
    return 1.0 - (1.0 - s**r) ** b


def band_keys(signature: Sequence[int], bands: int, rows: int) -> list[tuple]:
    """One hashable key per band."""
    return [
        (band, tuple(signature[band * rows : (band + 1) * rows]))
        for band in range(bands)
    ]


# --------------------------------------------------------------------------
# results
# --------------------------------------------------------------------------
@dataclass
class Pair:
    a: str
    b: str
    similarity: float
    method: str  # "minhash_estimate" | "exact_jaccard" | "identical_hash"


@dataclass
class Group:
    kind: str                     # "byte_identical" | "content_identical" | "near_duplicate"
    members: list[str]
    similarity_min: float = 1.0
    pairs: list[Pair] = field(default_factory=list)
    shared_hash: str | None = None


@dataclass
class DedupResult:
    byte_identical: list[Group] = field(default_factory=list)
    content_identical: list[Group] = field(default_factory=list)
    near_duplicate: list[Group] = field(default_factory=list)
    candidate_pairs: int = 0
    compared_pairs: int = 0
    bands: int = 0
    rows: int = 0
    # Every scored pair, including sub-threshold ones: "near misses" are the
    # most useful thing in the report when tuning the threshold.
    scored_pairs: list[Pair] = field(default_factory=list)


# --------------------------------------------------------------------------
# engine
# --------------------------------------------------------------------------
def group_by_hash(
    records: Sequence[dict], field_name: str, kind: str, backend=None
) -> list[Group]:
    """Exact-duplicate grouping: bucket records by a hash field.

    If the backend can answer this with a query (an indexed store can), let it:
    that avoids pulling every record through memory just to bucket them.
    """
    buckets: dict[str, list[str]] | None = None
    if backend is not None:
        buckets = backend.group_by_hash(field_name)
    if buckets is None:
        buckets = {}
        for record in records:
            value = record.get(field_name)
            if value:
                buckets.setdefault(value, []).append(record["file_id"])
    groups = [
        Group(kind=kind, members=sorted(ids), similarity_min=1.0, shared_hash=digest)
        for digest, ids in buckets.items()
        if len(ids) > 1
    ]
    return sorted(groups, key=lambda g: g.members[0])


def find_near_duplicates(
    records: Sequence[dict],
    threshold: float,
    num_perm: int,
    use_exact_jaccard: bool = False,
    lsh_min_files: int = 500,
    backend=None,
) -> tuple[list[Group], list[Pair], int, int, int]:
    """Candidate generation, verification, then connected components.

    Below `lsh_min_files` documents every pair is compared directly: n^2/2 is
    trivial at that size and it removes LSH recall loss entirely. Above it,
    MinHash LSH prunes the candidate set.

    Returns (groups, all_scored_pairs, candidate_pairs, bands, rows); bands and
    rows are 0 when the brute-force path was taken.
    """
    usable = [r for r in records if r.get("minhash")]
    if len(usable) < 2:
        return [], [], 0, 0, 0

    by_id = {r["file_id"]: r for r in usable}

    if len(usable) < lsh_min_files:
        bands = rows = 0
        candidates = set(combinations(sorted(by_id), 2))
    else:
        bands, rows = select_bands(threshold, num_perm)
        # An indexed store can shortlist from a persisted band index, which
        # removes the in-memory index entirely (~9 KB/document). A backend
        # that has no such index returns None, and we build one here instead.
        stored = backend.candidate_pairs(bands, rows) if backend is not None else None
        if stored is not None:
            candidates = {p for p in stored if p[0] in by_id and p[1] in by_id}
        else:
            candidates = _index_in_memory(usable, bands, rows)

    scored: list[Pair] = []
    accepted: list[Pair] = []
    for a, b in sorted(candidates):
        similarity, method = _similarity(by_id[a], by_id[b], use_exact_jaccard)
        pair = Pair(a=a, b=b, similarity=round(similarity, 6), method=method)
        scored.append(pair)
        if similarity >= threshold:
            accepted.append(pair)
    scored.sort(key=lambda p: (-p.similarity, p.a, p.b))

    if not accepted:
        return [], scored, len(candidates), bands, rows

    union = UnionFind(by_id)
    for pair in accepted:
        union.union(pair.a, pair.b)

    pairs_by_root: dict[str, list[Pair]] = {}
    for pair in accepted:
        pairs_by_root.setdefault(union.find(pair.a), []).append(pair)

    groups: list[Group] = []
    for members in union.groups():
        group_pairs = pairs_by_root.get(union.find(members[0]), [])
        groups.append(
            Group(
                kind="near_duplicate",
                members=members,
                similarity_min=min((p.similarity for p in group_pairs), default=1.0),
                pairs=sorted(group_pairs, key=lambda p: (p.a, p.b)),
            )
        )
    return groups, scored, len(candidates), bands, rows


def _index_in_memory(
    usable: list[dict], bands: int, rows: int
) -> set[tuple[str, str]]:
    """Build an LSH band index in memory and read the candidate pairs off it.

    Used when the store has no band index of its own (the JSON backend), or
    when no backend was supplied at all.
    """
    buckets: dict[tuple, list[str]] = {}
    for record in usable:
        for key in band_keys(record["minhash"], bands, rows):
            buckets.setdefault(key, []).append(record["file_id"])
    candidates: set[tuple[str, str]] = set()
    for members in buckets.values():
        if len(members) > 1:
            candidates.update(combinations(sorted(set(members)), 2))
    return candidates


def _similarity(
    rec_a: dict, rec_b: dict, use_exact_jaccard: bool
) -> tuple[float, str]:
    """Score one candidate pair, preferring the most accurate method available."""
    if rec_a.get("content_hash") and rec_a["content_hash"] == rec_b.get("content_hash"):
        return 1.0, "identical_hash"
    if use_exact_jaccard and "shingle_hashes" in rec_a and "shingle_hashes" in rec_b:
        return (
            exact_jaccard(set(rec_a["shingle_hashes"]), set(rec_b["shingle_hashes"])),
            "exact_jaccard",
        )
    return minhash_jaccard(rec_a["minhash"], rec_b["minhash"]), "minhash_estimate"


def run_dedup(
    records: Sequence[dict],
    threshold: float,
    num_perm: int,
    use_exact_jaccard: bool = False,
    include_exact_in_near: bool = False,
    lsh_min_files: int = 500,
    backend=None,
) -> DedupResult:
    """Full three-tier dedup over stored records (no text involved).

    `backend` is optional. When given, tiers that the backend can answer with
    a query are delegated to it; otherwise everything happens in memory.
    """
    result = DedupResult()
    result.byte_identical = group_by_hash(
        records, "file_sha256", "byte_identical", backend)
    result.content_identical = group_by_hash(
        records, "content_hash", "content_identical", backend)

    near, scored, candidates, bands, rows = find_near_duplicates(
        records, threshold, num_perm, use_exact_jaccard, lsh_min_files, backend
    )
    result.scored_pairs = scored
    result.candidate_pairs = candidates
    result.compared_pairs = candidates
    result.bands, result.rows = bands, rows

    if include_exact_in_near:
        result.near_duplicate = near
    else:
        # Drop groups that are nothing but an exact-duplicate set already
        # reported in tier T1, so the near-dup section shows real variants.
        exact_sets = {frozenset(g.members) for g in result.content_identical}
        result.near_duplicate = [
            g for g in near if frozenset(g.members) not in exact_sets
        ]
    return result
