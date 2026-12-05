"""Static file serving for the Ingress web UI (with SPA fallback)."""

import logging
import mimetypes
from http import HTTPStatus
from pathlib import Path
from typing import Any

logger = logging.getLogger("chassitant.server")


def serve_static(handler: Any, web_dir: Path, rel_path: str) -> bool:
    """Serve ``rel_path`` from ``web_dir``. Unknown paths fall back to index.html."""
    if not web_dir.is_dir():
        return False

    if rel_path in ("", "/"):
        rel_path = "index.html"
    rel_path = rel_path.lstrip("/")

    root = web_dir.resolve()
    clean_path = (web_dir / rel_path).resolve()
    if not clean_path.is_file() or not clean_path.is_relative_to(root):
        # If not found directly (or outside the web root), serve index.html for SPA routing
        clean_path = root / "index.html"
        if not clean_path.is_file():
            return False

    content_type, _ = mimetypes.guess_type(str(clean_path))
    content_type = content_type or "application/octet-stream"
    if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
        content_type += "; charset=utf-8"

    try:
        content = clean_path.read_bytes()
    except Exception as err:
        logger.warning("Error serving static %s: %s", clean_path, err)
        return False

    handler.send_response(HTTPStatus.OK)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(content)))
    # The app's own files change with every add-on update: always revalidate them,
    # so a browser never keeps an old chat.js. Third-party libraries rarely change.
    handler.send_header("Cache-Control", "private, max-age=604800" if rel_path.startswith("libs/") else "no-cache")
    handler.end_headers()
    handler.wfile.write(content)
    return True
