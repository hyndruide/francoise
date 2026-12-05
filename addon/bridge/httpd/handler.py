"""HTTP request handler: transport concerns only (auth, JSON, SSE, dispatch).

Business logic lives in ``bridge.api.*`` route modules.
"""

import json
import logging
import queue
import re
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import Any, Dict, Optional, Union
from urllib.parse import urlparse

from bridge.httpd.router import Request
from bridge.httpd.static import serve_static
from bridge.httpd.terminal import proxy_terminal
from bridge.turn_manager import TERMINAL_EVENT_TYPES, ActiveTurn

logger = logging.getLogger("chassitant.server")

# Chat images (4 x 5 MB) and files (25 MB per message) arrive base64-encoded in the JSON body.
MAX_BODY_BYTES = 64 * 1024 * 1024

_CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Authorization, Content-Type",
    "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE, OPTIONS",
}


class ChassitantRequestHandler(BaseHTTPRequestHandler):
    """HTTP Request Handler for Chassitant Web UI & Bridge API."""

    server_version = "Chassitant/1.1"
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------------ #
    # Responses
    # ------------------------------------------------------------------ #
    def send_json(self, status: Union[int, HTTPStatus], data: Dict[str, Any]) -> None:
        """Send JSON response with CORS headers."""
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in _CORS_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_bytes(
        self,
        status: Union[int, HTTPStatus],
        body: bytes,
        content_type: str,
        cache_seconds: int = 0,
        download_name: Optional[str] = None,
    ) -> None:
        """Send a binary response (e.g. a stored chat image, or a file to download)."""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if download_name:
            ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", download_name)
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(download_name)}",
            )
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if cache_seconds:
            self.send_header("Cache-Control", f"private, max-age={cache_seconds}")
        for k, v in _CORS_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def stream_turn_sse(self, turn: ActiveTurn) -> None:
        """Stream live turn events to an SSE client."""
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("Content-Encoding", "identity")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.flush()
        except Exception:
            pass

        def write_event(ev: Dict[str, Any]) -> None:
            self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8"))
            self.wfile.flush()

        q = turn.subscribe()
        try:
            while True:
                try:
                    event = q.get(timeout=1.0)
                except queue.Empty:
                    if turn.status != "running":
                        # Drain any final queued events
                        while not q.empty():
                            try:
                                write_event(q.get_nowait())
                            except Exception:
                                break
                        break
                    # Keep-alive comment for reverse-proxies
                    try:
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                    except Exception:
                        break
                    continue

                try:
                    write_event(event)
                except Exception:
                    # Client disconnected, but background worker keeps running!
                    break

                if event.get("type") in TERMINAL_EVENT_TYPES:
                    break
        finally:
            turn.unsubscribe(q)
            # The SSE body has no Content-Length: it must be terminated by closing
            # the connection, otherwise HTTP/1.1 clients wait for more data.
            self.close_connection = True

    # ------------------------------------------------------------------ #
    # Request parsing & access control
    # ------------------------------------------------------------------ #
    @staticmethod
    def is_trusted_client(client_ip: str) -> bool:
        """Loopback and the Supervisor internal network (hassio, 172.30.32.0/23:
        Ingress proxy and Home Assistant Core) are trusted. The default Docker
        bridge (172.17.0.0/16) is not."""
        return client_ip in ("127.0.0.1", "::1", "localhost") or client_ip.startswith(("172.30.32.", "172.30.33."))

    def check_authorization(self) -> bool:
        """Validate Bearer token with local access exemption. Sends 401 on failure."""
        auth_header = self.headers.get("Authorization", "")
        token: Optional[str] = None
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
        elif auth_header:
            token = auth_header.strip()

        if self.server.auth_manager.validate_token(token) or self.is_trusted_client(self.client_address[0]):  # type: ignore[attr-defined]
            return True
        self.send_json(
            HTTPStatus.UNAUTHORIZED,
            {"success": False, "error": "Jeton d'authentification invalide ou manquant (Unauthorized)"},
        )
        return False

    def read_raw_body(self) -> bytes:
        content_length = int(self.headers.get("Content-Length", 0) or 0)
        return self.rfile.read(content_length) if content_length > 0 else b""

    @staticmethod
    def parse_json_body(raw: bytes) -> Optional[Dict[str, Any]]:
        """Parse a JSON object body; None when invalid."""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as err:
            logger.warning("Failed parsing JSON body: %s", err)
            return None
        return data if isinstance(data, dict) else None

    def get_clean_path(self) -> str:
        """Strip X-Ingress-Path or /api/hassio_ingress/ prefix if present."""
        path = urlparse(self.path).path
        ingress_path = self.headers.get("X-Ingress-Path", "").rstrip("/")
        if ingress_path and path.startswith(ingress_path):
            path = path[len(ingress_path):]
        elif "/api/hassio_ingress/" in path:
            parts = path.split("/api/hassio_ingress/")
            if len(parts) > 1:
                token_and_rest = parts[1].split("/", 1)
                path = "/" + token_and_rest[1] if len(token_and_rest) > 1 else "/"
        return path if path else "/"

    # ------------------------------------------------------------------ #
    # Dispatch
    # ------------------------------------------------------------------ #
    def _dispatch(self, method: str) -> None:
        path = self.get_clean_path()

        # ttyd web terminal: raw proxy (reads the body itself), Ingress server only.
        if path.startswith("/terminal") and method in ("GET", "POST"):
            proxy_terminal(self, path)
            return

        if int(self.headers.get("Content-Length", 0) or 0) > MAX_BODY_BYTES:
            self.close_connection = True  # the oversized body is not read
            self.send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"success": False, "error": f"Requête trop volumineuse (maximum {MAX_BODY_BYTES // (1024 * 1024)} Mo)."},
            )
            return

        # Always consume the body so a keep-alive connection stays in sync,
        # even when we answer 401/404 without looking at it.
        raw_body = self.read_raw_body() if method in ("POST", "PATCH", "DELETE") else b""

        route, params, allowed = self.server.router.match(method, path)  # type: ignore[attr-defined]
        if route is None:
            if allowed:
                self.send_json(
                    HTTPStatus.METHOD_NOT_ALLOWED,
                    {"success": False, "error": f"Méthode {method} non autorisée sur {path}"},
                )
                return
            if method == "GET" and not path.startswith("/api/"):
                if serve_static(self, self.server.web_dir, path):  # type: ignore[attr-defined]
                    return
            self.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": f"Endpoint inconnu : {path}"})
            return

        if not route.public and not self.check_authorization():
            return

        body: Dict[str, Any] = {}
        if method in ("POST", "PATCH"):
            parsed = self.parse_json_body(raw_body)
            if parsed is None:
                self.send_json(HTTPStatus.BAD_REQUEST, {"success": False, "error": "JSON invalide"})
                return
            body = parsed

        try:
            result = route.handler(Request(self, path, body), **params)
        except Exception as err:  # never leave the client hanging
            logger.exception("Unhandled error on %s %s: %s", method, path, err)
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"success": False, "error": str(err)})
            return
        if result is not None:
            status, payload = result
            self.send_json(status, payload)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_OPTIONS(self) -> None:
        """Handle CORS pre-flight requests."""
        self.send_response(HTTPStatus.NO_CONTENT)
        for k, v in _CORS_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        """Custom HTTP request logger."""
        logger.info("%s - %s", self.address_string(), format % args)
