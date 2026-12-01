"""HTTP contract tests for the bridge API.

These tests pin the observable behaviour of every route (status codes, JSON keys,
access control) so the server internals can be refactored safely. Providers and
Home Assistant services are replaced by fakes: nothing here needs agy, codex or a
real Home Assistant instance.
"""

import http.client
import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from unittest import mock

from bridge.agy_client import AgyClient
from bridge.auth_manager import AuthManager
from bridge.conversation_store import ConversationStore
from bridge.server import ChassitantBridgeServer, ChassitantRequestHandler


class FakeProvider:
    """Minimal stand-in for a BaseProvider that answers instantly."""

    provider_id = "fake"
    display_name = "Fake Provider"

    def __init__(self, reply: str = "Bonjour depuis le faux provider") -> None:
        self.reply = reply
        self.calls: List[Dict[str, Any]] = []

    def check_auth(self, timeout: int = 15) -> Tuple[bool, str]:
        return True, "Authentification active (fake)."

    def list_models(self) -> List[Dict[str, str]]:
        return [{"id": "fake-model", "name": "Fake Model"}]

    def get_quota_status(self) -> Dict[str, Any]:
        return {"provider": self.provider_id}

    def process_stream(self, prompt: str, **kwargs: Any) -> Iterator[Dict[str, Any]]:
        self.calls.append({"prompt": prompt, **kwargs})
        half = len(self.reply) // 2
        yield {"type": "text_delta", "delta": self.reply[:half]}
        yield {"type": "text_delta", "delta": self.reply[half:]}
        yield {"type": "done", "response": self.reply, "usage": {"total_tokens": 42}}


# Every API route: (method, path template). "{id}" is replaced by a conversation id.
PROTECTED_ROUTES: List[Tuple[str, str]] = [
    ("GET", "/api/conversations"),
    ("GET", "/api/conversations/{id}"),
    ("GET", "/api/conversations/{id}/stream"),
    ("GET", "/api/status"),
    ("GET", "/api/health"),
    ("GET", "/api/rtk/status"),
    ("GET", "/api/providers"),
    ("GET", "/api/providers/quota"),
    ("GET", "/api/settings"),
    ("GET", "/api/personalities"),
    ("GET", "/api/mcp/list"),
    ("GET", "/api/models"),
    ("GET", "/api/inventory"),
    ("POST", "/api/settings"),
    ("POST", "/api/providers/select"),
    ("POST", "/api/providers/config"),
    ("POST", "/api/conversations"),
    ("POST", "/api/conversations/{id}/send"),
    ("POST", "/api/conversations/{id}/compact"),
    ("POST", "/api/conversations/{id}/cancel"),
    ("POST", "/api/inventory/scan"),
    ("POST", "/api/mcp/setup"),
    ("POST", "/api/process"),
    ("POST", "/api/chat"),
    ("POST", "/api/auth/check"),
    ("POST", "/api/auth/verify"),
    ("POST", "/api/auth/api-key"),
    ("PATCH", "/api/conversations/{id}"),
    ("DELETE", "/api/conversations/{id}"),
]

PUBLIC_ROUTES: List[Tuple[str, str]] = [
    ("GET", "/api/auth/status"),
]


