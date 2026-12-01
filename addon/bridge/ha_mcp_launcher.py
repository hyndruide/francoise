#!/usr/bin/env python3
"""Start ha-mcp with a WebSocket URL that works behind the Supervisor proxy.

ha-mcp 3.x builds its WebSocket endpoint from the host only
(``ws://<netloc>/api/websocket``) and drops any path in the base URL. Inside an
add-on the base URL is ``http://supervisor/core``, so ha-mcp dials
``ws://supervisor/api/websocket``, which is not Home Assistant. The REST calls
work, but everything that needs the WebSocket API (dashboards, helpers...) fails
with "WebSocket not authenticated".

The Dockerfile installs this file as the ``ha-mcp`` command, so agy, codex and
the API-key providers all get the fix.
"""

from __future__ import annotations

import sys
from urllib.parse import urlparse


def websocket_url(base_url: str) -> str:
    """WebSocket endpoint for a Home Assistant base URL, keeping its path."""
    parsed = urlparse(base_url.rstrip("/"))
    scheme = "wss" if parsed.scheme == "https" else "ws"
    path = parsed.path.rstrip("/")
    if parsed.hostname == "supervisor" and path == "/core":
        # Supervisor proxy: the Core WebSocket API lives at /core/websocket.
        return f"{scheme}://{parsed.netloc}/core/websocket"
    return f"{scheme}://{parsed.netloc}{path}/api/websocket"


def _patch_ha_mcp() -> None:
    from ha_mcp.client import websocket_client

    cls = websocket_client.HomeAssistantWebSocketClient
    original_init = cls.__init__

    def __init__(self, url: str, token: str) -> None:
        original_init(self, url, token)
        self.ws_url = websocket_url(self.base_url)

    cls.__init__ = __init__


def main() -> int:
    _patch_ha_mcp()
    from ha_mcp.__main__ import main as ha_mcp_main

    return ha_mcp_main()


if __name__ == "__main__":
    sys.exit(main())
