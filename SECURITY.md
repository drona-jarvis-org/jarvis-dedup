# Security Policy

## Reporting a vulnerability

Please report security issues privately, not as a public issue.

Use GitHub's [private vulnerability
reporting](https://github.com/drona-jarvis-org/jarvis-dedup/security/advisories/new),
or email **abhijit.chaudhry@seclore.com** with "jarvis-dedup security" in the
subject.

Please include what the issue allows an attacker to do, how to reproduce it,
and the version or commit affected. You can expect an acknowledgement within a
few working days.

## Supported versions

| version | supported |
|---|---|
| 0.2.x | yes |
| < 0.2 | no |

## The security model, so you know what counts as a vulnerability

This project is built so that the **fingerprint store reveals nothing about
the documents it describes**. Anything that breaks that is a vulnerability.

What is protected:

- The store holds only keyed hashes and MinHash signatures. There is no
  document text in it, and a test asserts this against the real file on every
  run.
- Content hashes are **keyed** (HMAC-SHA256), so holding the store alone does
  not let you confirm a guessed document by hashing it yourself.
- The key lives outside the store, in a `0600` file or the `JARVIS_DEDUP_KEY`
  environment variable. **On Windows** POSIX mode bits are ignored, so the key
  file and the opt-in text store are protected by directory permissions alone;
  prefer supplying the key through the environment there.

What is *not* protected, and is documented rather than hidden:

- **Metadata leaks.** The store records file names, sizes and word counts.
  Those reveal document length and naming, by design.
- **Key plus store together.** Anyone holding both can test guessed five-word
  phrases against the shingle hashes. Protect the key accordingly.
- **The opt-in text store.** `--with-text` writes extracted text in clear to
  `db/extracted_text.json` and embeds it in the HTML report. This is off by
  default, warned about at runtime, flagged with a red banner in the report,
  and removable with `jarvis-dedup purge-text`. Using it on sensitive
  documents is a deliberate choice, not a vulnerability.
- **The Tika server.** Documents are sent to it over HTTP. Run it on
  localhost or a trusted network; it is not hardened for hostile input and
  upstream Tika advisories apply.

## Keeping credentials out of the repository

Four independent layers, because any one of them can be bypassed:

1. **`.gitignore`** covers the usual credential files, so they cannot be
   staged by accident.
2. **A pre-commit hook** (`./scripts/install-hooks.sh`) refuses to commit
   anything matching a credential pattern, including a token or a
   `user:password` pair embedded in a URL.
3. **CI** runs the same scan across the entire history on every push.
4. **GitHub push protection** blocks known token formats at the remote, even
   if every local guard is skipped.

Run the scan yourself at any time:

```bash
./scripts/check-secrets.sh --all        # working tree
./scripts/check-secrets.sh --history    # every commit ever made
```

**If a credential is ever committed:** revoke it first, before anything else.
Rewriting history does not help — the value was exposed the moment it was
pushed, and forks, clones, caches and CI logs may still hold it. Revoke,
then rewrite, in that order.

A common way this happens is a remote URL with the token inlined:

```bash
git remote -v
# origin  https://<A-REAL-TOKEN-HERE>@github.com/org/repo.git  <- leaked
```

That lives in `.git/config`, which git never pushes, so it will not appear in
the repository — but it is exposed in screen shares, backups, support
bundles and anything that copies the working directory. Fix it with:

```bash
git remote set-url origin https://github.com/org/repo.git
gh auth login        # let the credential helper hold the token instead
```

## Hardening checklist for production

- Supply the key through `JARVIS_DEDUP_KEY` from a secrets manager rather than
  a file on disk.
- Leave `--with-text` off; if you must use it, purge afterwards and delete the
  generated HTML reports, which embed the same text.
- Bind the Tika server to localhost.
- Pin the Tika and Tesseract versions; an upgrade changes extracted text and
  therefore fingerprints.
