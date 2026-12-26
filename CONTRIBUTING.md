# Contributing to jarvis-dedup

Thanks for taking an interest. This document covers how to get set up, what
the project expects from a change, and the one rule that is specific to this
codebase and easy to break by accident.

## The one rule that matters most

**Document text must never reach disk.**

Text exists only as a local variable inside the fingerprinting step and is
discarded once the hashes are computed. The single exception is the opt-in
`--with-text` store, which is explicitly marked, written with `0600`
permissions, and never enabled by default.

If a change makes text — or anything from which text could be recovered —
reach the fingerprint store, a report, or a log line, that change will not be
merged. `tests/test_pipeline.py::test_db_stores_no_plaintext` greps the real
store file on every run; please do not weaken it.

## Install the hooks before your first commit

```bash
./scripts/install-hooks.sh
```

This points git at `.githooks/`, which refuses to commit or push anything
that looks like a credential — tokens, keys, and the easy one to miss, a
username and password embedded in a URL. CI runs the same scan over the whole
history on every push, and GitHub push protection blocks known token formats
at the remote.

If it fires on a genuine false positive (a fixture, an example in the docs),
`git commit --no-verify` gets past it. If it fires on something real, **revoke
the credential first** — deleting it from the file does not un-leak it.

## Getting set up

```bash
git clone https://github.com/drona-jarvis-org/jarvis-dedup.git
cd jarvis-dedup
python3 -m venv .venv
./.venv/bin/pip install -e ".[dev]"
./.venv/bin/python -m pytest          # the whole suite, no Tika needed
```

The test suite uses a stub in place of the Tika server, so everything after
text extraction runs its real code path without any external service. You only
need a running Tika server to exercise extraction itself:

```bash
./scripts/start_tika.sh -d            # falls back to a cached JAR if no Docker
./.venv/bin/jarvis-dedup doctor
```

## Before you open a pull request

```bash
./.venv/bin/python -m pytest          # must pass
./.venv/bin/ruff check .              # must be clean
./.venv/bin/mypy                      # must be clean
./scripts/check-secrets.sh --all      # must find nothing
```

Please also:

- **Add a test.** Every bug fixed so far in this project has a regression test
  named after the thing that went wrong. Follow that pattern.
- **Say why, not what, in comments.** The code says what it does. Comments
  should explain the reasoning that is not obvious from reading it — why a
  constant has that value, why a tempting simpler approach is wrong.
- **Update the docs** when behaviour changes, and add a CHANGELOG entry.

## Changes that require extra care

### Anything that alters a fingerprint

Normalisation rules, shingling, hashing, extraction post-processing and OCR
settings all change the fingerprints a document produces. Two fingerprints
built under different rules are not comparable, and comparing them silently
produces wrong groups.

If your change alters any of them, you **must** bump the matching version
constant in `src/jarvis_dedup/config.py`:

| you changed | bump |
|---|---|
| `normalize_text()` output | `NORMALIZER_VERSION` |
| hash construction, shingling, MinHash | `FINGERPRINT_VERSION` |
| extraction post-processing | `EXTRACTOR_VERSION` |
| a Tika or OCR setting | nothing — `tika_settings_id` is derived |

These are written into the store, and a mismatch refuses the run with a
message telling the operator to rebuild. That refusal is the feature.

### Determinism

Results must be reproducible across machines. Three habits protect that:

- never use `hash()` — Python randomises it per process
- never let set or dict iteration order reach an output; sort first
- seed any random number generator explicitly

### Adding a storage backend

Subclass `FingerprintBackend` and implement the abstract methods. The two bulk
hooks (`group_by_hash`, `candidate_pairs`) are optional — return `None` and
the engine does the work in memory instead. See
[docs/storage.md](docs/storage.md) for the full contract.

New backends should pass the shared suite in `tests/test_storage.py`, which is
parametrised over backends precisely so a new one can be added to the list.

## Reporting bugs

Please include the output of `jarvis-dedup config` and `jarvis-dedup doctor`,
your Tika and Tesseract versions, and — if the issue is about matching — the
similarity scores involved.

**Do not attach documents containing personal or confidential data.** If you
need to demonstrate a content issue, `scripts/make_samples.py` generates
synthetic files that exercise all three tiers.

## Security issues

Please do not open a public issue. See [SECURITY.md](SECURITY.md).

## Licence

By contributing you agree that your contributions are licensed under the MIT
Licence, the same terms that cover the project.
