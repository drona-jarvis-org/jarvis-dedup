"""A small HTTP service that takes text and answers duplicate questions.

    jarvis-dedup serve --store sqlite:///fp.db

**Text in, verdicts out. Tika is never contacted and never needed.** The
caller has already extracted the text - from a DSPM scan, an OCR step, a
content pipeline - and wants only the duplicate check. Running Tika to
re-derive text somebody already has would be waste.

Endpoints, all JSON:

    GET  /health            is it up, and how big is the corpus
    GET  /stats             corpus summary
    POST /compare           {"left": "...", "right": "..."}  -> one verdict
    POST /check             {"text": "..."}                  -> corpus matches
    POST /index             {"id": "...", "text": "..."}     -> add to corpus

Deliberate choices:

- **stdlib only.** No framework, no new dependency. This is a few hundred
  lines of request handling, and making `pip install jarvis-dedup` pull a
  web stack to get it would be a poor trade.
- **127.0.0.1 by default.** The service holds a corpus key and will answer
  questions about document content to anyone who can reach it. Binding
  anywhere else must be a decision someone typed, and it warns loudly.
- **No authentication.** Because there is no good default, and a
  half-measure would imply a safety that is not there. Put it behind
  something that does auth properly, or keep it on loopback.
- **Single worker.** The store is not written concurrently; requests are
  serialised. Fine for a sidecar, wrong for a public endpoint - which is
  the same conclusion as the line above.
"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from .api import Deduper, compare_texts

log = logging.getLogger("jarvis_dedup.service")

#: Refuse a body larger than this. A dedup service has no reason to accept
#: an unbounded upload, and without a cap one request can exhaust memory.
MAX_BODY_BYTES = 32 * 1024 * 1024


class _Handler(BaseHTTPRequestHandler):
    server_version = "jarvis-dedup"
    sys_version = ""           # do not advertise the Python version

    # Set by serve()
    deduper: Deduper
    lock: threading.Lock

    # -- plumbing ---------------------------------------------------------
    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send(400, {"error": "Content-Length is not a number"})
            return None
        if length <= 0:
            self._send(400, {"error": "empty body"})
            return None
        if length > MAX_BODY_BYTES:
            self._send(413, {"error": f"body exceeds {MAX_BODY_BYTES} bytes"})
            return None
        try:
            return dict(json.loads(self.rfile.read(length).decode("utf-8")))
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError) as exc:
            self._send(400, {"error": f"body is not a JSON object: {exc}"})
            return None

    def log_message(self, fmt: str, *args: Any) -> None:
        # Route through logging, and never log a request body: it is text
        # from someone's documents.
        log.info("%s %s", self.address_string(), fmt % args)

    # -- routes -----------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        route = self.path.split("?", 1)[0].rstrip("/") or "/"
        if route == "/health":
            self._send(200, {"status": "ok", "documents": len(self.deduper),
                             "tika_required": False})
        elif route == "/stats":
            with self.lock:
                result = self.deduper.groups()
            self._send(200, {
                "documents": len(self.deduper),
                "threshold": self.deduper.config.near_threshold,
                "byte_identical_groups": len(result.byte_identical),
                "content_identical_groups": len(result.content_identical),
                "near_duplicate_groups": len(result.near_duplicate),
            })
        else:
            self._send(404, {"error": f"no such route: {route}",
                             "routes": ["/health", "/stats", "/compare",
                                        "/check", "/index"]})

    def do_POST(self) -> None:  # noqa: N802
        route = self.path.split("?", 1)[0].rstrip("/") or "/"
        payload = self._read_json()
        if payload is None:
            return

        if route == "/compare":
            self._compare(payload)
        elif route == "/check":
            self._check(payload)
        elif route == "/index":
            self._index(payload)
        else:
            self._send(404, {"error": f"no such route: {route}"})

    def _compare(self, payload: dict) -> None:
        left, right = payload.get("left"), payload.get("right")
        if not isinstance(left, str) or not isinstance(right, str):
            self._send(400, {"error": "'left' and 'right' must both be strings"})
            return
        result = compare_texts(
            left, right,
            threshold=float(payload.get("threshold",
                                        self.deduper.config.near_threshold)),
            shingle_size=self.deduper.config.params.shingle_size,
            num_perm=self.deduper.config.params.num_perm,
        )
        self._send(200, asdict(result) | {"is_duplicate": result.is_duplicate})

    def _check(self, payload: dict) -> None:
        text = payload.get("text")
        if not isinstance(text, str):
            self._send(400, {"error": "'text' must be a string"})
            return
        with self.lock:
            matches = self.deduper.check(
                text,
                threshold=payload.get("threshold"),
                limit=payload.get("limit"),
            )
        self._send(200, {"matches": [asdict(m) for m in matches],
                         "count": len(matches)})

    def _index(self, payload: dict) -> None:
        text, key = payload.get("text"), payload.get("id")
        if not isinstance(text, str) or not isinstance(key, str) or not key:
            self._send(400, {"error": "'id' and 'text' must both be strings"})
            return
        with self.lock:
            self.deduper.add_text(key, text, name=payload.get("name") or key)
            self.deduper.save()
        self._send(201, {"indexed": key, "documents": len(self.deduper)})


def build_server(deduper: Deduper, host: str = "127.0.0.1",
                 port: int = 8808) -> HTTPServer:
    """An HTTPServer wired to one Deduper. Exposed for tests."""
    handler = type("BoundHandler", (_Handler,),
                   {"deduper": deduper, "lock": threading.Lock()})
    return HTTPServer((host, port), handler)


def serve(deduper: Deduper, host: str = "127.0.0.1", port: int = 8808) -> None:
    """Run until interrupted."""
    server = build_server(deduper, host, port)
    if host not in ("127.0.0.1", "localhost", "::1"):
        log.warning(
            "listening on %s, not loopback. This service has NO "
            "authentication and will answer questions about document "
            "content to anyone who can reach it. Put it behind something "
            "that authenticates, or bind 127.0.0.1.", host,
        )
    log.info("jarvis-dedup service on http://%s:%d  (%d documents, Tika not used)",
             host, port, len(deduper))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("stopping")
    finally:
        server.server_close()
        deduper.close()
