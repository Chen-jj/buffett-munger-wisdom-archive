"""Python standard-library ThreadingHTTPServer for the local review workbench (ADR-0041)."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from webui.application.service import ReviewWorkbenchService


_STATIC_DIR = Path(__file__).resolve().parent / "static"
_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
_CHUNK_SIZE = 256 * 1024


class ReviewHttpServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], service: ReviewWorkbenchService) -> None:
        self.service = service
        super().__init__(server_address, _ReviewRequestHandler)

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"

    def start_background(self) -> Thread:
        thread = Thread(target=self.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        thread.start()
        return thread


class _ReviewRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = (json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_static(self, rel_name: str) -> None:
        safe = Path(rel_name).name
        if safe != rel_name or safe.startswith("."):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        path = (_STATIC_DIR / safe).resolve()
        if path.parent != _STATIC_DIR.resolve() or not path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "static asset not found"})
            return
        content = path.read_bytes()
        ctype, _ = mimetypes.guess_type(str(path))
        if safe.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif safe.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif safe.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def _stream_media(self, file_path: Path) -> None:
        size = file_path.stat().st_size
        ctype, _ = mimetypes.guess_type(str(file_path))
        if not ctype:
            ctype = "video/mp4" if file_path.suffix.lower() == ".mp4" else "audio/wav"

        range_header = self.headers.get("Range")
        start, end = 0, size - 1
        status = HTTPStatus.OK
        if range_header:
            match = _RANGE_RE.fullmatch(range_header.strip())
            if match is None:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            raw_start, raw_end = match.group(1), match.group(2)
            if raw_start and raw_end:
                start, end = int(raw_start), min(int(raw_end), size - 1)
            elif raw_start:
                start, end = int(raw_start), size - 1
            elif raw_end:
                suffix = int(raw_end)
                start, end = max(0, size - suffix), size - 1
            if start > end or start >= size:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = HTTPStatus.PARTIAL_CONTENT

        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with file_path.open("rb") as stream:
                stream.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = stream.read(min(_CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return {}
        length = int(raw_len)
        if length <= 0:
            return {}
        if length > 5 * 1024 * 1024:
            raise ValueError("request body exceeds 5 MiB limit")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        mode = (query.get("mode") or [None])[0]
        service: ReviewWorkbenchService = self.server.service  # type: ignore[attr-defined]

        try:
            if path in {"/", "/index.html"}:
                self._send_static("index.html")
                return
            if path.startswith("/static/"):
                self._send_static(unquote(path.removeprefix("/static/")))
                return
            if path == "/api/health":
                self._send_json(HTTPStatus.OK, {"status": "ok"})
                return
            if path == "/api/session":
                self._send_json(HTTPStatus.OK, service.get_session(mode=mode))
                return
            if path.startswith("/api/media/"):
                rest = unquote(path.removeprefix("/api/media/"))
                if rest.startswith("clip/"):
                    media_path = service.resolve_media_path("clip", rest.removeprefix("clip/"))
                else:
                    media_path = service.resolve_media_path(rest)
                if not media_path:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "media stream not found"})
                    return
                self._stream_media(Path(media_path))
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown route: {path}"})
        except Exception as error:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(error)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        mode = (query.get("mode") or [None])[0]
        service: ReviewWorkbenchService = self.server.service  # type: ignore[attr-defined]

        try:
            body = self._read_json_body()
            if path == "/api/decisions":
                result = service.save_decision(body, mode=mode)
                self._send_json(HTTPStatus.OK, result)
                return
            if path == "/api/signoff":
                result = service.save_signoff(body, mode=mode)
                self._send_json(HTTPStatus.OK, result)
                return
            if path == "/api/apply-and-rerun":
                result = service.apply_and_rerun(mode=mode)
                self._send_json(HTTPStatus.OK, result)
                return
            if path == "/api/continue-render":
                result = service.continue_render()
                self._send_json(HTTPStatus.OK, result)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown route: {path}"})
        except ValueError as error:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except Exception as error:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(error)})


def create_review_http_server(
    *,
    service: ReviewWorkbenchService,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ReviewHttpServer:
    return ReviewHttpServer((host, port), service)
