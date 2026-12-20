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

## Hardening checklist for production

- Supply the key through `JARVIS_DEDUP_KEY` from a secrets manager rather than
  a file on disk.
- Leave `--with-text` off; if you must use it, purge afterwards and delete the
  generated HTML reports, which embed the same text.
- Bind the Tika server to localhost.
- Pin the Tika and Tesseract versions; an upgrade changes extracted text and
  therefore fingerprints.