class ApiContractTestCase(unittest.TestCase):
    """Spins up one bridge server with fake collaborators for the whole class."""

    port = 18111

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="chassitant-api-"))
        cls.web_dir = cls.tmp / "web"
        cls.web_dir.mkdir()
        (cls.web_dir / "index.html").write_text("<html>index</html>", encoding="utf-8")
        (cls.web_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
        # A sibling directory sharing the "web" prefix must never be served.
        (cls.tmp / "web-secret").mkdir()
        (cls.tmp / "web-secret" / "secret.txt").write_text("TOP SECRET", encoding="utf-8")

        with mock.patch.object(AuthManager, "_read_addon_options", return_value={}):
            cls.auth_mgr = AuthManager(config_dir=cls.tmp)
        cls.token = cls.auth_mgr.get_api_key()
        cls.provider = FakeProvider()
        cls.mcp = mock.Mock()
        cls.mcp.list_mcp_servers.return_value = [{"name": "homeassistant"}]
        cls.mcp.auto_configure_homeassistant_mcp.return_value = (True, "MCP configuré")
        cls.indexer = mock.Mock()
        cls.indexer.run_indexing.return_value = {
            "success": True,
            "data": {"lights": []},
            "counts": {"lights": 0},
            "scanned_at": "2026-12-01T00:00:00",
        }
        cls.factory = mock.Mock()
        cls.factory.get_active_provider.return_value = cls.provider
        cls.factory.get_active_provider_id.return_value = cls.provider.provider_id
        cls.factory.list_providers.return_value = [{"id": "fake"}]
        cls.factory.get_all_quotas.return_value = {}
        cls.factory.set_active_provider.return_value = True

        cls.server = ChassitantBridgeServer(
            ("127.0.0.1", cls.port),
            cls.auth_mgr,
            AgyClient(),
            conv_store=ConversationStore(data_dir=cls.tmp),
            mcp_manager=cls.mcp,
            web_dir=cls.web_dir,
            ha_indexer=cls.indexer,
            provider_factory=cls.factory,
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        time.sleep(0.2)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        token: Optional[str] = "default",
        raw_body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Any, Dict[str, str]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        hdrs = dict(headers or {})
        if token == "default":
            token = self.token
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        data = raw_body
        if data is None and body is not None:
            data = json.dumps(body).encode("utf-8")
        if data is not None:
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        payload = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        ctype = resp_headers.get("content-type", "")
        if ctype.startswith("application/json"):
            return resp.status, json.loads(payload.decode("utf-8")), resp_headers
        return resp.status, payload.decode("utf-8", errors="replace"), resp_headers

    def new_conversation(self, title: str = "Test") -> str:
        status, data, _ = self.call("POST", "/api/conversations", {"title": title})
        self.assertEqual(status, 201)
        return data["conversation"]["id"]


class TestAccessControl(ApiContractTestCase):
    """Every API route is protected unless explicitly declared public."""

    port = 18112

    def test_protected_routes_reject_untrusted_clients_without_token(self) -> None:
        with mock.patch.object(ChassitantRequestHandler, "is_trusted_client", return_value=False):
            for method, tpl in PROTECTED_ROUTES:
                with self.subTest(route=f"{method} {tpl}"):
                    body = {} if method in ("POST", "PATCH") else None
                    status, data, _ = self.call(method, tpl.replace("{id}", "abc"), body, token=None)
                    self.assertEqual(status, 401, data)
                    self.assertFalse(data["success"])

    def test_protected_routes_reject_wrong_token(self) -> None:
        with mock.patch.object(ChassitantRequestHandler, "is_trusted_client", return_value=False):
            status, _, _ = self.call("GET", "/api/conversations", token="not-the-token")
            self.assertEqual(status, 401)

    def test_valid_token_is_accepted_from_untrusted_client(self) -> None:
        with mock.patch.object(ChassitantRequestHandler, "is_trusted_client", return_value=False):
            status, data, _ = self.call("GET", "/api/conversations")
            self.assertEqual(status, 200)
            self.assertTrue(data["success"])

    def test_public_routes_do_not_require_token(self) -> None:
        with mock.patch.object(ChassitantRequestHandler, "is_trusted_client", return_value=False):
            for method, path in PUBLIC_ROUTES:
                with self.subTest(route=f"{method} {path}"):
                    status, _, _ = self.call(method, path, token=None)
                    self.assertEqual(status, 200)

    def test_route_table_matches_access_matrix(self) -> None:
        """A new route must be added to PROTECTED_ROUTES or PUBLIC_ROUTES on purpose."""
        declared = {(r.method, r.template.replace("{conv_id}", "{id}")): r.public for r in self.server.router.routes}
        expected = {**{r: False for r in PROTECTED_ROUTES}, **{r: True for r in PUBLIC_ROUTES}}
        self.assertEqual(declared, expected)

    def test_trusted_networks(self) -> None:
        trusted = ChassitantRequestHandler.is_trusted_client
        for ip in ("127.0.0.1", "::1", "172.30.32.2", "172.30.33.5"):
            self.assertTrue(trusted(ip), ip)
        for ip in ("172.17.0.2", "192.168.1.10", "172.30.34.1", "10.0.0.1"):
            self.assertFalse(trusted(ip), ip)

    def test_terminal_only_on_ingress_server(self) -> None:
        self.server.is_ingress = False
        try:
            for method in ("GET", "POST"):
                status, _, _ = self.call(method, "/terminal/", body={} if method == "POST" else None)
                self.assertEqual(status, 404)
        finally:
            self.server.is_ingress = True


class TestConversationsApi(ApiContractTestCase):
    port = 18113

    def test_create_get_rename_delete(self) -> None:
        conv_id = self.new_conversation("Première")

        status, data, _ = self.call("GET", f"/api/conversations/{conv_id}")
        self.assertEqual(status, 200)
        self.assertEqual(data["conversation"]["title"], "Première")

        status, data, _ = self.call("GET", "/api/conversations")
        self.assertIn(conv_id, [c["id"] for c in data["conversations"]])

        status, data, _ = self.call("PATCH", f"/api/conversations/{conv_id}", {"title": "Renommée"})
        self.assertEqual(status, 200)
        self.assertEqual(data["conversation"]["title"], "Renommée")

        status, data, _ = self.call("PATCH", f"/api/conversations/{conv_id}", {"title": "  "})
        self.assertEqual(status, 400)

        status, data, _ = self.call("DELETE", f"/api/conversations/{conv_id}")
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])

        status, data, _ = self.call("GET", f"/api/conversations/{conv_id}")
        self.assertEqual(status, 404)
        status, _, _ = self.call("DELETE", f"/api/conversations/{conv_id}")
        self.assertEqual(status, 404)
        status, _, _ = self.call("PATCH", f"/api/conversations/{conv_id}", {"title": "X"})
        self.assertEqual(status, 404)

    def test_stream_reconnect_without_active_turn(self) -> None:
        conv_id = self.new_conversation()
        status, data, _ = self.call("GET", f"/api/conversations/{conv_id}/stream")
        self.assertEqual(status, 404)
        self.assertFalse(data["success"])

    def test_send_requires_prompt(self) -> None:
        conv_id = self.new_conversation()
        status, data, _ = self.call("POST", f"/api/conversations/{conv_id}/send", {"prompt": "  "})
        self.assertEqual(status, 400)

    def test_send_sync_mode(self) -> None:
        conv_id = self.new_conversation()
        status, data, _ = self.call(
            "POST", f"/api/conversations/{conv_id}/send", {"prompt": "Salut", "stream": False}
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["message"]["text"], self.provider.reply)
        self.assertEqual(data["message"]["role"], "assistant")
        self.assertEqual(data["usage"], {"total_tokens": 42})
        roles = [m["role"] for m in data["conversation"]["messages"]]
        self.assertEqual(roles, ["user", "assistant"])

    def test_send_streaming_sse(self) -> None:
        conv_id = self.new_conversation()
        status, body, headers = self.call("POST", f"/api/conversations/{conv_id}/send", {"prompt": "Salut"})
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("text/event-stream"))
        events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
        types = [e.get("type") for e in events]
        self.assertIn("finished", types)
        # The assistant reply ends up stored in the conversation.
        for _ in range(20):
            _, data, _ = self.call("GET", f"/api/conversations/{conv_id}")
            msgs = data["conversation"]["messages"]
            if len(msgs) >= 2:
                break
            time.sleep(0.05)
        self.assertEqual(msgs[-1]["role"], "assistant")
        self.assertIn(self.provider.reply, msgs[-1]["text"])

    def test_cancel_without_turn(self) -> None:
        conv_id = self.new_conversation()
        status, data, _ = self.call("POST", f"/api/conversations/{conv_id}/cancel", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["conv_id"], conv_id)
        self.assertFalse(data["cancelled"])

    def test_compact_unknown_conversation(self) -> None:
        status, _, _ = self.call("POST", "/api/conversations/does-not-exist/compact", {})
        self.assertEqual(status, 404)


