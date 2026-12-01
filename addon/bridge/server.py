"""Chassitant Bridge & Chatbot Server.

Multi-threaded HTTP server providing:
- Ingress Web UI (Chatbot with Collapsible Drawer, Multi-Conversations, Auth & MCP manager)
- REST API for conversations and prompts
- Direct API endpoint for Home Assistant Assist (/api/process)
"""

import json
import logging
import mimetypes
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

# Ensure local imports work
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import queue
from bridge.agy_client import AgyClient
from bridge.auth_manager import AuthManager
from bridge.conversation_store import ConversationStore
from bridge.ha_indexer import HaIndexer
from bridge.mcp_manager import McpManager
from bridge.providers.factory import ProviderFactory
from bridge.turn_manager import ActiveTurn, TurnManager

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("chassitant.server")

# Cache for RTK status to avoid subprocess latency on resource-constrained systems
_cached_rtk_gain: Optional[Dict[str, Any]] = None
_cached_rtk_time: float = 0.0
_cached_rtk_lock = threading.Lock()


class ChassitantRequestHandler(BaseHTTPRequestHandler):
    """HTTP Request Handler for Chassitant Web UI & Bridge API."""

    server_version = "Chassitant/1.1"
    protocol_version = "HTTP/1.1"

    @property
    def auth_manager(self) -> AuthManager:
        return self.server.auth_manager  # type: ignore

    @property
    def agy_client(self) -> AgyClient:
        return self.server.agy_client  # type: ignore

    @property
    def conv_store(self) -> ConversationStore:
        return self.server.conv_store  # type: ignore

    @property
    def mcp_manager(self) -> McpManager:
        return self.server.mcp_manager  # type: ignore

    @property
    def turn_manager(self) -> TurnManager:
        return self.server.turn_manager  # type: ignore

    @property
    def ha_indexer(self) -> HaIndexer:
        return self.server.ha_indexer  # type: ignore

    @property
    def provider_factory(self) -> ProviderFactory:
        return self.server.provider_factory  # type: ignore

    def send_json(self, status: int, data: Dict[str, Any]) -> None:
        """Send JSON response with CORS headers."""
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        """Handle CORS pre-flight requests."""
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
        self.end_headers()

    @staticmethod
    def is_trusted_client(client_ip: str) -> bool:
        """Loopback and the Supervisor internal network (hassio, 172.30.32.0/23:
        Ingress proxy and Home Assistant Core) are trusted. The default Docker
        bridge (172.17.0.0/16) is not."""
        return client_ip in ("127.0.0.1", "::1", "localhost") or client_ip.startswith(("172.30.32.", "172.30.33."))

    def check_authorization(self) -> bool:
        """Validate Bearer token with local access exemption."""
        is_local = self.is_trusted_client(self.client_address[0])

        auth_header = self.headers.get("Authorization", "")
        token = None
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
        elif auth_header:
            token = auth_header.strip()

        if not self.auth_manager.validate_token(token):
            if is_local:
                return True
            self.send_json(
                HTTPStatus.UNAUTHORIZED,
                {
                    "success": False,
                    "error": "Jeton d'authentification invalide ou manquant (Unauthorized)",
                },
            )
            return False
        return True

    def read_json_body(self) -> Optional[Dict[str, Any]]:
        """Parse request body as JSON."""
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length == 0:
            return {}
        try:
            raw = self.rfile.read(content_length).decode("utf-8")
            return json.loads(raw)
        except Exception as err:
            logger.warning("Failed parsing JSON body: %s", err)
            return None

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
                                ev = q.get_nowait()
                                line = f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                                self.wfile.write(line.encode("utf-8"))
                                self.wfile.flush()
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
                    line = f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                    self.wfile.write(line.encode("utf-8"))
                    self.wfile.flush()
                except Exception:
                    # Client disconnected, but background worker keeps running!
                    break

                if event.get("type") in ("finished", "error", "cancelled"):
                    break
        finally:
            turn.unsubscribe(q)
            # The SSE body has no Content-Length: it must be terminated by closing
            # the connection, otherwise HTTP/1.1 clients wait for more data.
            self.close_connection = True

    def serve_static(self, rel_path: str) -> bool:
        """Serve static files for the Ingress web UI."""
        web_dir: Path = self.server.web_dir  # type: ignore
        if not web_dir.is_dir():
            return False

        if rel_path in ("", "/"):
            rel_path = "index.html"
        rel_path = rel_path.lstrip("/")

        clean_path = (web_dir / rel_path).resolve()
        if not clean_path.is_file() or not clean_path.is_relative_to(web_dir.resolve()):
            # If not found directly, try index.html for SPA routing
            clean_path = (web_dir / "index.html").resolve()
            if not clean_path.is_file():
                return False

        content_type, _ = mimetypes.guess_type(str(clean_path))
        content_type = content_type or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"

        try:
            with open(clean_path, "rb") as f:
                content = f.read()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return True
        except Exception as err:
            logger.warning("Error serving static %s: %s", clean_path, err)
            return False

    def proxy_terminal(self) -> None:
        """Reverse-proxy HTTP and WebSocket requests to ttyd on port 8097.

        The terminal gives shell-level access, so it is only reachable through the
        Ingress server (authenticated by Home Assistant), never through the bridge
        port that is published on the host network.
        """
        if not getattr(self.server, "is_ingress", True):
            self.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": "Terminal disponible uniquement via Ingress"})
            return
        backend_host = "127.0.0.1"
        backend_port = 8097
        clean_path = self.get_clean_path()
        if "?" in self.path:
            query = self.path.split("?", 1)[1]
            clean_path = f"{clean_path}?{query}"

        is_ws = (self.headers.get("Upgrade", "").lower() == "websocket")

        if is_ws:
            try:
                backend_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                backend_sock.connect((backend_host, backend_port))

                backend_requestline = f"{self.command} {clean_path} HTTP/1.1\r\n".encode("latin-1")
                headers_list = []
                for k, v in self.headers.items():
                    if k.lower() == "host":
                        headers_list.append(b"Host: 127.0.0.1:8097\r\n")
                    else:
                        headers_list.append(f"{k}: {v}\r\n".encode("latin-1"))
                backend_sock.sendall(backend_requestline + b"".join(headers_list) + b"\r\n")

                client_sock = self.connection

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
                self.close_connection = True
            except Exception as err:
                logger.error("Terminal WebSocket proxy error: %s", err)
            return

        # Normal HTTP proxy for ttyd HTML, JS, CSS, token
        try:
            backend_url = f"http://{backend_host}:{backend_port}{clean_path}"
            headers_dict = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length")}
            body = None
            if self.command == "POST":
                content_len = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_len) if content_len > 0 else None

            req = urllib.request.Request(backend_url, data=body, headers=headers_dict, method=self.command)
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.send_response(resp.status)
                for h, v in resp.getheaders():
                    if h.lower() not in ("transfer-encoding", "content-length"):
                        self.send_header(h, v)
                data = resp.read()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as err:
            self.send_response(err.code)
            for h, v in err.headers.items():
                if h.lower() not in ("transfer-encoding", "content-length"):
                    self.send_header(h, v)
            err_body = err.read()
            self.send_header("Content-Length", str(len(err_body)))
            self.end_headers()
            self.wfile.write(err_body)
        except Exception as err:
            logger.warning("Terminal proxy error for %s: %s", clean_path, err)
            self.send_json(HTTPStatus.BAD_GATEWAY, {"error": f"Terminal Ingress non disponible ({err})"})

    def do_GET(self) -> None:
        """Handle GET requests."""
        path = self.get_clean_path()

        # Terminal proxy route
        if path.startswith("/terminal"):
            self.proxy_terminal()
            return

        # 1. API Conversations list
        if path == "/api/conversations":
            if not self.check_authorization():
                return
            convs = self.conv_store.list_conversations()
            self.send_json(HTTPStatus.OK, {"success": True, "conversations": convs})
            return

        # 2. API Single Conversation & Stream Reconnection
        if path.startswith("/api/conversations/"):
            if not self.check_authorization():
                return
            clean_sub = path.replace("/api/conversations/", "").strip()

            # Live Stream Reconnection endpoint
            if clean_sub.endswith("/stream"):
                conv_id = clean_sub.replace("/stream", "").strip()
                turn = self.turn_manager.get_turn(conv_id)
                if not turn:
                    self.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": "Aucune tâche en cours pour cette discussion"})
                    return
                self.stream_turn_sse(turn)
                return

            conv_id = clean_sub
            conv = self.conv_store.get_conversation(conv_id)
            if conv:
                conv_copy = dict(conv)
                turn = self.turn_manager.get_turn(conv_id)
                if turn:
                    conv_copy["active_turn"] = turn.get_snapshot()
                self.send_json(HTTPStatus.OK, {"success": True, "conversation": conv_copy})
            else:
                self.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": "Conversation introuvable"})
            return

        # 3. Status endpoint
        if path in ("/api/status", "/api/health"):
            if not self.check_authorization():
                return
            active_prov = self.provider_factory.get_active_provider()
            auth_ok, auth_msg = active_prov.check_auth(timeout=5)
            mcps = self.mcp_manager.list_mcp_servers()
            models = active_prov.list_models()
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "version": "1.8.22",
                    "active_provider": active_prov.provider_id,
                    "provider_name": active_prov.display_name,
                    "provider_authenticated": auth_ok,
                    "provider_status_message": auth_msg,
                    "agy_binary": self.agy_client.binary_path,
                    "agy_installed": self.agy_client.is_installed(),
                    "agy_authenticated": auth_ok if active_prov.provider_id == "agy" else self.agy_client.is_installed(),
                    "agy_status_message": auth_msg if active_prov.provider_id == "agy" else "Inactif",
                    "mcp_servers": mcps,
                    "models_count": len(models),
                },
            )
            return

        # RTK (Rust Token Killer) status endpoint
        if path == "/api/rtk/status":
            if not self.check_authorization():
                return
            rtk_bin = shutil.which("rtk")
            if not rtk_bin:
                for cand in [
                    Path("/usr/local/bin/rtk"),
                    Path("/usr/bin/rtk"),
                    Path.home() / ".local" / "bin" / "rtk",
                ]:
                    if cand.is_file():
                        rtk_bin = str(cand)
                        break

            if not rtk_bin:
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "success": True,
                        "installed": False,
                        "message": "Le binaire 'rtk' n'est pas installé sur ce système.",
                    },
                )
                return

            now = time.time()
            global _cached_rtk_gain, _cached_rtk_time
            with _cached_rtk_lock:
                if _cached_rtk_gain and (now - _cached_rtk_time < 30.0):
                    self.send_json(HTTPStatus.OK, _cached_rtk_gain)
                    return

            try:
                res = subprocess.run(
                    [rtk_bin, "gain", "--format", "json"],
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=False,
                )
                gain_data = json.loads(res.stdout) if res.stdout.strip() else {}
                summary = gain_data.get("summary", {})
                payload = {
                    "success": True,
                    "installed": True,
                    "binary_path": rtk_bin,
                    "summary": summary,
                }
                with _cached_rtk_lock:
                    _cached_rtk_gain = payload
                    _cached_rtk_time = now
                self.send_json(HTTPStatus.OK, payload)
            except Exception as ex:
                logger.warning("Error querying rtk gain: %s", ex)
                with _cached_rtk_lock:
                    if _cached_rtk_gain:
                        self.send_json(HTTPStatus.OK, _cached_rtk_gain)
                        return
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "success": True,
                        "installed": True,
                        "binary_path": rtk_bin,
                        "summary": {
                            "total_commands": 0,
                            "total_saved": 0,
                            "avg_savings_pct": 0.0,
                        },
                        "error": str(ex),
                    },
                )
            return

        # Providers endpoint
        if path == "/api/providers":
            if not self.check_authorization():
                return
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "active_provider": self.provider_factory.get_active_provider_id(),
                    "providers": self.provider_factory.list_providers(),
                },
            )
            return

        # Providers Quotas endpoint
        if path == "/api/providers/quota":
            if not self.check_authorization():
                return
            active_prov = self.provider_factory.get_active_provider()
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "active_provider": self.provider_factory.get_active_provider_id(),
                    "quota": active_prov.get_quota_status() if active_prov else {},
                    "all_quotas": self.provider_factory.get_all_quotas(),
                },
            )
            return

        # Settings endpoint
        if path == "/api/settings":
            if not self.check_authorization():
                return
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "pre_prompt": self.auth_manager.get_pre_prompt(),
                    "personality": self.auth_manager.get_personality(),
                    "personalities": self.auth_manager.get_personalities(),
                    "model": self.auth_manager.get_default_model(),
                    "effort": self.auth_manager.get_default_effort(),
                    "mcp_mode": self.auth_manager.get_mcp_mode(),
                },
            )
            return

        # Personalities endpoint
        if path == "/api/personalities":
            if not self.check_authorization():
                return
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "personalities": self.auth_manager.get_personalities(),
                },
            )
            return

        # 4. MCP List endpoint
        if path == "/api/mcp/list":
            if not self.check_authorization():
                return
            mcps = self.mcp_manager.list_mcp_servers()
            self.send_json(HTTPStatus.OK, {"success": True, "servers": mcps})
            return

        # 5. Models list
        if path == "/api/models":
            if not self.check_authorization():
                return
            models = self.provider_factory.get_active_provider().list_models()
            self.send_json(HTTPStatus.OK, {"success": True, "models": models})
            return

        # 6. Auth status (active provider: agy, codex, etc.)
        if path == "/api/auth/status":
            active_prov = self.provider_factory.get_active_provider()
            auth_ok, auth_msg = active_prov.check_auth(timeout=5)
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "active_provider": active_prov.provider_id,
                    "provider_name": active_prov.display_name,
                    "authenticated": auth_ok,
                    "agy_authenticated": auth_ok if active_prov.provider_id == "agy" else None,
                    "message": auth_msg,
                },
            )
            return

        # 7. Inventory & Knowledge endpoint
        if path == "/api/inventory":
            if not self.check_authorization():
                return
            inventory_path = Path("/data/ha_inventory.json")
            if not inventory_path.is_file():
                inventory_path = Path(__file__).resolve().parent.parent / "ha_inventory.json"
            if inventory_path.is_file():
                try:
                    data = json.loads(inventory_path.read_text(encoding="utf-8"))
                    counts = {
                        "weather": len(data.get("weather", [])),
                        "climates": len(data.get("climates", [])),
                        "temperatures": len(data.get("temperatures", [])),
                        "energy_heating": len(data.get("energy_heating", [])),
                        "covers": len(data.get("covers", [])),
                        "lights": len(data.get("lights", [])),
                        "switches": len(data.get("switches", [])),
                    }
                    self.send_json(
                        HTTPStatus.OK,
                        {
                            "success": True,
                            "inventory": data,
                            "counts": counts,
                            "scanned_at": data.get("scanned_at"),
                        },
                    )
                    return
                except Exception as ex:
                    logger.debug("Error reading inventory file: %s", ex)

            res = self.ha_indexer.run_indexing()
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "inventory": res.get("data"),
                    "counts": res.get("counts"),
                    "scanned_at": res.get("scanned_at"),
                },
            )
            return

        # Fallback to static web UI files
        if self.serve_static(path):
            return

        self.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": f"Endpoint inconnu : {path}"})

    def do_POST(self) -> None:
        """Handle POST requests."""
        path = self.get_clean_path()

        # Terminal proxy route
        if path.startswith("/terminal"):
            self.proxy_terminal()
            return

        payload = self.read_json_body()
        if payload is None:
            self.send_json(HTTPStatus.BAD_REQUEST, {"success": False, "error": "JSON invalide"})
            return

        # 0. Settings update endpoint
        if path == "/api/settings":
            if not self.check_authorization():
                return
            if "pre_prompt" in payload:
                self.auth_manager.set_pre_prompt(str(payload.get("pre_prompt", "")))
            if "personality" in payload:
                self.auth_manager.set_personality(str(payload.get("personality", "none")))
            if "model" in payload and payload.get("model"):
                self.auth_manager.set_default_model(str(payload["model"]))
            if "effort" in payload and payload.get("effort"):
                self.auth_manager.set_default_effort(str(payload["effort"]))
            if "mcp_mode" in payload and payload.get("mcp_mode"):
                new_mode = str(payload["mcp_mode"]).strip().lower()
                self.auth_manager.set_mcp_mode(new_mode)
                self.mcp_manager.auto_configure_homeassistant_mcp(mode=new_mode)
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "pre_prompt": self.auth_manager.get_pre_prompt(),
                    "personality": self.auth_manager.get_personality(),
                    "model": self.auth_manager.get_default_model(),
                    "effort": self.auth_manager.get_default_effort(),
                    "mcp_mode": self.auth_manager.get_mcp_mode(),
                },
            )
            return

        # Providers select & config endpoints
        if path == "/api/providers/select":
            if not self.check_authorization():
                return
            pid = payload.get("provider", "agy").strip()
            ok = self.provider_factory.set_active_provider(pid)
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": ok,
                    "active_provider": self.provider_factory.get_active_provider_id(),
                    "models": self.provider_factory.get_active_provider().list_models(),
                },
            )
            return

        if path == "/api/providers/config":
            if not self.check_authorization():
                return
            pid = payload.get("provider", "").strip()
            cfg = payload.get("config", {})
            if pid and isinstance(cfg, dict):
                self.provider_factory.update_provider_config(pid, cfg)
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "active_provider": self.provider_factory.get_active_provider_id(),
                    "providers": self.provider_factory.list_providers(),
                },
            )
            return

        # 1. Create new conversation
        if path == "/api/conversations":
            if not self.check_authorization():
                return
            title = payload.get("title")
            conv = self.conv_store.create_conversation(title=title)
            self.send_json(HTTPStatus.CREATED, {"success": True, "conversation": conv})
            return

        # 2. Send message in a conversation thread (Streaming SSE or JSON)
        if path.startswith("/api/conversations/") and path.endswith("/send"):
            if not self.check_authorization():
                return
            conv_id = path.replace("/api/conversations/", "").replace("/send", "").strip()
            prompt = payload.get("prompt", "").strip()
            if not prompt:
                self.send_json(HTTPStatus.BAD_REQUEST, {"success": False, "error": "Le prompt ne peut pas être vide"})
                return

            # Store user message
            self.conv_store.add_message(conv_id=conv_id, role="user", text=prompt)

            model = payload.get("model")
            effort = payload.get("effort") or self.auth_manager.get_default_effort()
            timeout = int(payload.get("timeout", 300))
            stream_mode = payload.get("stream", True)
            pre_prompt = payload.get("pre_prompt")
            if pre_prompt is None:
                pre_prompt = self.auth_manager.get_pre_prompt()

            if not stream_mode:
                conv = self.conv_store.get_conversation(conv_id)
                target_session_id = conv.get("agy_conversation_id") if conv else None
                sync_prompt = prompt
                if pre_prompt and pre_prompt.strip() and (target_session_id is None or len(conv.get("messages", [])) <= 1):
                    sync_prompt = f"[Consignes système / Pré-prompt de l'utilisateur : {pre_prompt.strip()}]\n\n{prompt}"

                active_prov = self.provider_factory.get_active_provider()
                logger.info("Executing sync turn for conversation %s with provider %s (session_id=%s): '%s...'", conv_id, active_prov.provider_id, target_session_id, prompt[:40])

                if active_prov.provider_id == "agy":
                    result = self.agy_client.process(
                        prompt=sync_prompt,
                        conversation_id=target_session_id,
                        model=model,
                        effort=effort,
                        dangerously_skip_permissions=self.auth_manager.get_skip_permissions(),
                        timeout=timeout,
                    )
                else:
                    full_resp = ""
                    last_usage = None
                    t_start = time.time()
                    try:
                        for ev in active_prov.process_stream(
                            prompt=sync_prompt,
                            conversation_id=target_session_id,
                            model=model,
                            effort=effort,
                            timeout=timeout,
                            pre_prompt=pre_prompt,
                        ):
                            if ev.get("type") == "text_delta":
                                full_resp += ev.get("delta", "")
                            elif ev.get("type") == "done":
                                if not full_resp and ev.get("response"):
                                    full_resp = ev.get("response", "")
                                if ev.get("usage"):
                                    last_usage = ev.get("usage")
                        result = {
                            "success": True,
                            "status": "SUCCESS",
                            "response": full_resp,
                            "duration_seconds": round(time.time() - t_start, 2),
                            "usage": last_usage or {},
                        }
                    except Exception as ex:
                        logger.error("Sync execution failed on %s: %s", active_prov.provider_id, ex)
                        result = {
                            "success": False,
                            "status": "ERROR",
                            "error": str(ex),
                            "response": f"Erreur du fournisseur {active_prov.display_name}: {ex}",
                        }

                actual_session_id = result.get("conversation_id")
                if actual_session_id:
                    self.conv_store.set_agy_conversation_id(conv_id, actual_session_id)

                response_text = result.get("response", "").strip()
                if not response_text:
                    if not result.get("success"):
                        default_err = "Aucune réponse reçue de l'agent."
                        err_msg = result.get("error", default_err)
                        response_text = f"Erreur : {err_msg}"
                    else:
                        response_text = "Action exécutée."

                # Store assistant message
                assistant_msg = self.conv_store.add_message(
                    conv_id=conv_id,
                    role="assistant",
                    text=response_text,
                    tokens=result.get("usage", {}).get("total_tokens"),
                    duration=result.get("duration_seconds"),
                )

                conv = self.conv_store.get_conversation(conv_id)
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "success": result.get("success", False),
                        "message": assistant_msg,
                        "conversation": conv,
                        "status": result.get("status"),
                        "duration_seconds": result.get("duration_seconds"),
                        "usage": result.get("usage", {}),
                    },
                )
                return

            # Start or subscribe to background turn via TurnManager
            turn = self.turn_manager.start_turn(
                conv_id=conv_id,
                prompt=prompt,
                agy_client=self.agy_client,
                conv_store=self.conv_store,
                model=model,
                effort=effort,
                timeout=timeout,
                pre_prompt=pre_prompt,
                provider=self.provider_factory.get_active_provider(),
                skip_permissions=self.auth_manager.get_skip_permissions(),
            )

            # Stream live events to this client (turn continues in background if client leaves)
            self.stream_turn_sse(turn)
            return

        # Compact conversation context
        if path.startswith("/api/conversations/") and path.endswith("/compact"):
            if not self.check_authorization():
                return
            conv_id = path.replace("/api/conversations/", "").replace("/compact", "").strip()
            conv = self.conv_store.get_conversation(conv_id)
            if not conv:
                self.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": "Conversation introuvable"})
                return

            active_prov = self.provider_factory.get_active_provider()
            target_session_id = conv.get("agy_conversation_id")

            if active_prov.provider_id == "agy" and target_session_id:
                logger.info("Triggering agy context compaction for conversation %s (session_id=%s)", conv_id, target_session_id)
                result = self.agy_client.compact_conversation(conversation_id=target_session_id, timeout=90)
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "success": result.get("success", False),
                        "status": result.get("status"),
                        "response": result.get("response", "Conversation compactée avec succès."),
                        "tokens": result.get("usage", {}).get("total_tokens"),
                    },
                )
                return

            # For stateless providers or non-agy sessions, optimize message history directly
            messages = conv.get("messages", [])
            if len(messages) <= 2:
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "success": True,
                        "status": "ALREADY_COMPACT",
                        "response": "La discussion est déjà concise (2 messages ou moins).",
                    },
                )
                return

            older_count = len(messages) - 2
            keep_messages = messages[-2:]
            summary_msg = {
                "id": secrets.token_hex(8),
                "role": "assistant",
                "text": f"🧹 [Synthèse de l'historique : {older_count} messages archivés pour alléger le contexte]",
                "timestamp": time.time(),
                "tokens": 0,
            }
            conv["messages"] = [summary_msg] + keep_messages
            self.conv_store.save()
            logger.info("Compacted conversation %s (%d messages pruned for provider %s)", conv_id, older_count, active_prov.provider_id)
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "status": "SUCCESS",
                    "response": f"Mémoire de la discussion optimisée ({older_count} messages archivés).",
                },
            )
            return

        # Cancel active turn for conversation
        if path.startswith("/api/conversations/") and path.endswith("/cancel"):
            if not self.check_authorization():
                return
            conv_id = path.replace("/api/conversations/", "").replace("/cancel", "").strip()
            logger.info("Received turn cancel request for conversation %s", conv_id)
            cancelled = self.turn_manager.cancel_turn(conv_id)
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "cancelled": cancelled,
                    "conv_id": conv_id,
                },
            )
            return

        # Trigger on-demand entity inventory re-scan & HA_CONTEXT.md generation
        if path == "/api/inventory/scan":
            if not self.check_authorization():
                return
            logger.info("Triggered on-demand Home Assistant knowledge re-indexing...")
            res = self.ha_indexer.run_indexing()
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": res.get("success", True),
                    "counts": res.get("counts"),
                    "scanned_at": res.get("scanned_at"),
                    "inventory": res.get("data"),
                },
            )
            return

        # 3. Auto-configure MCP with Home Assistant
        if path == "/api/mcp/setup":
            if not self.check_authorization():
                return
            token = payload.get("token") if isinstance(payload, dict) else None
            url = payload.get("url") if isinstance(payload, dict) else None
            success, msg = self.mcp_manager.auto_configure_homeassistant_mcp(custom_token=token, custom_url=url)
            servers = self.mcp_manager.list_mcp_servers()
            self.send_json(HTTPStatus.OK, {"success": success, "message": msg, "servers": servers})
            return

        # 4. Backward-compatible /api/process (for HA Assist conversation entity)
        if path in ("/api/process", "/api/chat"):
            if not self.check_authorization():
                return
            prompt = payload.get("prompt", "")
            if not prompt:
                self.send_json(HTTPStatus.BAD_REQUEST, {"success": False, "error": "Prompt requis"})
                return

            conv_id = payload.get("conversation_id")
            model = payload.get("model")
            effort = payload.get("effort") or self.auth_manager.get_default_effort()
            timeout = int(payload.get("timeout", 300))
            pre_prompt = payload.get("system_prompt") or self.auth_manager.get_pre_prompt()
            effective_prompt = prompt
            if pre_prompt and pre_prompt.strip() and not conv_id:
                effective_prompt = f"[Consignes système : {pre_prompt.strip()}]\n\n{prompt}"

            active_prov = self.provider_factory.get_active_provider()
            if active_prov.provider_id == "agy":
                res = self.agy_client.process(
                    prompt=effective_prompt,
                    conversation_id=conv_id,
                    model=model,
                    effort=effort,
                    dangerously_skip_permissions=self.auth_manager.get_skip_permissions(),
                    timeout=timeout,
                )
            else:
                full_resp = ""
                for ev in active_prov.process_stream(
                    prompt=effective_prompt,
                    conversation_id=conv_id,
                    model=model,
                    effort=effort,
                    timeout=timeout,
                ):
                    if ev.get("type") == "text_delta":
                        full_resp += ev.get("delta", "")
                    elif ev.get("type") == "done" and not full_resp:
                        full_resp = ev.get("response", "")
                res = {"success": True, "status": "SUCCESS", "response": full_resp}

            status_code = HTTPStatus.OK if res.get("success") else HTTPStatus.INTERNAL_SERVER_ERROR
            self.send_json(status_code, res)
            return

        # 5. Auth check (checks active provider: agy, codex, groq, etc.)
        if path in ("/api/auth/check", "/api/auth/verify"):
            if not self.check_authorization():
                return
            active_prov = self.provider_factory.get_active_provider()
            auth_ok, auth_msg = active_prov.check_auth(timeout=5)
            self.send_json(
                HTTPStatus.OK,
                {
                    "success": True,
                    "valid": True,
                    "active_provider": active_prov.provider_id,
                    "provider_name": active_prov.display_name,
                    "authenticated": auth_ok,
                    "agy_authenticated": auth_ok if active_prov.provider_id == "agy" else None,
                    "message": auth_msg,
                },
            )
            return

        # 6. Save Provider API key
        if path == "/api/auth/api-key":
            if not self.check_authorization():
                return
            key = (payload.get("api_key") or "").strip()
            if not key:
                self.send_json(HTTPStatus.BAD_REQUEST, {"success": False, "error": "Clé API requise"})
                return
            active_prov = self.provider_factory.get_active_provider()
            if active_prov.provider_id in ("codex", "groq", "openrouter"):
                self.provider_factory.update_provider_config(active_prov.provider_id, {"api_key": key})
            self.auth_manager.set_gemini_api_key(key)
            auth_ok, auth_msg = active_prov.check_auth(timeout=5)
            self.send_json(HTTPStatus.OK, {"success": True, "authenticated": auth_ok, "message": auth_msg})
            return

        self.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": f"Endpoint inconnu : {path}"})

    def do_PATCH(self) -> None:
        """Handle PATCH requests (e.g. rename conversation)."""
        path = self.get_clean_path()
        if path.startswith("/api/conversations/"):
            if not self.check_authorization():
                return
            conv_id = path.replace("/api/conversations/", "").strip()
            payload = self.read_json_body() or {}
            new_title = payload.get("title", "").strip()
            if not new_title:
                self.send_json(HTTPStatus.BAD_REQUEST, {"success": False, "error": "Titre requis"})
                return
            ok = self.conv_store.rename_conversation(conv_id, new_title)
            if ok:
                self.send_json(HTTPStatus.OK, {"success": True, "conversation": self.conv_store.get_conversation(conv_id)})
            else:
                self.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": "Conversation non trouvée"})
            return

        self.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": f"Endpoint inconnu : {path}"})

    def do_DELETE(self) -> None:
        """Handle DELETE requests (e.g. delete conversation)."""
        path = self.get_clean_path()
        if path.startswith("/api/conversations/"):
            if not self.check_authorization():
                return
            conv_id = path.replace("/api/conversations/", "").strip()
            ok = self.conv_store.delete_conversation(conv_id)
            if ok:
                self.send_json(HTTPStatus.OK, {"success": True, "message": "Conversation supprimée"})
            else:
                self.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": "Conversation non trouvée"})
            return

        self.send_json(HTTPStatus.NOT_FOUND, {"success": False, "error": f"Endpoint inconnu : {path}"})

    def log_message(self, format: str, *args: Any) -> None:
        """Custom HTTP request logger."""
        logger.info("%s - %s", self.address_string(), format % args)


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
    ) -> None:
        super().__init__(server_address, ChassitantRequestHandler)
        self.is_ingress = is_ingress
        self.auth_manager = auth_manager
        self.agy_client = agy_client
        self.conv_store = conv_store or ConversationStore()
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

    auth_ok, auth_msg = agy_cli.check_auth(timeout=5)
    print(f"🔐 Statut Google Antigravity : {auth_msg}", flush=True)

    # Launch non-blocking background initial indexing so HA_CONTEXT.md is ready
    def _run_boot_indexing() -> None:
        import time
        time.sleep(1.5)
        try:
            print("🏠 Indexation des entités et génération de HA_CONTEXT.md...", flush=True)
            res = ha_indexer.run_indexing()
            print(f"   -> {res.get('total_entities', 0)} entités scannées ({res.get('counts', {})})", flush=True)
        except Exception as err:
            logger.debug("Boot indexing notice: %s", err)

    threading.Thread(target=_run_boot_indexing, daemon=True, name="BootIndexer").start()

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
