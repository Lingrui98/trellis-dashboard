"""serve — read-only live HTTP view of the trellis task dashboard.

Stdlib-only (no Flask / FastAPI). The client polls /api/state every few
seconds and re-renders. Architecture choice rationale:
    * single user, local LAN/SSH-tunnel scope → no SSE / WebSocket needed
    * read-only → no auth, no CSRF, no mutating routes
    * stdlib http.server is fast enough for 100+ tasks
    * keeps zero external dependencies

Routes:
    GET /              → single-page HTML (loaded from package data)
    GET /api/state     → JSON from data.build_state()
    GET /api/task/<id> → JSON detail bundle
    GET /healthz       → "ok\\n"
"""

from __future__ import annotations

import argparse
import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlparse

from .data import (
    _find_repo_root,
    build_state,
    load_task_detail,
)


# ---------------------------------------------------------------------------
# Single-page UI (loaded from packaged web/index.html)

def _load_index_html() -> str:
    """Read the bundled index.html at request time.

    Re-reading on every request (instead of caching at import) keeps the door
    open for PR2's hot-reload watcher: editing web/index.html in an editable
    install is reflected on the next browser refresh with zero process churn.
    """
    return files("trellis_dashboard.web").joinpath("index.html").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# HTTP handler

class _Handler(BaseHTTPRequestHandler):
    # Set externally by serve() before serve_forever().
    include_archive: bool = False
    repo_root: Path = Path(".")

    def log_message(self, fmt: str, *args) -> None:
        # Quieter access log; still useful for debugging.
        sys.stderr.write(f"[serve] {self.address_string()} - {fmt % args}\n")

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def _query_flag(self, query: str, key: str, default: bool) -> bool:
        from urllib.parse import parse_qs
        vals = parse_qs(query).get(key, [])
        if not vals:
            return default
        v = vals[0].lower()
        return v in ("1", "true", "yes", "on")

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/" or path == "/index.html":
                self._send(HTTPStatus.OK, _load_index_html().encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/state":
                # Per-request override: ?archive=1 includes archived tasks even
                # if the server wasn't started with --archive. CLI flag is the
                # default; the client checkbox toggles it without restarting.
                include_archive = self._query_flag(parsed.query, "archive", self.include_archive)
                state = build_state(
                    repo_root=self.repo_root,
                    include_archive=include_archive,
                )
                payload = json.dumps(state, ensure_ascii=False).encode("utf-8")
                self._send(HTTPStatus.OK, payload, "application/json; charset=utf-8")
                return
            if path.startswith("/api/task/"):
                task_ref = path[len("/api/task/"):].strip("/")
                if not task_ref:
                    self._send(HTTPStatus.BAD_REQUEST, b"missing task ref\n",
                               "text/plain; charset=utf-8")
                    return
                # URL-decoded ref (handle slashes / spaces if any)
                from urllib.parse import unquote
                task_ref = unquote(task_ref)
                detail = load_task_detail(
                    repo_root=self.repo_root,
                    task_ref=task_ref,
                    include_archive=True,  # detail view always allows archive lookup
                )
                if detail is None:
                    self._send(HTTPStatus.NOT_FOUND,
                               f"task not found: {task_ref}\n".encode("utf-8"),
                               "text/plain; charset=utf-8")
                    return
                payload = json.dumps(detail, ensure_ascii=False).encode("utf-8")
                self._send(HTTPStatus.OK, payload, "application/json; charset=utf-8")
                return
            if path == "/healthz":
                self._send(HTTPStatus.OK, b"ok\n", "text/plain; charset=utf-8")
                return
            if path == "/api/build-version":
                # Reported as a fingerprint of the on-disk package sources.
                # When the watcher restarts the process the cache rebuilds; an
                # HTML-only edit doesn't trigger a restart but the hash still
                # shifts (re-computed below) so the browser still reloads.
                from .reload import build_version_hash
                # Recompute every request: HTML edits don't restart the
                # process, but we still want them reflected so the browser
                # picks them up via location.reload().
                digest, count = build_version_hash(force=True)
                payload = json.dumps({"version": digest, "files": count}).encode("utf-8")
                self._send(HTTPStatus.OK, payload, "application/json; charset=utf-8")
                return
            self._send(HTTPStatus.NOT_FOUND, b"not found\n", "text/plain; charset=utf-8")
        except Exception as e:  # never bring down the server on a render error
            msg = f"internal error: {type(e).__name__}: {e}\n"
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, msg.encode("utf-8"),
                       "text/plain; charset=utf-8")


# ---------------------------------------------------------------------------
# Entrypoint

def serve(host: str, port: int, include_archive: bool, repo_root: Path) -> int:
    _Handler.include_archive = include_archive
    _Handler.repo_root = repo_root

    server = ThreadingHTTPServer((host, port), _Handler)
    actual_port = server.server_address[1]

    banner = [
        "",
        f"  Trellis dashboard live at  http://{host}:{actual_port}/",
        f"  API endpoint:              http://{host}:{actual_port}/api/state",
        "",
    ]
    if host in ("127.0.0.1", "localhost"):
        banner.append(f"  SSH tunnel from your laptop:  ssh -L {actual_port}:localhost:{actual_port} <this-host>")
        banner.append(f"  then open:                    http://localhost:{actual_port}/")
        banner.append("")
    banner.append("  Press Ctrl-C to stop.")
    banner.append("")
    sys.stderr.write("\n".join(banner))
    sys.stderr.flush()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.stderr.write("\n[serve] shutting down\n")
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="trellis-dashboard serve",
        description="Read-only live HTTP view of the trellis task dashboard.",
    )
    parser.add_argument("--host", default="127.0.0.1",
                        help="bind address (default 127.0.0.1; use 0.0.0.0 only if you need LAN access)")
    parser.add_argument("--port", type=int, default=47821,
                        help="port (default 47821, high/unassigned)")
    parser.add_argument("--archive", action="store_true",
                        help="include archived tasks in views")
    parser.add_argument("--watch", action="store_true",
                        help="dev mode: auto-restart on source changes (default off)")
    args = parser.parse_args(argv)

    if args.watch:
        # Dev mode: start the file watcher *before* the HTTP server so the
        # first request already sees a fresh build-version hash and so a
        # change made before the server fully starts is still caught.
        from . import reload as _reload
        _reload.install_watcher()

    repo_root = _find_repo_root(Path.cwd())
    return serve(args.host, args.port, args.archive, repo_root)


if __name__ == "__main__":
    sys.exit(main())