class TestMiscApi(ApiContractTestCase):
    port = 18114

    def test_invalid_json_body(self) -> None:
        status, data, _ = self.call("POST", "/api/settings", raw_body=b"{not json")
        self.assertEqual(status, 400)
        self.assertFalse(data["success"])

    def test_wrong_method_on_known_route(self) -> None:
        status, data, _ = self.call("DELETE", "/api/settings")
        self.assertEqual(status, 405)
        self.assertFalse(data["success"])

    def test_unknown_endpoints(self) -> None:
        for method in ("POST", "PATCH", "DELETE"):
            with self.subTest(method=method):
                status, data, _ = self.call(method, "/api/nope", {} if method != "DELETE" else None)
                self.assertEqual(status, 404)
                self.assertFalse(data["success"])

    def test_process_endpoint_with_non_agy_provider(self) -> None:
        for path in ("/api/process", "/api/chat"):
            with self.subTest(path=path):
                status, data, _ = self.call("POST", path, {"prompt": "Allume la lumière"})
                self.assertEqual(status, 200)
                self.assertEqual(data["response"], self.provider.reply)

    def test_models_and_mcp(self) -> None:
        status, data, _ = self.call("GET", "/api/models")
        self.assertEqual(data["models"][0]["id"], "fake-model")
        status, data, _ = self.call("GET", "/api/mcp/list")
        self.assertEqual(data["servers"], [{"name": "homeassistant"}])
        status, data, _ = self.call("POST", "/api/mcp/setup", {"token": "t", "url": "http://ha"})
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.mcp.auto_configure_homeassistant_mcp.assert_called_with(custom_token="t", custom_url="http://ha")

    def test_inventory_endpoints(self) -> None:
        with mock.patch("pathlib.Path.is_file", return_value=False):
            status, data, _ = self.call("GET", "/api/inventory")
        self.assertEqual(status, 200)
        self.assertEqual(data["counts"], {"lights": 0})
        status, data, _ = self.call("POST", "/api/inventory/scan", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["scanned_at"], "2026-12-01T00:00:00")

    def test_auth_endpoints(self) -> None:
        status, data, _ = self.call("GET", "/api/auth/status")
        self.assertTrue(data["authenticated"])
        self.assertEqual(data["active_provider"], "fake")
        for path in ("/api/auth/check", "/api/auth/verify"):
            status, data, _ = self.call("POST", path, {})
            self.assertTrue(data["valid"])
        status, data, _ = self.call("POST", "/api/auth/api-key", {"api_key": ""})
        self.assertEqual(status, 400)
        with mock.patch.object(AuthManager, "set_gemini_api_key") as setter:
            status, data, _ = self.call("POST", "/api/auth/api-key", {"api_key": "k-123"})
            self.assertEqual(status, 200)
            setter.assert_called_once_with("k-123")

    def test_options_preflight(self) -> None:
        status, _, headers = self.call("OPTIONS", "/api/conversations", token=None)
        self.assertEqual(status, 204)
        self.assertIn("PATCH", headers["access-control-allow-methods"])


