"""HTTP contract tests for the bridge API.

These tests pin the observable behaviour of every route (status codes, JSON keys,
access control) so the server internals can be refactored safely. Providers and
Home Assistant services are replaced by fakes: nothing here needs agy, codex or a
real Home Assistant instance.
"""

import base64
import http.client
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

from bridge.agy_client import AgyClient
from bridge.auth_manager import AuthManager
from bridge.conversation_store import ConversationStore
from bridge.server import ChassitantBridgeServer, ChassitantRequestHandler

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes import FAKE_INVENTORY, FakeProvider, fake_indexer, fake_mcp_manager, fake_provider_factory


# 1x1 transparent PNG.
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()


# Every API route: (method, path template). "{id}" is replaced by a conversation id.
PROTECTED_ROUTES: List[Tuple[str, str]] = [
    ("GET", "/api/conversations"),
    ("GET", "/api/conversations/{id}"),
    ("GET", "/api/conversations/{id}/stream"),
    ("GET", "/api/conversations/{id}/images/{image_id}"),
    ("GET", "/api/conversations/{id}/files/{file_id}"),
    ("GET", "/api/status"),
    ("GET", "/api/health"),
    ("GET", "/api/rtk/status"),
    ("GET", "/api/providers"),
    ("GET", "/api/providers/quota"),
    ("GET", "/api/settings"),
    ("GET", "/api/personalities"),
    ("GET", "/api/notes"),
    ("GET", "/api/docs"),
    ("GET", "/api/mcp/list"),
    ("GET", "/api/models"),
    ("GET", "/api/inventory"),
    ("POST", "/api/settings"),
    ("POST", "/api/notes"),
    ("POST", "/api/docs"),
    ("POST", "/api/chart-data"),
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
    ("DELETE", "/api/docs/{doc_id}"),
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
        cls.mcp = fake_mcp_manager()
        cls.indexer = fake_indexer()
        cls.factory = fake_provider_factory(cls.provider)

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

    LOCAL = {"speech": "Cuisine allumée", "response_type": "action_done", "failed": [], "duration": 0.1}

    def test_simple_command_handled_by_home_assistant_without_ai(self) -> None:
        conv_id = self.new_conversation()
        calls = len(self.provider.calls)
        with mock.patch("bridge.api.conversations.try_local_command", return_value=self.LOCAL) as local:
            status, data, _ = self.call(
                "POST", f"/api/conversations/{conv_id}/send", {"prompt": "Allume la cuisine", "stream": False}
            )
            self.assertEqual(status, 200)
            self.assertEqual(data["message"]["text"], "Cuisine allumée")
            self.assertEqual((data["usage"]["source"], data["usage"]["total_tokens"]), ("local", 0))
            # Streaming: same answer, stored with its step.
            conv2 = self.new_conversation()
            status, body, _ = self.call("POST", f"/api/conversations/{conv2}/send", {"prompt": "Allume la cuisine"})
            self.assertIn("finished", body)
        local.assert_called_with("Allume la cuisine")
        self.assertEqual(len(self.provider.calls), calls)  # the AI was never called
        for _ in range(20):
            msgs = self.call("GET", f"/api/conversations/{conv2}")[1]["conversation"]["messages"]
            if len(msgs) >= 2:
                break
            time.sleep(0.05)
        self.assertEqual(msgs[-1]["text"], "Cuisine allumée")
        self.assertEqual(msgs[-1]["steps"][0]["tool"], "ha_local_command")

    def test_local_commands_can_be_turned_off_and_skip_questions(self) -> None:
        conv_id = self.new_conversation()
        with mock.patch("bridge.api.conversations.try_local_command", return_value=self.LOCAL) as local:
            self.call("POST", f"/api/conversations/{conv_id}/send", {"prompt": "Pourquoi la PAC chauffe ?", "stream": False})
            local.assert_not_called()
            self.call("POST", "/api/settings", {"local_first": False})
            try:
                status, data, _ = self.call(
                    "POST", f"/api/conversations/{conv_id}/send", {"prompt": "Allume la cuisine", "stream": False}
                )
            finally:
                self.call("POST", "/api/settings", {"local_first": True})
            local.assert_not_called()
        self.assertEqual(data["message"]["text"], self.provider.reply)

    def test_send_photo_without_text(self) -> None:
        conv_id = self.new_conversation("Nouvelle discussion")
        self.provider.calls.clear()
        status, data, _ = self.call(
            "POST", f"/api/conversations/{conv_id}/send",
            {"prompt": "", "images": [PNG_DATA_URL], "stream": False},
        )
        self.assertEqual(status, 200, data)
        call = self.provider.calls[-1]
        self.assertEqual(call["prompt"], "Voici une photo.")
        self.assertEqual(len(call["images"]), 1)
        self.assertEqual(call["images"][0]["mime"], "image/png")
        user_msg = data["conversation"]["messages"][0]
        self.assertEqual(user_msg["text"], "")
        self.assertEqual(data["conversation"]["title"], "Photo")
        image_id = user_msg["images"][0]["id"]

        status, body, headers = self.call("GET", f"/api/conversations/{conv_id}/images/{image_id}")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "image/png")
        self.assertEqual(headers["content-length"], str(len(PNG_BYTES)))

        # Deleting the conversation removes its photos.
        self.call("DELETE", f"/api/conversations/{conv_id}")
        status, _, _ = self.call("GET", f"/api/conversations/{conv_id}/images/{image_id}")
        self.assertEqual(status, 404)

    def test_send_photo_streaming_passes_images_to_provider(self) -> None:
        conv_id = self.new_conversation()
        self.provider.calls.clear()
        status, _, _ = self.call(
            "POST", f"/api/conversations/{conv_id}/send", {"prompt": "C'est quoi ?", "images": [PNG_DATA_URL]}
        )
        self.assertEqual(status, 200)
        call = self.provider.calls[-1]
        self.assertEqual(call["prompt"], "C'est quoi ?")
        self.assertTrue(Path(call["images"][0]["path"]).is_file())

    def test_send_file_without_text_and_download_it(self) -> None:
        conv_id = self.new_conversation("Nouvelle discussion")
        self.provider.calls.clear()
        csv_data = "date;kwh\n2026-12-01;12,5\n2026-12-02;9,8\n".encode("utf-8")
        data_url = "data:text/csv;base64," + base64.b64encode(csv_data).decode()
        status, data, _ = self.call(
            "POST", f"/api/conversations/{conv_id}/send",
            {"prompt": "", "files": [{"name": "../conso décembre.csv", "data": data_url}], "stream": False},
        )
        self.assertEqual(status, 200, data)
        call = self.provider.calls[-1]
        self.assertEqual(call["prompt"], "Voici un fichier.")
        (sent,) = call["files"]
        self.assertEqual((sent["name"], sent["mime"], sent["size"]), ("conso décembre.csv", "text/csv", len(csv_data)))
        self.assertIn("2026-12-01;12,5", sent["text"])
        self.assertTrue(Path(sent["path"]).is_file())
        user_msg = data["conversation"]["messages"][0]
        self.assertEqual(user_msg["files"], [{"id": sent["id"], "name": "conso décembre.csv", "mime": "text/csv",
                                              "size": len(csv_data)}])
        self.assertEqual(data["conversation"]["title"], "conso décembre.csv")

        status, body, headers = self.call("GET", f"/api/conversations/{conv_id}/files/{sent['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/octet-stream")  # never rendered inline
        self.assertTrue(headers["content-disposition"].startswith("attachment;"))
        self.assertIn("filename*=UTF-8''conso%20d%C3%A9cembre.csv", headers["content-disposition"])

        # The next turn still sees the file's text in the history (API providers).
        self.provider.supports_history = True
        self.addCleanup(delattr, self.provider, "supports_history")
        self.provider.calls.clear()
        self.call("POST", f"/api/conversations/{conv_id}/send", {"prompt": "Total ?", "stream": False})
        history = self.provider.calls[-1]["history"]
        self.assertIn("2026-12-02;9,8", history[0]["files"][0]["text"])

        self.call("DELETE", f"/api/conversations/{conv_id}")
        status, _, _ = self.call("GET", f"/api/conversations/{conv_id}/files/{sent['id']}")
        self.assertEqual(status, 404)

    def test_send_rejects_invalid_files(self) -> None:
        conv_id = self.new_conversation()
        ok = {"name": "a.txt", "data": "data:text/plain;base64,aGVsbG8="}
        for files in ([{"name": "a.txt", "data": "pas une data url"}], [{"name": "vide.txt", "data": "data:text/plain;base64,"}],
                      [ok] * 5, "x", ["x"]):
            with self.subTest(files=str(files)[:40]):
                status, data, _ = self.call(
                    "POST", f"/api/conversations/{conv_id}/send", {"prompt": "?", "files": files, "stream": False}
                )
                self.assertEqual(status, 400)
                self.assertFalse(data["success"])

    def test_unknown_file(self) -> None:
        conv_id = self.new_conversation()
        for file_id in ("0" * 32, "..", "abc"):
            status, _, _ = self.call("GET", f"/api/conversations/{conv_id}/files/{file_id}")
            self.assertEqual(status, 404)

    def test_send_rejects_invalid_images(self) -> None:
        conv_id = self.new_conversation()
        for images in (["data:image/png;base64,aGVsbG8="], ["data:text/plain;base64,aGVsbG8="], [PNG_DATA_URL] * 5, "x"):
            with self.subTest(images=str(images)[:40]):
                status, data, _ = self.call(
                    "POST", f"/api/conversations/{conv_id}/send", {"prompt": "?", "images": images, "stream": False}
                )
                self.assertEqual(status, 400)
                self.assertFalse(data["success"])

    def test_unknown_image(self) -> None:
        conv_id = self.new_conversation()
        for image_id in ("0" * 32, "../../etc/passwd", "abc"):
            status, _, _ = self.call("GET", f"/api/conversations/{conv_id}/images/{image_id}")
            self.assertEqual(status, 404)

    def test_oversized_body_is_refused_unread(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        conn.putrequest("POST", "/api/conversations/x/send")
        conn.putheader("Content-Type", "application/json")
        from bridge.httpd.handler import MAX_BODY_BYTES
        conn.putheader("Content-Length", str(MAX_BODY_BYTES + 1))
        conn.endheaders()
        resp = conn.getresponse()
        self.assertEqual(resp.status, 413)
        self.assertFalse(json.loads(resp.read())["success"])
        conn.close()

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

    def test_house_notes_read_and_save(self) -> None:
        import os
        path = Path(self.tmp) / "notes" / "HA_NOTES.md"
        with mock.patch.dict(os.environ, {"CHASSITANT_NOTES_PATH": str(path)}):
            status, data, _ = self.call("GET", "/api/notes")
            self.assertEqual((status, data["notes"], data["max_chars"]), (200, "", 6000))
            status, data, _ = self.call("POST", "/api/notes", {"notes": "## PAC\r\n- Priorité ECS.\n\n"})
            self.assertEqual((status, data["notes"]), (200, "## PAC\n- Priorité ECS."))
            self.assertEqual(path.read_text(encoding="utf-8"), "## PAC\n- Priorité ECS.\n")
            self.assertEqual(self.call("GET", "/api/notes")[1]["notes"], "## PAC\n- Priorité ECS.")
            status, data, _ = self.call("POST", "/api/notes", {"notes": "x" * 6001})
            self.assertEqual(status, 400)
            self.assertIn("trop longues", data["error"])
            self.assertEqual(self.call("POST", "/api/notes", {})[0], 400)
            self.assertEqual(self.call("POST", "/api/notes", {"notes": "  "})[0], 200)
            self.assertFalse(path.exists())

    def test_docs_upload_list_delete(self) -> None:
        import base64
        import os
        folder = Path(self.tmp) / "docs"
        with mock.patch.dict(os.environ, {"CHASSITANT_DOCS_DIR": str(folder)}):
            self.assertEqual(self.call("GET", "/api/docs")[1]["documents"], [])
            data_url = "data:text/plain;base64," + base64.b64encode("Mode Éco : économie maximale.".encode()).decode()
            status, doc, _ = self.call("POST", "/api/docs", {"file": {"name": "notice.txt", "data": data_url},
                                                             "device": "PAC"})
            self.assertEqual((status, doc["title"], doc["device"], doc["pages"]), (200, "notice", "PAC", 1))
            self.assertEqual([d["id"] for d in self.call("GET", "/api/docs")[1]["documents"]], [doc["id"]])
            self.assertEqual(self.call("POST", "/api/docs", {})[0], 400)
            self.assertEqual(self.call("POST", "/api/docs", {"url": "http://127.0.0.1/x.pdf"})[0], 400)
            self.assertEqual(self.call("DELETE", f"/api/docs/{doc['id']}")[0], 200)
            self.assertEqual(self.call("DELETE", f"/api/docs/{doc['id']}")[0], 404)

    def test_chart_data(self) -> None:
        import os
        self.assertEqual(self.call("POST", "/api/chart-data", {})[0], 400)
        inline = {"series": [{"name": "A", "data": [["x", 1]]}]}
        status, data, _ = self.call("POST", "/api/chart-data", {"spec": inline})
        self.assertEqual((status, data["series"]), (200, inline["series"]))
        with mock.patch.dict(os.environ, {"SUPERVISOR_TOKEN": "", "HOMEASSISTANT_TOKEN": ""}):
            status, data, _ = self.call("POST", "/api/chart-data", {"spec": {"series": [{"entity_id": "sensor.t"}]}})
        self.assertEqual(status, 503)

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
        status, data, _ = self.call("GET", "/api/inventory")
        self.assertEqual(status, 200)
        self.assertEqual(data["counts"]["lights"], len(FAKE_INVENTORY["lights"]))
        status, data, _ = self.call("POST", "/api/inventory/scan", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["scanned_at"], FAKE_INVENTORY["scanned_at"])

    def test_auth_endpoints(self) -> None:
        status, data, _ = self.call("GET", "/api/auth/status")
        self.assertTrue(data["authenticated"])
        self.assertEqual(data["active_provider"], "fake")
        for path in ("/api/auth/check", "/api/auth/verify"):
            status, data, _ = self.call("POST", path, {})
            self.assertTrue(data["valid"])
        status, data, _ = self.call("POST", "/api/auth/api-key", {"api_key": ""})
        self.assertEqual(status, 400)
        factory = self.factory
        try:
            # agy: the key is agy's Gemini key.
            factory.get_active_provider_id.return_value = "agy"
            with mock.patch.object(AuthManager, "set_gemini_api_key") as setter:
                status, data, _ = self.call("POST", "/api/auth/api-key", {"api_key": "k-123"})
                self.assertEqual(status, 200)
                setter.assert_called_once_with("k-123")
            # API-key provider: stored in that provider's config, not as a Gemini key.
            factory.get_active_provider_id.return_value = "anthropic"
            with mock.patch.object(AuthManager, "set_gemini_api_key") as setter:
                status, data, _ = self.call("POST", "/api/auth/api-key", {"api_key": "sk-ant-x"})
                self.assertEqual(status, 200)
                setter.assert_not_called()
                factory.update_provider_config.assert_called_with("anthropic", {"api_key": "sk-ant-x"})
            # Provider without API key.
            factory.get_active_provider_id.return_value = "ollama"
            status, data, _ = self.call("POST", "/api/auth/api-key", {"api_key": "x"})
            self.assertEqual(status, 400)
        finally:
            factory.get_active_provider_id.return_value = self.provider.provider_id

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
