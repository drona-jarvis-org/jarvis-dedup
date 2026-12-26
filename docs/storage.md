# Storage

The fingerprint store holds one record per document and no document text.
Where those records live is a choice, made with a DSN.

```bash
jarvis-dedup run --store db/fingerprints.json        # default, single file
jarvis-dedup run --store sqlite:///var/lib/fp.db     # indexed
jarvis-dedup run --store mybackend://host/db         # your own
```

## Choosing a backend

| corpus size | use | why |
|---|---|---|
| up to ~10,000 documents | **json** (default) | one readable file, diffable, no dependencies |
| 10,000 – ~5 million | **sqlite** | indexed lookups, incremental writes, no server |
| beyond that, or several writers | **a custom backend** over PostgreSQL or similar | concurrency, replication, operational tooling |

### Measured, at 25,000 documents

| | json | sqlite |
|---|---|---|
| file size | 109.3 MB | 164.6 MB |
| open | 0.38 s (parses everything) | ~0 s |
| save | 1.36 s (rewrites everything) | per-row |
| fetch one record | linear scan | 2.5 µs |
| group by content hash | in memory | 0.003 s, indexed |
| probe one shortlist bucket | n/a | 3.6 µs |

SQLite is larger on disk because indexes cost space. Everything operational
improves, and one thing improves dramatically at scale: the shortlist index.

### Why the shortlist index is the real scaling limit

Finding near-duplicates needs an index over MinHash bands. The JSON backend
has nowhere to keep it, so the engine rebuilds it in memory on every run.
Measured, that costs about **9 KB per document**:

| documents | in-memory index | notes |
|---|---|---|
| 5,000 | 43.5 MB | fine |
| 25,000 | 225.4 MB | fine |
| 100,000 | 902.2 MB | uncomfortable alongside a 437 MB–1.4 GB store |
| 1,000,000 | ~9 GB (projected) | out of reach on a 16 GB machine |

The SQLite backend persists that index in a `bands` table and answers the
shortlist with a query, so the engine never builds it. That is what takes the
project from "works at 100,000" to "works at a million".

For reference, the search itself is cheap either way — measured at 100,000
documents, shortlisting plus verification took **11.72 seconds**, against 7.4
hours for exhaustive comparison. The cost at scale is storage and memory, not
arithmetic.

## DSN format

```
db/fingerprints.json                     bare path; backend inferred from extension
store.db | store.sqlite                  inferred as sqlite
json:///abs/path.json                    explicit
sqlite:///abs/path.db                    explicit
sqlite:///abs/path.db?bands=16&rows=8    with backend options
```

A bare relative path resolves against the project root. Unknown extensions
default to `json`. An unknown scheme is an error that lists what is available.

## Writing your own backend

Subclass `FingerprintBackend` and implement the abstract methods:

```python
from jarvis_dedup.storage import FingerprintBackend, register_backend

class PostgresBackend(FingerprintBackend):
    scheme = "postgresql"

    def open(self):          ...   # connect; return self
    def close(self):         ...   # release; safe to call twice
    def commit(self):        ...   # durably persist

    def read_meta(self):     ...   # store header, or None if it does not exist
    def write_meta(self, m): ...

    def get(self, file_id):  ...   # one record, or None
    def upsert(self, rec):   ...   # insert or replace, keyed on rec["file_id"]
    def delete(self, ids):   ...   # returns how many existed
    def iter_records(self):  ...   # all records, sorted by file_id
    def file_ids(self):      ...   # just the ids
    def count(self):         ...

register_backend("postgresql", PostgresBackend)
```

That is enough for a working backend. Two further methods are optional:

```python
    def group_by_hash(self, field):          # "file_sha256" | "content_hash"
        """Return {hash: [file_id, ...]} for groups larger than one, or None."""

    def candidate_pairs(self, bands, rows):
        """Return {(a, b), ...} shortlisted from a stored band index, or None."""
```

Returning `None` from either is perfectly fine — the engine then does that
work in memory, exactly as it does for the JSON backend. Implement them when
your store can answer the question faster than Python can, which for anything
with an index it can.

### Making it discoverable

In-process, `register_backend()` is enough. To ship a backend as its own
package, publish an entry point and it becomes usable with no change here:

```toml
# in your package's pyproject.toml
[project.entry-points."jarvis_dedup.storage"]
postgresql = "my_package.backend:PostgresBackend"
```

```bash
pip install my-jarvis-dedup-postgres
jarvis-dedup run --store postgresql://user@host/db
```

Entry points are discovered lazily on first lookup. A backend that fails to
import is skipped rather than crashing the run.

### Options

Everything after `?` in the DSN is passed to the constructor as keyword
arguments, with `true`/`false` and integers converted:

```
sqlite:///fp.db?bands=16&rows=8&timeout=30
    -> SqliteBackend("sqlite:///fp.db", bands=16, rows=8, timeout=30)
```

`bands` and `rows` are supplied automatically by the store, derived from the
threshold and permutation count, so a persisted band index always matches the
split the engine is using. If they disagree — because the threshold changed —
`candidate_pairs` returns `None` and the engine falls back rather than
answering from a stale index.

