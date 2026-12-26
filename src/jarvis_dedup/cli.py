"""Command line interface.

    jarvis-dedup run       scan + report   (the usual command)
    jarvis-dedup scan      extract + fingerprint into the JSON db
    jarvis-dedup report    group from the db only, no Tika needed
    jarvis-dedup doctor    check Tika server + OCR availability
    jarvis-dedup stats     summarise the db
    jarvis-dedup formats   list the file formats that can be read
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from . import formats as formats_mod
from .config import ENV_VARS, Config, FingerprintParams
from .dedup import run_dedup, select_bands
from .extract import TikaExtractor, TikaUnavailable
from .html_report import write_html
from .pipeline import ScanStats, scan
from .report import build_report, render_text, write_report
from .sources.fsspec_source import is_remote_uri
from .storage import available_backends
from .store import FingerprintStore, key_id, load_or_create_key
from .textstore import TextStore, available_text_backends

log = logging.getLogger("jarvis_dedup")
_LOG_PATH: Path | None = None


def setup_logging(log_dir: Path, stamp: str, verbose: bool) -> Path:
    """Configure logging once per process (run = scan + report share a log)."""
    global _LOG_PATH
    if _LOG_PATH is not None:
        return _LOG_PATH
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"run_{stamp}.log"
    handlers: list[logging.Handler] = [
        logging.FileHandler(log_path, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ]
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    _LOG_PATH = log_path
    return log_path


def build_config(args: argparse.Namespace) -> Config:
    config = Config.from_env(getattr(args, "config", None))
    if args.root:
        # Rebuild so every default path re-roots under the new project root.
        config = Config(root=Path(args.root).resolve(), tika=config.tika)
    if args.input:
        config.input_dir = Path(args.input).resolve()
    if store_dsn := (getattr(args, "store", None) or getattr(args, "db", None)):
        config.store_dsn = str(store_dsn)
        config.sources["store_dsn"] = "cli"
        config.__post_init__()
    if getattr(args, "tika_url", None):
        config.tika.url = args.tika_url
    if getattr(args, "ocr_language", None):
        config.tika.ocr_language = args.ocr_language
    if getattr(args, "ocr_psm", None):
        config.tika.ocr_page_seg_mode = args.ocr_psm
    if getattr(args, "threshold", None) is not None:
        config.near_threshold = args.threshold
    if getattr(args, "workers", None) is not None:
        config.workers = args.workers
        config.sources["workers"] = "cli"
    if text_dsn := getattr(args, "text_store", None):
        config.text_dsn = str(text_dsn)
        config.sources["text_dsn"] = "cli"
        config.__post_init__()
    if getattr(args, "text_max_chars", None) is not None:
        config.text_max_chars = args.text_max_chars
        config.sources["text_max_chars"] = "cli"
    config.params = FingerprintParams(
        shingle_size=getattr(args, "shingle_size", None) or config.params.shingle_size,
        num_perm=getattr(args, "num_perm", None) or config.params.num_perm,
        store_shingle_hashes=not getattr(args, "approx", False),
        tika_settings_id=config.tika.settings_id(),
    )
    return config


def open_store(config: Config, rebuild: bool) -> tuple[FingerprintStore, bytes]:
    key = load_or_create_key(config.key_path)
    # Backends that keep a band index need the same split the engine uses, so
    # a shortlist read back from the store means the same thing.
    bands, rows = select_bands(config.near_threshold, config.params.num_perm)
    store = FingerprintStore(config.store_dsn, config.params, key,
                             bands=bands, rows=rows)
    if not rebuild:
        store.load()
    return store, key


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------
def cmd_doctor(args: argparse.Namespace) -> int:
    config = build_config(args)
    extractor = TikaExtractor(config.tika)
    print(f"tika url      : {config.tika.url}")
    try:
        version = extractor.version()
    except TikaUnavailable as exc:
        print(f"tika status   : UNAVAILABLE\n  {exc}")
        return 2
    print(f"tika version  : {version}")
    try:
        ocr = extractor.ocr_available()
    except TikaUnavailable as exc:
        print(f"ocr status    : UNKNOWN ({exc})")
        return 2
    print(f"ocr (tesseract): {'AVAILABLE' if ocr else 'NOT INSTALLED in the Tika image'}")
    print(f"input dir     : {config.input_dir} (exists={config.input_dir.exists()})")
    print(f"store         : {config.store_dsn}")
    if config.key_path.exists():
        print(f"hmac key      : {config.key_path} (key_id={key_id(load_or_create_key(config.key_path))})")
    else:
        print(f"hmac key      : not created yet -> {config.key_path}")
    return 0 if ocr else 1


def cmd_scan(args: argparse.Namespace) -> int:
    config = build_config(args)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log_path = setup_logging(config.log_dir, stamp, args.verbose)
    # A remote --input must not be shown as a path: Config resolves a
    # relative input against root, which turns "smb://host/share" into
    # "<root>/smb:/host/share" and makes the log say something untrue.
    raw_input = str(getattr(args, "input", "") or "")
    remote = is_remote_uri(raw_input)
    log.info("scan starting  input=%s store=%s workers=%s",
             raw_input if remote else config.input_dir,
             config.store_dsn,
             "n/a (remote source)" if remote else config.effective_workers())

    store, key = open_store(config, args.rebuild)

    # Extraction settings changed => new fingerprints would not be comparable
    # with the stored ones. Reporting is unaffected, so this is checked here
    # rather than at load time.
    stored_settings = store.data.get("params", {}).get("tika_settings_id")
    if store.files and stored_settings and stored_settings != config.tika.settings_id():
        log.error(
            "Tika/OCR settings changed since this db was built (%s -> %s). "
            "Fingerprints would not be comparable. Re-run with --rebuild.",
            stored_settings, config.tika.settings_id(),
        )
        return 2

    extractor = TikaExtractor(config.tika)
    try:
        log.info("tika: %s", extractor.version())
        if not extractor.ocr_available():
            log.warning(
                "Tika server has no TesseractOCRParser: images will yield NO text. "
                "Use the apache/tika:*-full image."
            )
    except TikaUnavailable as exc:
        log.error("%s", exc)
        return 2

    text_store = None
    if getattr(args, "with_text", False):
        text_store = TextStore(config.text_dsn,
                               max_chars=config.text_max_chars).load()
        log.warning(
            "--with-text: extracted document text WILL be written to %s in "
            "cleartext (mode 0600). The fingerprint db stays text-free.",
            text_store.describe(),
        )

    # A remote --input goes through the source layer instead of the local
    # walk. The local path keeps `scan`, which is parallel and three-phase;
    # the source path is sequential, and says so rather than pretending.
    if remote:
        return _scan_source(raw_input, config, store, key, extractor,
                            text_store, log_path)

    try:
        stats = scan(
            config, store, key, extractor,
            rebuild=args.rebuild, prune=not args.no_prune, text_store=text_store,
            workers=config.effective_workers(),
        )
    except TikaUnavailable as exc:
        log.error("aborted: %s", exc)
        store.save()
        if text_store is not None:
            text_store.save()
        return 2

    store.save()
    if text_store is not None:
        text_store.save()
        log.info("extracted text stored for %d file(s): %s",
                 len(text_store), text_store.describe())
    _log_stats(stats, store, log_path)
    return 0 if not stats.errors else 1


def _scan_source(uri, config, store, key, extractor, text_store, log_path) -> int:
    """Index a remote source into the same store a local scan would write."""
    from .api import Deduper
    from .sources import open_source

    try:
        source = open_source(uri)
    except ImportError as exc:
        log.error("%s", exc)
        return 2

    log.info("reading from %s (sequential; --workers does not apply)", uri)
    deduper = Deduper(config=config, extractor=extractor)
    deduper._store, deduper.key = store, key
    try:
        with source:
            indexed = deduper.add_source(source)
    except Exception as exc:  # a remote source can fail in many ways
        log.error("source failed: %s", exc)
        store.save()
        return 2

    store.save()
    log.info("indexed %d item(s) from %s -> %s", indexed, uri, store.describe())
    log.info("log: %s", log_path)
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    config = build_config(args)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    setup_logging(config.log_dir, stamp, args.verbose)

    store, _ = open_store(config, rebuild=False)
    if not len(store):
        log.error("store is empty: %s - run 'scan' first", config.store_dsn)
        return 2

    # All records, not just the fingerprinted ones: T0 (byte-identical) needs
    # only the file digest, so an image that produced no text is still a
    # detectable duplicate of its own copy. T1/T2 skip them automatically.
    records = list(store.files.values())
    result = run_dedup(
        records,
        threshold=config.near_threshold,
        num_perm=config.params.num_perm,
        use_exact_jaccard=config.params.store_shingle_hashes,
        include_exact_in_near=args.include_exact,
        lsh_min_files=config.lsh_min_files,
        backend=store.backend,
    )
    report = build_report(
        result,
        store.files,
        threshold=config.near_threshold,
        num_perm=config.params.num_perm,
        params=store.data["params"],
        tika_version=args.tika_version or "n/a (report-only run)",
        max_pair_scores=config.max_pair_scores,
    )
    timestamped, latest = write_report(report, config.report_dir, stamp)
    rendered = render_text(report)
    print(rendered)
    for line in rendered.splitlines():
        log.info("%s", line)
    log.info("json report: %s (and %s)", timestamped, latest)

    if not getattr(args, "no_html", False):
        texts: dict | None = None
        stale: dict = {}
        maybe_text = TextStore(config.text_dsn, max_chars=config.text_max_chars)
        if maybe_text.exists():
            fresh, stale = maybe_text.load().reconcile(store.files)
            texts = fresh or None
            if stale:
                log.warning(
                    "%d stored text entr%s out of date (file changed since "
                    "capture, or captured before digests were tracked) - not "
                    "shown in the report. Re-run with --with-text to refresh: %s",
                    len(stale), "y is" if len(stale) == 1 else "ies are",
                    ", ".join(sorted(stale)[:5]) + ("…" if len(stale) > 5 else ""),
                )
        html_stamped, html_latest = write_html(report, config.report_dir, stamp, texts)
        log.info(
            "html report: %s (and %s)%s",
            html_stamped, html_latest,
            f"  [EMBEDS EXTRACTED TEXT for {len(texts)} file(s)]" if texts
            else "  [no text embedded]",
        )
        if getattr(args, "open", False):
            _open_in_browser(html_latest)
        else:
            print(f"\nOpen the HTML report:  open {html_latest}")
    return 0


def _open_in_browser(path) -> None:
    """Show the report. Failing to open it must never fail the run."""
    import webbrowser

    try:
        opened = webbrowser.open(Path(path).resolve().as_uri())
    except Exception:  # headless box, no browser, locked-down desktop
        opened = False
    if opened:
        print(f"\nOpened {path} in your browser.")
    else:
        print(f"\nCould not open a browser. The report is at: {path}")


def cmd_run(args: argparse.Namespace) -> int:
    code = cmd_scan(args)
    if code == 2:
        return code
    args.tika_version = None
    return cmd_report(args) or code


def cmd_purge_text(args: argparse.Namespace) -> int:
    """Delete the plaintext store, leaving fingerprints and reports intact."""
    config = build_config(args)
    store = TextStore(config.text_dsn, max_chars=config.text_max_chars)
    described = store.describe()
    if store.delete():
        print(f"deleted {described}")
        print("note: HTML reports already written still embed the text - "
              f"remove {config.report_dir}/*.html too if that matters.")
        return 0
    print(f"nothing to delete: {described} does not exist")
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    """Show the settings in play, and which layer supplied each one."""
    if args.env:
        print("Environment variables understood by jarvis-dedup:\n")
        width = max(len(k) for k in ENV_VARS)
        for name, purpose in ENV_VARS.items():
            marker = "*" if os.environ.get(name) else " "
            print(f" {marker} {name:<{width}}  {purpose}")
        print("\n * = currently set in this environment")
        print("\nPrecedence: command-line flag > environment > config file > default")
        return 0

    config = build_config(args)
    print(f"effective configuration  (root: {config.root})\n")
    width = max(len(k) for k in config.effective())
    for name, value in config.effective().items():
        origin = config.sources.get(name, "default")
        print(f"  {name:<{width}}  {str(value):<42}  [{origin}]")
    print(f"\n  fingerprint store backends: {', '.join(available_backends())}")
    print(f"  text store backends       : {', '.join(available_text_backends())}")
    print("  run with --env to list every environment variable")
    return 0


def cmd_formats(args: argparse.Namespace) -> int:
    """What can be read, in three tiers of confidence.

    Works offline. With --live it also asks your Tika server what it really
    supports, which is the only answer that cannot go stale.
    """
    live = None
    if getattr(args, "live", False):
        config = build_config(args)
        try:
            live = formats_mod.probe(TikaExtractor(config.tika))
        except TikaUnavailable as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    print(formats_mod.render(live))
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    """Two files, one verdict. No store, no key, nothing written."""
    from .api import compare_files

    config = build_config(args)
    try:
        result = compare_files(
            args.left, args.right,
            threshold=config.near_threshold,
            shingle_size=config.params.shingle_size,
            num_perm=config.params.num_perm,
            approx=getattr(args, "approx", False),
            extractor=TikaExtractor(config.tika),
        )
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except TikaUnavailable as exc:
        print(f"error: Tika is not reachable: {exc}", file=sys.stderr)
        return 2

    left, right = Path(args.left).name, Path(args.right).name
    print(f"{left}  vs  {right}")
    print(f"  verdict    : {result.tier}")
    print(f"  similarity : {result.similarity:.4f}  (threshold {result.threshold})")
    print(f"  same bytes : {result.same_bytes}")
    print(f"  same text  : {result.same_content}")
    if result.ocr_used:
        print("  ocr        : used on at least one side")
    if result.note:
        print(f"  note       : {result.note}")
    print("\nNothing was stored. This comparison left no fingerprint behind.")
    # Exit code is the answer, so `if jarvis-dedup compare a b; then` works.
    return 0 if result.is_duplicate else 1


def cmd_serve(args: argparse.Namespace) -> int:
    """Run the text-in HTTP service. Never contacts Tika."""
    from .api import Deduper
    from .service import serve

    config = build_config(args)
    setup_logging(config.log_dir,
                  datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                  args.verbose)
    deduper = Deduper(config=config)
    serve(deduper, host=args.host, port=args.port)
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    config = build_config(args)
    store, _ = open_store(config, rebuild=False)
    by_status: dict[str, int] = {}
    ocr = 0
    tokens = 0
    for record in store.files.values():
        by_status[record.get("status", "?")] = by_status.get(record.get("status", "?"), 0) + 1
        ocr += 1 if record.get("ocr_used") else 0
        tokens += record.get("token_count") or 0
    print(
        json.dumps(
            {
                "store": store.describe(),
                "key_id": store.data.get("key_id"),
                "params": store.data.get("params"),
                "updated_at": store.data.get("updated_at"),
                "files": len(store),
                "by_status": dict(sorted(by_status.items())),
                "ocr_files": ocr,
                "total_tokens": tokens,
            },
            indent=2,
        )
    )
    return 0


def _log_stats(stats: ScanStats, store: FingerprintStore, log_path: Path) -> None:
    log.info(
        "scan done  discovered=%d fingerprinted=%d cached=%d no-text=%d failed=%d "
        "pruned=%d ocr=%d db_files=%d",
        stats.discovered,
        stats.fingerprinted,
        stats.reused,
        stats.empty,
        stats.failed,
        stats.pruned,
        stats.ocr_files,
        len(store),
    )
    for error in stats.errors:
        log.warning("error: %s", error)
    log.info("log: %s", log_path)


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jarvis-dedup",
        description="Privacy-preserving duplicate detection over Apache Tika text + OCR",
    )
    parser.add_argument("--version", action="version",
                        version=f"jarvis-dedup {__version__}")
    parser.add_argument("--root", help="project root (default: cwd)")
    parser.add_argument("--config", help="path to a TOML config file")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser, extraction: bool) -> None:
        p.add_argument("--input", help="input directory (default: <root>/input)")
        p.add_argument(
            "--store",
            help="fingerprint store DSN. A bare path picks a backend by "
                 "extension; json:///p.json and sqlite:///p.db are explicit. "
                 "Custom backends can be registered - see docs/storage.md. "
                 "(default: <root>/db/fingerprints.json)")
        p.add_argument("--db", help=argparse.SUPPRESS)   # 0.1.0 name, still works
        p.add_argument("--threshold", type=float, help="near-duplicate threshold (default 0.95)")
        p.add_argument("--num-perm", type=int, help="MinHash permutations (default 128)")
        p.add_argument("--shingle-size", type=int, help="words per shingle (default 5)")
        p.add_argument(
            "--approx",
            action="store_true",
            help="score near-duplicates from MinHash estimates instead of exact "
                 "Jaccard; smaller db, +/-0.02 similarity error at the 0.95 cutoff",
        )
        p.add_argument(
            "--text-store",
            help="DSN for the opt-in extracted-text store (--with-text). "
                 "Same addressing as --store: a bare path picks a backend by "
                 "extension, json:// and sqlite:// are explicit, and custom "
                 "backends can be registered. "
                 "(default: <root>/db/extracted_text.json)")
        p.add_argument("--text-max-chars", type=int, metavar="N",
                       help="per-document cap on captured text (default 200000)")
        p.add_argument("--no-html", action="store_true",
                       help="write only the JSON report, skip the HTML one")
        p.add_argument("--open", action="store_true",
                       help="open the HTML report in a browser when done")
        if extraction:
            p.add_argument(
                "--with-text",
                action="store_true",
                help="ALSO store the extracted text, so the HTML report can show "
                     "it on click. Goes to the text store (--text-store, "
                     "mode 0600); the fingerprint db itself stays text-free.",
            )
            p.add_argument("--tika-url", help="Tika Server URL (default http://localhost:9998)")
            p.add_argument("--ocr-language", help="Tesseract language(s), e.g. eng or eng+deu")
            p.add_argument(
                "--ocr-psm",
                help="Tesseract page segmentation mode (default: Tesseract's own, 3). "
                     "Try 11 (sparse text) for screenshots and low-DPI images - it "
                     "is far more accurate on text that is not in paragraphs.",
            )
            p.add_argument(
                "--workers", type=int, metavar="N",
                help="parallel extraction workers (default: auto, 2x CPUs "
                     "capped at 16; 1 = sequential). Results are identical "
                     "either way - only the wall-clock time changes.")
            p.add_argument("--rebuild", action="store_true", help="ignore cached fingerprints")
            p.add_argument("--no-prune", action="store_true", help="keep records for deleted files")

    p_run = sub.add_parser("run", help="scan then report")
    common(p_run, extraction=True)
    p_run.add_argument("--include-exact", action="store_true",
                       help="also list exact-duplicate groups in the near-duplicate section")
    p_run.set_defaults(func=cmd_run, tika_version=None)

    p_scan = sub.add_parser("scan", help="extract + fingerprint into the db")
    common(p_scan, extraction=True)
    p_scan.set_defaults(func=cmd_scan)

    p_report = sub.add_parser("report", help="group duplicates from the db (no Tika needed)")
    common(p_report, extraction=False)
    p_report.add_argument("--include-exact", action="store_true")
    p_report.set_defaults(func=cmd_report, tika_version=None)

    p_doctor = sub.add_parser("doctor", help="check Tika server and OCR")
    common(p_doctor, extraction=True)
    p_doctor.set_defaults(func=cmd_doctor)

    p_purge = sub.add_parser(
        "purge-text", help="delete the stored extracted text (wherever --text-store points)"
    )
    common(p_purge, extraction=False)
    p_purge.set_defaults(func=cmd_purge_text)

    p_config = sub.add_parser(
        "config", help="print the effective settings and where each came from")
    common(p_config, extraction=False)
    p_config.add_argument("--env", action="store_true",
                          help="list every environment variable instead")
    p_config.set_defaults(func=cmd_config)

    p_formats = sub.add_parser(
        "formats", help="list the file formats that can be read")
    common(p_formats, extraction=True)
    p_formats.add_argument(
        "--live", action="store_true",
        help="also ask the running Tika server what it actually supports")
    p_formats.set_defaults(func=cmd_formats)

    p_compare = sub.add_parser(
        "compare",
        help="compare two files directly; stores nothing",
        description=(
            "Compare two documents and print the verdict. Creates no "
            "database and writes no key - the comparison leaves no trace. "
            "Exit status is 0 when they are duplicates, 1 when they are not, "
            "so it can be used in a shell condition."
        ),
    )
    p_compare.add_argument("left", help="first file")
    p_compare.add_argument("right", help="second file")
    common(p_compare, extraction=True)
    p_compare.set_defaults(func=cmd_compare)

    p_serve = sub.add_parser(
        "serve",
        help="HTTP service that takes already-extracted text (no Tika)",
        description=(
            "Run a small JSON service for callers that already have the "
            "document text and want only the duplicate check. Tika is "
            "never contacted. Routes: GET /health, GET /stats, "
            "POST /compare, POST /check, POST /index. There is NO "
            "authentication, so it binds 127.0.0.1 unless told otherwise."
        ),
    )
    p_serve.add_argument("--host", default="127.0.0.1",
                         help="bind address (default 127.0.0.1; see --help)")
    p_serve.add_argument("--port", type=int, default=8808,
                         help="port (default 8808)")
    common(p_serve, extraction=False)
    p_serve.set_defaults(func=cmd_serve)

    p_stats = sub.add_parser("stats", help="summarise the store")
    common(p_stats, extraction=False)
    p_stats.set_defaults(func=cmd_stats)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
