"""Chassitant Bridge & Chatbot Server.

Multi-threaded HTTP server providing:
- Ingress Web UI (Chatbot with Collapsible Drawer, Multi-Conversations, Auth & MCP manager)
- REST API for conversations and prompts (routes in bridge/api/)
- Direct API endpoint for Home Assistant Assist (/api/process)

This module only wires services together and starts the servers.
"""

import logging
import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Optional

# Ensure local imports work when launched as a script (python3 /app/bridge/server.py)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bridge.agy_client import AgyClient
from bridge.api import build_router
from bridge.attachments import AttachmentStore
from bridge.auth_manager import AuthManager
from bridge.conversation_store import ConversationStore
from bridge.ha_indexer import HaIndexer
from bridge.httpd.handler import ChassitantRequestHandler
from bridge.httpd.router import Router
from bridge.mcp_manager import McpManager
from bridge.providers.factory import ProviderFactory
from bridge.turn_manager import TurnManager

__all__ = ["ChassitantBridgeServer", "ChassitantRequestHandler", "main"]

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("chassitant.server")

# Seconds between two re-indexings of the house (HA_CONTEXT.md). Default: 1 hour.
try:
    REINDEX_INTERVAL = max(300, int(os.getenv("CHASSITANT_REINDEX_INTERVAL", "3600")))
except ValueError:
    REINDEX_INTERVAL = 3600


def _default_web_dir() -> Path:
    """Locate the static web UI: <app>/web (addon/web locally, /app/web in the container)."""
    candidate = Path(__file__).resolve().parent.parent / "web"
    return candidate if candidate.is_dir() else Path("/app/web")


class ChassitantBridgeServer(ThreadingHTTPServer):
    """Threaded HTTP Server carrying application state."""

    def __init__(
        self,
        server_address: tuple[str, int],
        auth_manager: AuthManager,
        agy_client: AgyClient,
        conv_store: Optional[ConversationStore] = None,
        mcp_manager: Optional[McpManager] = None,
        web_dir: Optional[Path] = None,
        turn_manager: Optional[TurnManager] = None,
        ha_indexer: Optional[HaIndexer] = None,
        provider_factory: Optional[ProviderFactory] = None,
        is_ingress: bool = True,
        router: Optional[Router] = None,
    ) -> None:
        super().__init__(server_address, ChassitantRequestHandler)
        self.is_ingress = is_ingress
        self.router = router or build_router()
        self.auth_manager = auth_manager
        self.agy_client = agy_client
        self.conv_store = conv_store or ConversationStore()
        self.attachments = AttachmentStore(self.conv_store.data_dir)
        self.mcp_manager = mcp_manager or McpManager()
        self.web_dir = web_dir or _default_web_dir()
        self.turn_manager = turn_manager or TurnManager()
        self.ha_indexer = ha_indexer or HaIndexer()
        self.provider_factory = provider_factory or ProviderFactory(self.auth_manager, self.agy_client)


def main() -> None:
    """Entry point for the Chassitant Server."""
    auth_mgr = AuthManager()
    agy_cli = AgyClient()
    conv_store = ConversationStore()
    mcp_mgr = McpManager()
    turn_mgr = TurnManager()
    ha_indexer = HaIndexer()

    config = auth_mgr.config
    host = config.get("host", "0.0.0.0")
    ingress_port = int(os.getenv("INGRESS_PORT", 8098))
    bridge_port = int(os.getenv("PORT", config.get("port", 8099)))

    # Determine web directory
    web_dir = _default_web_dir()

    print("=" * 68, flush=True)
    print(" 🌟 CHASSITANT - CHATBOT IA & BRIDGE HOME ASSISTANT 🌟", flush=True)
    print("=" * 68, flush=True)

    # Auto-configure MCP if inside Home Assistant container
    print("🔌 Configuration automatique du serveur MCP Home Assistant...", flush=True)
    mcp_ok, mcp_msg = mcp_mgr.auto_configure_homeassistant_mcp()
    print(f"   -> {mcp_msg}", flush=True)
    if mcp_ok:
        from bridge.providers.ha_mcp_tools import warm_up

        warm_up()  # config tools (automations, scripts, dashboards) for the API-key providers

    auth_ok, auth_msg = agy_cli.check_auth(timeout=5)
    print(f"🔐 Statut Google Antigravity : {auth_msg}", flush=True)

    # Background indexing: HA_CONTEXT.md at boot, then regenerated periodically by
    # a plain script (no LLM) so new devices show up without restarting the add-on.
    # The file is rewritten only when the inventory changed (prompt cache kept).
    def _run_periodic_indexing() -> None:
        time.sleep(1.5)
        first = True
        while True:
            try:
                if first:
                    print("🏠 Indexation des entités et génération de HA_CONTEXT.md...", flush=True)
                res = ha_indexer.run_indexing()
                if first:
                    print(f"   -> {res.get('total_entities', 0)} entités scannées ({res.get('counts', {})})", flush=True)
                elif res.get("changed"):
                    logger.info("HA_CONTEXT.md updated: the house inventory changed (%s entities)", res.get("total_entities"))
                elif not res.get("success", True):
                    logger.warning("Periodic indexing skipped: %s", res.get("error"))
            except Exception as err:
                logger.debug("Indexing notice: %s", err)
            first = False
            time.sleep(REINDEX_INTERVAL)

    threading.Thread(target=_run_periodic_indexing, daemon=True, name="HaIndexer").start()

    print(f"🚀 Serveur Chatbot Web UI (Ingress) : http://{host}:{ingress_port}", flush=True)
    print(f"📁 Fichiers statiques Web servis depuis : {web_dir}", flush=True)

    server_ingress = ChassitantBridgeServer((host, ingress_port), auth_mgr, agy_cli, conv_store, mcp_mgr, web_dir, turn_mgr, ha_indexer)

    server_bridge = None
    if bridge_port != ingress_port:
        try:
            server_bridge = ChassitantBridgeServer(
                (host, bridge_port), auth_mgr, agy_cli, conv_store, mcp_mgr, web_dir, turn_mgr, ha_indexer, is_ingress=False
            )
            threading.Thread(target=server_bridge.serve_forever, daemon=True).start()
            print(f"🚀 Serveur Assist Bridge (Core API)  : http://{host}:{bridge_port}", flush=True)
        except Exception as err:
            logger.warning("Could not bind bridge port %d: %s", bridge_port, err)

    print("=" * 68 + "\n", flush=True)

    try:
        server_ingress.serve_forever()
    except KeyboardInterrupt:
        print("\nArrêt du serveur Chassitant...", flush=True)
        server_ingress.server_close()
        if server_bridge:
            server_bridge.server_close()
        sys.exit(0)


if __name__ == "__main__":
    main()
