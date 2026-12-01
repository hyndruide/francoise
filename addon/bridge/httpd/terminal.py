"""Reverse proxy to the ttyd web terminal (HTTP + WebSocket)."""

import logging
import socket
import threading
import urllib.error
import urllib.request
from http import HTTPStatus
from typing import Any

logger = logging.getLogger("chassitant.server")

TTYD_HOST = "127.0.0.1"
TTYD_PORT = 8097


def proxy_terminal(handler: Any, clean_path: str) -> None:
    """Reverse-proxy HTTP and WebSocket requests to ttyd on port 8097.

    The terminal gives shell-level access, so it is only reachable through the
    Ingress server (authenticated by Home Assistant), never through the bridge
    port that is published on the host network.
    """
    if not getattr(handler.server, "is_ingress", True):
        handler.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": "Terminal disponible uniquement via Ingress"})
        return

    if "?" in handler.path:
        clean_path = f"{clean_path}?{handler.path.split('?', 1)[1]}"

    if handler.headers.get("Upgrade", "").lower() == "websocket":
        _proxy_websocket(handler, clean_path)
    else:
        _proxy_http(handler, clean_path)


def _proxy_websocket(handler: Any, clean_path: str) -> None:
    try:
        backend_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        backend_sock.connect((TTYD_HOST, TTYD_PORT))

        request_line = f"{handler.command} {clean_path} HTTP/1.1\r\n".encode("latin-1")
        headers_list = []
        for k, v in handler.headers.items():
            if k.lower() == "host":
                headers_list.append(f"Host: {TTYD_HOST}:{TTYD_PORT}\r\n".encode("latin-1"))
            else:
                headers_list.append(f"{k}: {v}\r\n".encode("latin-1"))
        backend_sock.sendall(request_line + b"".join(headers_list) + b"\r\n")

        client_sock = handler.connection

        def forward(src: socket.socket, dst: socket.socket) -> None:
            try:
                while True:
                    data = src.recv(4096)
                    if not data:
                        break
                    dst.sendall(data)
            except Exception:
                pass
            finally:
                try:
                    dst.close()
                except Exception:
                    pass

        t1 = threading.Thread(target=forward, args=(client_sock, backend_sock), daemon=True)
        t2 = threading.Thread(target=forward, args=(backend_sock, client_sock), daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        handler.close_connection = True
    except Exception as err:
        logger.error("Terminal WebSocket proxy error: %s", err)


def _proxy_http(handler: Any, clean_path: str) -> None:
    """Normal HTTP proxy for ttyd HTML, JS, CSS, token."""
    try:
        backend_url = f"http://{TTYD_HOST}:{TTYD_PORT}{clean_path}"
        headers_dict = {k: v for k, v in handler.headers.items() if k.lower() not in ("host", "content-length")}
        body = None
        if handler.command == "POST":
            content_len = int(handler.headers.get("Content-Length", 0) or 0)
            body = handler.rfile.read(content_len) if content_len > 0 else None

        req = urllib.request.Request(backend_url, data=body, headers=headers_dict, method=handler.command)
        with urllib.request.urlopen(req, timeout=10) as resp:
            handler.send_response(resp.status)
            for h, v in resp.getheaders():
                if h.lower() not in ("transfer-encoding", "content-length"):
                    handler.send_header(h, v)
            data = resp.read()
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)
    except urllib.error.HTTPError as err:
        handler.send_response(err.code)
        for h, v in err.headers.items():
            if h.lower() not in ("transfer-encoding", "content-length"):
                handler.send_header(h, v)
        err_body = err.read()
        handler.send_header("Content-Length", str(len(err_body)))
        handler.end_headers()
        handler.wfile.write(err_body)
    except Exception as err:
        logger.warning("Terminal proxy error for %s: %s", clean_path, err)
        handler.send_json(HTTPStatus.BAD_GATEWAY, {"error": f"Terminal Ingress non disponible ({err})"})