class TestRouterAndTurns(unittest.TestCase):
    def test_router_params_and_methods(self) -> None:
        from bridge.httpd.router import Router

        router = Router()

        @router.route("GET", "/api/items/{item_id}/parts/{part}")
        def get_part(req: Any, item_id: str, part: str) -> Any:
            return 200, {"item": item_id, "part": part}

        route, params, _ = router.match("GET", "/api/items/42/parts/a.b")
        self.assertIs(route.handler, get_part)
        self.assertEqual(params, {"item_id": "42", "part": "a.b"})
        route, _, allowed = router.match("POST", "/api/items/42/parts/x")
        self.assertIsNone(route)
        self.assertEqual(allowed, ["GET"])
        route, _, allowed = router.match("GET", "/api/items/42/parts/x/extra")
        self.assertIsNone(route)
        self.assertEqual(allowed, [])

    def test_late_subscriber_gets_final_event(self) -> None:
        from bridge.turn_manager import ActiveTurn

        turn = ActiveTurn("conv", "prompt")
        turn.accumulated_text = "réponse"
        turn.broadcast({"type": "finished", "tokens": 3})
        q = turn.subscribe()
        events = [q.get_nowait() for _ in range(q.qsize())]
        self.assertEqual([e["type"] for e in events], ["text_delta", "finished"])


class TestStaticFiles(ApiContractTestCase):
    port = 18115

    def test_index_and_assets(self) -> None:
        status, body, headers = self.call("GET", "/", token=None)
        self.assertEqual(status, 200)
        self.assertIn("index", body)
        status, body, headers = self.call("GET", "/app.js", token=None)
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers["content-type"])

    def test_spa_fallback(self) -> None:
        status, body, _ = self.call("GET", "/some/client/route", token=None)
        self.assertEqual(status, 200)
        self.assertIn("index", body)

    def test_ingress_prefix_is_stripped(self) -> None:
        status, body, _ = self.call("GET", "/api/hassio_ingress/abc123/app.js", token=None)
        self.assertEqual(status, 200)
        self.assertIn("console.log", body)
        status, data, _ = self.call(
            "GET", "/ingress/xyz/api/conversations", headers={"X-Ingress-Path": "/ingress/xyz"}
        )
        self.assertEqual(status, 200)
        self.assertIn("conversations", data)

    def test_path_traversal_to_sibling_directory(self) -> None:
        for path in ("/../web-secret/secret.txt", "/%2e%2e/web-secret/secret.txt"):
            with self.subTest(path=path):
                status, body, _ = self.call("GET", path, token=None)
                self.assertNotIn("TOP SECRET", body)


if __name__ == "__main__":
    unittest.main()
