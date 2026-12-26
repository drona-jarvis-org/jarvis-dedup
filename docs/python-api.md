# Using jarvis_dedup from code

```bash
pip install jarvis-dedup
```

Two entry points, for two genuinely different questions.

---

## "Are these two documents the same?"

```python
from jarvis_dedup import compare_files

result = compare_files("contract.pdf", "contract-v2.docx")

result.tier          # 'same-content'
result.similarity    # 1.0
result.same_bytes    # False - different files
result.same_content  # True  - identical text
result.ocr_used      # False
bool(result)         # True for any duplicate tier
```

**This persists nothing.** No store is created, no `.secret_key` is written,
and the HMAC key exists only for the duration of the call. A throwaway
question leaves no trace of either document — which matters, because this is
the call people reach for first and the one most likely to be pointed at
something sensitive.

A test asserts that no file appears on disk during a comparison.

### The four verdicts

| tier | meaning |
|---|---|
| `identical` | the raw bytes match — same file, copied |
| `same-content` | different bytes, identical text once normalised. The PDF and the DOCX of one contract |
| `near-duplicate` | similarity at or above the threshold |
| `distinct` | below the threshold |

### Variants

```python
from jarvis_dedup import compare_texts, compare_bytes

# Text you already have. No Tika needed at all - the cheapest call here.
compare_texts(left_text, right_text, threshold=0.90)

# Documents that never touch a disk: an upload handler, a queue consumer.
compare_bytes(upload_a, upload_b, left_name="a.pdf", right_name="b.pdf")
```

All three accept `threshold`, `shingle_size`, `num_perm`, `minhash_seed` and
`approx`, with the same defaults and meanings as the CLI.

---

## "Is this document already in my corpus?"

```python
from jarvis_dedup import Deduper

with Deduper(store="sqlite:///fingerprints.db") as dd:
    dd.add_folder("/mnt/share/legal")

    for hit in dd.find_similar("incoming.pdf"):
        print(hit.tier, round(hit.similarity, 3), hit.path)
```

This *does* persist — fingerprints go to the store and the HMAC key is
created if absent, because a corpus you cannot add to incrementally is not a
corpus. Still no extracted text, unless you pass `with_text=True`.

A store written here is the same one `jarvis-dedup` writes. Either can read
the other's.

### Two deliberate differences from the CLI

**`add_folder` does not prune.** The CLI scans one tree and drops records for
files no longer in it. A caller assembling a corpus from several folders
would otherwise have every *other* folder silently deleted. Pass
`prune=True` for the CLI's behaviour.

**`find_similar` does not index the query.** Asking a question should not
change the answer to the next one. Pass `index=True` if you want it added.

### What you can query with

```python
dd.find_similar("/path/to/file.pdf")   # a path  - extracted, then compared
dd.find_similar(raw_bytes)             # bytes   - never touches disk
dd.find_similar("some text")           # text    - no Tika call at all
```

### Other methods

```python
dd.add_file("one.pdf")                 # index a single file
dd.add_source(source)                  # index a remote source (below)
dd.groups()                            # group the whole corpus
len(dd)                                # how many documents are indexed
dd.save()                              # flush without closing
```

---

## Reading from somewhere other than a local disk

```python
from jarvis_dedup.sources import open_source

with open_source("smb://fileserver/legal") as src:
    dd.add_source(src)
```

| target | needs |
|---|---|
| `/mnt/share`, `//server/share` | nothing — a mounted share is just a path |
| `smb://host/share` | `pip install "jarvis-dedup[remote]"` |
| `sftp://host/path` | `pip install "jarvis-dedup[remote]"` |
| `s3://bucket/prefix` | `pip install "jarvis-dedup[s3]"` |
| `az://…`, `gs://…` | `pip install "jarvis-dedup[azure]"` / `[gcs]` |
| `onedrive://me/Documents` | `pip install "jarvis-dedup[sharepoint]"` |
| `sharepoint://host/sites/Legal` | `pip install "jarvis-dedup[sharepoint]"` |

**If the share is already mounted, mount it and move on.** An SMB or NFS
mount is a path; it needs no connector and no extra dependency. The
connectors exist for when mounting is not an option.

Remote protocols go through [fsspec](https://filesystem-spec.readthedocs.io),
so credentials come from whatever mechanism that protocol's own driver
already uses — an AWS profile, an SSH agent, a keyring entry. **This project
stores no credentials.**

### SharePoint and OneDrive

Authentication is device-code by default: you are shown a code, you sign in
at microsoft.com, and the token lives in memory for the process. Nothing is
written to disk.

```python
from jarvis_dedup.sources import open_source
from jarvis_dedup.sources.graph import device_code_token

token = device_code_token(client_id="<your app registration>", tenant="<tenant>")
with open_source("sharepoint://contoso.sharepoint.com/sites/Legal",
                 token_provider=token) as src:
    dd.add_source(src)
```

Read-only scopes: `Files.Read.All`, and `Sites.Read.All` for SharePoint
libraries.

Two things make this better than mounting the drive:

**It does not download what it does not need.** Graph reports a content hash
for every file. Byte-identical duplicates — the largest category in most
corporate tenants — are found from the listing alone, and only the survivors
are transferred for text extraction. On a tenant of any size this is the
difference between a feasible scan and an egress bill.

A record created this way carries `extracted: false` and the `source_hash`
that justified it, so you can always tell an inherited fingerprint from an
extracted one.

**It asks what changed.** `source.delta(token)` returns only what moved since
last time, plus a token for next time.

### Writing your own source

```python
from jarvis_dedup.sources import Source, SourceItem, register_source

class MySource(Source):
    scheme = "mine"
    def list(self): ...     # yield SourceItem, in a deterministic order
    def open(self, item): ...  # return a binary stream

register_source("mine", MySource)
```

Or ship it as a plugin, discovered with no code change on this side:

```toml
[project.entry-points."jarvis_dedup.sources"]
mine = "mypkg.source:MySource"
```

Three fields on `SourceItem` are worth filling in if your backend can:

- `content_hash` — `algorithm:value`. Enables the no-download path above.
  Only ever compared between items reporting the *same* algorithm.
- `version` — any opaque change token. Makes re-scans cheap.
- `key` — must be stable across runs for the same document; it becomes the
  store's `file_id`.

**Order must be deterministic.** The project's reproducibility guarantee
depends on two runs over an unchanged source seeing the same items in the
same order.