### Testing a new backend

`tests/test_storage.py` is parametrised over backends for exactly this
purpose. Add yours to the fixture's parameter list and the shared behavioural
suite runs against it: round-trip, replacement, sorted iteration, pruning,
persistence across reopen, key and parameter rejection, and agreement with the
other backends on engine results.

## What a record contains

```json
{
  "file_id": "folder/document.pdf",
  "file_name": "document.pdf",
  "path": "folder/document.pdf",
  "size_bytes": 26933,
  "mtime": 1763000000.0,
  "file_sha256": "13ecc979…",
  "content_hash": "7daa6476…",
  "minhash": [128 integers],
  "shingle_hashes": [N integers],
  "token_count": 3690,
  "shingle_count": 3480,
  "content_type": "text/plain; charset=UTF-8",
  "parsers": ["DefaultParser", "TextAndCSVParser"],
  "ocr_used": false,
  "status": "ok",
  "note": null
}
```

`shingle_hashes` is present only when exact scoring is enabled (the default).
There is no document text, and a test greps the real store file on every run
to keep it that way. A backend you write is bound by the same rule — see
[SECURITY.md](../SECURITY.md).

The SQLite backend promotes the queried columns out of the record and keeps
the rest as a JSON blob, and stores the MinHash signature as packed
little-endian uint64 — 1,024 bytes rather than about 2,400 as text.

## Compatibility and rebuilds

Three things make a store unreadable, each refused loudly rather than
silently mis-grouping:

- a different HMAC key (`key_id` mismatch)
- different fingerprint parameters (shingle size, permutations, seed, or any
  of the version constants)
- a different schema version

The fix in every case is `--rebuild`. The JSON layout is unchanged since
0.1.0, so upgrading the package alone does not force a rebuild.

---

## The extracted-text store

There are **two** pluggable stores, and they are deliberately separate.

| | fingerprint store | extracted-text store |
|---|---|---|
| holds | keyed hashes, MinHash signatures | **readable document text** |
| written | always | only with `--with-text` |
| DSN | `--store` / `JARVIS_DEDUP_STORE` | `--text-store` / `JARVIS_DEDUP_TEXT_STORE` |
| entry-point group | `jarvis_dedup.storage` | `jarvis_dedup.textstore` |
| base class | `FingerprintBackend` | `TextBackend` |
| ships | `json`, `sqlite` | `json`, `sqlite` |

They do not share a registry, and that is on purpose. A fingerprint backend
stores irreversible hashes — losing one is an operational problem. A text
backend stores the documents themselves, so pointing it somewhere is a
decision with a privacy consequence, and it should not be possible to make
it by accident while configuring something else.

```bash
jarvis-dedup run --with-text --text-store sqlite:///var/lib/texts.db
jarvis-dedup purge-text      --text-store sqlite:///var/lib/texts.db
```

### Writing one

`TextBackend` is a smaller contract than `FingerprintBackend`. The facade
(`TextStore`) owns everything that matters — truncation, binding text to the
digest of the bytes it came from, reconciliation — so a backend only
persists:

```python
from jarvis_dedup.textstore import TextBackend, register_text_backend

class VaultTextBackend(TextBackend):
    scheme = "vault"

    def load(self) -> dict[str, dict]: ...
    def save(self, data: dict[str, dict]) -> None: ...
    def delete(self) -> bool: ...
    def exists(self) -> bool: ...

register_text_backend("vault", VaultTextBackend)
```

Four obligations, in order of how easy they are to get wrong:

1. **`load()` must never raise.** A corrupt or absent store returns `{}`.
   Text here is a convenience for the report, never an input to matching, so
   it must not be able to stop a scan.
2. **`delete()` must genuinely remove the text.** It backs `purge-text`,
   which is a privacy control. Remove sidecars too — SQLite's `-wal` can
   hold readable text after the `.db` is gone, and the shipped backend
   deletes all three files for that reason.
3. **`open()` must have no side effects.** `exists()` and `purge-text` both
   construct a backend just to ask a question. Creating an empty store as a
   side effect of asking leaves stray files around and implies text was
   captured when none was. The shipped SQLite backend connects lazily.
4. **Restrict access as far as the platform allows.** Both shipped backends
   `chmod 0600`, and the JSON one tightens the temp file *before* the rename
   so the plaintext is never briefly world-readable under its final name.

If you write a backend that sends text off the machine, document it loudly.
It inverts the property the rest of this project is built around.

### Sizing

`text_max_chars` (default 200,000, `JARVIS_DEDUP_TEXT_MAX_CHARS`) caps what
is captured per document, so one enormous file cannot make the HTML report
unopenable. The full length is still recorded, and the entry is flagged
`truncated`, so the report can say so rather than silently showing a
fragment.

Both stores load the whole mapping into memory. For the text store that is
the current limit on how large it can usefully get; SQLite buys queryability
and transactional saves, not lower peak memory. Making the facade stream
would change that, and is not done.
