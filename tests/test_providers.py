"""Tests for the API-key providers (Claude, Gemini / OpenAI-compatible) and history.

Network calls go to small local fake servers: no real key is ever used. The
Claude tests drive the real ``anthropic`` SDK and are skipped when it is not
installed (it is installed in CI and in the add-on image).
"""

import base64
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
# House notes go to a throwaway file, never to the developer's addon/HA_NOTES.md.
os.environ["CHASSITANT_NOTES_PATH"] = os.path.join(tempfile.mkdtemp(), "HA_NOTES.md")
os.environ["CHASSITANT_DOCS_DIR"] = tempfile.mkdtemp()
from fakes import make_pdf  # noqa: E402

from bridge.auth_manager import AuthManager  # noqa: E402
from bridge.conversation_store import ConversationStore  # noqa: E402
from bridge.providers.common import conversation_history, history_to_messages  # noqa: E402
from bridge.providers.openai_compatible_provider import FINAL_ANSWER_NUDGE, OpenAICompatibleProvider  # noqa: E402
from bridge.turn_manager import TurnManager  # noqa: E402

try:
    import anthropic  # noqa: F401

    HAS_SDK = True
except ImportError:
    HAS_SDK = False


# --------------------------------------------------------------------------- #
# Fake HTTP backend
# --------------------------------------------------------------------------- #
class FakeBackend:
    """Records requests and answers with scripted responses, in order."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        self.responses: List[Callable[[BaseHTTPRequestHandler], None]] = []
        self.get_handler: Optional[Callable[[BaseHTTPRequestHandler], None]] = None
        backend = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                backend.requests.append({"method": "GET", "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}})
                if backend.get_handler:
                    backend.get_handler(self)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                if "multipart/form-data" in self.headers.get("Content-Type", ""):
                    body: Any = {"multipart": raw}  # Files API upload
                else:
                    body = json.loads(raw or b"{}")
                backend.requests.append({"method": "POST", "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                responder = backend.responses.pop(0)
                responder(self)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def send_sse(handler: BaseHTTPRequestHandler, events: List[Tuple[Optional[str], Dict[str, Any]]], done: bool = False) -> None:
    payload = ""
    for name, data in events:
        if name:
            payload += f"event: {name}\n"
        payload += f"data: {json.dumps(data)}\n\n"
    if done:
        payload += "data: [DONE]\n\n"
    raw = payload.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def send_json(handler: BaseHTTPRequestHandler, status: int, data: Dict[str, Any]) -> None:
    raw = json.dumps(data).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


# --------------------------------------------------------------------------- #
# History helpers
# --------------------------------------------------------------------------- #
class TestHistory(unittest.TestCase):
    def test_history_to_messages(self) -> None:
        history = [
            {"role": "assistant", "text": "🧹 [Synthèse...]"},  # leading assistant: dropped
            {"role": "user", "text": "Allume la cuisine"},
            {"role": "assistant", "text": "C'est fait."},
            {"role": "assistant", "text": "Autre chose ?"},  # merged with the previous one
            {"role": "user", "text": "   "},  # empty: dropped
            {"role": "system", "text": "ignored"},
        ]
        self.assertEqual(
            history_to_messages(history),
            [
                {"role": "user", "content": "Allume la cuisine"},
                {"role": "assistant", "content": "C'est fait.\n\nAutre chose ?"},
            ],
        )

    def test_history_ends_with_assistant_and_is_bounded(self) -> None:
        many = [{"role": "user" if i % 2 == 0 else "assistant", "text": f"m{i}"} for i in range(50)]
        msgs = history_to_messages(many)
        self.assertLessEqual(len(msgs), 20)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertEqual(msgs[-1]["role"], "assistant")  # the caller appends the new user prompt
        # Unanswered user message (previous turn failed): padded so roles alternate.
        msgs = history_to_messages([{"role": "user", "text": "a"}])
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])

    def test_conversation_history_excludes_current_prompt(self) -> None:
        conv = {"messages": [{"role": "user", "text": "Q1"}, {"role": "assistant", "text": "R1"}, {"role": "user", "text": "Q2"}]}
        self.assertEqual([m["text"] for m in conversation_history(conv, "Q2")], ["Q1", "R1"])
        self.assertEqual(conversation_history(None, "x"), [])


# --------------------------------------------------------------------------- #
# OpenAI-compatible provider (Gemini, Groq, custom...)
# --------------------------------------------------------------------------- #
def openai_text(text: str) -> Callable[[BaseHTTPRequestHandler], None]:
    return lambda h: send_sse(h, [(None, {"choices": [{"delta": {"content": text}}]}),
                                  (None, {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})], done=True)


def openai_tool_calls(calls: List[Tuple[str, str, Dict[str, Any]]]) -> Callable[[BaseHTTPRequestHandler], None]:
    deltas = [
        (None, {"choices": [{"delta": {"tool_calls": [
            {"index": i, "id": cid, "function": {"name": name, "arguments": json.dumps(args)}}
        ]}}]})
        for i, (cid, name, args) in enumerate(calls)
    ]
    return lambda h: send_sse(h, deltas, done=True)


class TestOpenAICompatibleProvider(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = FakeBackend()
        self.provider = OpenAICompatibleProvider(
            provider_id="custom", display_name="Test", description="", base_url=self.backend.url + "/v1",
            api_key="k", default_model="m1", live_models=True,
        )
        self.ctx = mock.patch("bridge.providers.common.get_ha_context_snippet", return_value="")
        self.ctx.start()

    def tearDown(self) -> None:
        self.ctx.stop()
        self.backend.close()

    def run_stream(self, **kwargs: Any) -> List[Dict[str, Any]]:
        return list(self.provider.process_stream(prompt="Et maintenant ?", **kwargs))

    def test_history_and_system_prompt_are_sent(self) -> None:
        self.backend.responses.append(openai_text("Réponse"))
        events = self.run_stream(pre_prompt="Sois bref.", history=[
            {"role": "user", "text": "Allume la cuisine"}, {"role": "assistant", "text": "C'est fait."},
        ])
        body = self.backend.requests[0]["body"]
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user", "assistant", "user"])
        self.assertTrue(body["messages"][0]["content"].startswith("Sois bref."))
        self.assertEqual(body["messages"][-1]["content"], "Et maintenant ?")
        self.assertEqual(body["model"], "m1")
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["response"], "Réponse")

    def test_images_are_sent_as_content_parts(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        try:
            img = tmp / "a.png"
            img.write_bytes(PNG_BYTES)
            self.backend.responses.append(openai_text("Une prise."))
            self.run_stream(images=[{"path": str(img), "mime": "image/png"}])
            content = self.backend.requests[0]["body"]["messages"][-1]["content"]
            self.assertEqual(content[0], {"type": "text", "text": "Et maintenant ?"})
            self.assertEqual(content[1]["type"], "image_url")
            self.assertEqual(content[1]["image_url"]["url"], PNG_DATA_URL)

            # A model without vision: the error says so.
            self.backend.responses.append(lambda h: send_json(h, 400, {"error": "image input not supported"}))
            events = self.run_stream(images=[{"path": str(img), "mime": "image/png"}])
            self.assertEqual(events[-1]["type"], "error")
            self.assertIn("vision", events[-1]["error"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_files_are_sent_as_text(self) -> None:
        self.backend.responses.append(openai_text("12,5 kWh."))
        files = [{"id": "f1", "name": "conso.csv", "mime": "text/csv", "size": 30, "kind": "CSV",
                  "text": "date;kWh\n01/12;12,5", "truncated": False}]
        self.run_stream(files=files)
        content = self.backend.requests[0]["body"]["messages"][-1]["content"]
        self.assertTrue(content.startswith("Et maintenant ?\n\n[Fichier joint : conso.csv (CSV, 30 o)]"))
        self.assertIn("01/12;12,5", content)

    def test_parallel_tool_calls_build_a_valid_history(self) -> None:
        """Regression: the assistant message used to be appended once per tool call."""
        self.backend.responses += [
            openai_tool_calls([("c1", "ha_get_state", {"entity_id": "light.a"}),
                               ("c2", "ha_get_state", {"entity_id": "light.b"})]),
            openai_text("Les deux sont allumées."),
        ]
        with mock.patch("bridge.providers.openai_compatible_provider.execute_ha_tool", return_value={"state": "on"}) as tool:
            events = self.run_stream()
        self.assertEqual(tool.call_count, 2)
        second = self.backend.requests[1]["body"]["messages"]
        roles = [m["role"] for m in second]
        self.assertEqual(roles, ["system", "user", "assistant", "tool", "tool"])
        self.assertEqual([c["id"] for c in second[2]["tool_calls"]], ["c1", "c2"])
        self.assertEqual([m["tool_call_id"] for m in second[3:]], ["c1", "c2"])
        self.assertEqual([e["type"] for e in events if e["type"].startswith("tool")], ["tool_start", "tool_end"] * 2)

    def test_web_tools_are_offered_and_run(self) -> None:
        self.backend.responses += [
            openai_tool_calls([("c1", "web_search", {"query": "prix fioul"})]),
            openai_text("Environ 1,10 €/L."),
        ]
        with mock.patch("bridge.providers.web_tools.web_search", return_value={"results": []}) as search:
            events = self.run_stream()
        search.assert_called_once_with("prix fioul")
        names = [t["function"]["name"] for t in self.backend.requests[0]["body"]["tools"]]
        self.assertEqual(names, ["ha_get_state", "ha_call_service", "ha_search", "ha_get_history", "ha_get_statistics", "ha_notes_update",
                                 "docs_search", "docs_read", "docs_save",
                                 "web_search", "web_fetch"])
        self.assertEqual(events[-1]["response"], "Environ 1,10 €/L.")

    def test_live_model_list_for_gemini(self) -> None:
        self.provider._provider_id = "gemini"
        self.backend.get_handler = lambda h: send_json(h, 200, {"data": [
            {"id": "models/gemini-x-pro"}, {"id": "models/text-embedding-004"}, {"id": "gemini-x-flash"},
            {"id": "models/gemini-3.8-live"}, {"id": "models/gemini-2.5-flash-preview-tts"},
            {"id": "models/gemini-2.5-flash-native-audio-dialog"}, {"id": "models/gemini-2.5-flash-image"},
            {"id": "models/gemini-embedding-001"},
        ]})
        ids = [m["id"] for m in self.provider.list_models()]
        self.assertEqual(ids, ["gemini-x-flash", "gemini-x-pro"])
        self.assertEqual(self.backend.requests[0]["headers"].get("authorization"), "Bearer k")
        self.provider.list_models()  # cached: no second request
        self.assertEqual(len(self.backend.requests), 1)

    def test_gemini_parallel_tool_calls_with_same_index(self) -> None:
        """Gemini sends each call whole with index 0: they must not be concatenated."""
        sig = {"google": {"thought_signature": "sig1"}}
        self.backend.responses += [
            lambda h: send_sse(h, [
                (None, {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "g1", "extra_content": sig, "function": {
                    "name": "ha_get_state", "arguments": json.dumps({"entity_id": "light.a"})}}]}}]}),
                (None, {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "g2", "function": {
                    "name": "ha_get_state", "arguments": json.dumps({"entity_id": "light.b"})}}]}}]}),
                (None, {"choices": [{"delta": {"tool_calls": [{"function": {
                    "name": "ha_get_state", "arguments": json.dumps({"entity_id": "light.c"})}}]}}]}),
            ], done=True),
            openai_text("OK"),
        ]
        with mock.patch("bridge.providers.openai_compatible_provider.execute_ha_tool", return_value={"state": "on"}) as tool:
            self.run_stream()
        self.assertEqual(tool.call_count, 3)
        calls = self.backend.requests[1]["body"]["messages"][2]["tool_calls"]
        self.assertEqual([c["function"]["name"] for c in calls], ["ha_get_state"] * 3)
        self.assertEqual(len({c["id"] for c in calls}), 3)
        self.assertEqual(calls[0]["extra_content"], sig)
        self.assertEqual(json.loads(calls[2]["function"]["arguments"]), {"entity_id": "light.c"})

    def test_tool_round_limit_ends_with_a_forced_answer(self) -> None:
        """Regression: after the last tool round the turn ended with no text at all."""
        p = "bridge.providers.openai_compatible_provider"
        self.backend.responses += [openai_tool_calls([("c1", "ha_search", {"query": "x"})])] * 10 + [openai_text("Voilà.")]
        with mock.patch(p + ".execute_ha_tool", return_value={}):
            events = self.run_stream()
        last = self.backend.requests[-1]["body"]
        self.assertEqual(len(self.backend.requests), 11)
        self.assertEqual(last["tool_choice"], "none")
        self.assertEqual(last["messages"][-1], {"role": "user", "content": FINAL_ANSWER_NUDGE})
        self.assertEqual(events[-1]["response"], "Voilà.")

    def test_empty_answer_after_tools_asks_once_more(self) -> None:
        self.backend.responses += [
            openai_tool_calls([("c1", "ha_get_state", {"entity_id": "light.a"})]),
            openai_text(""),
            openai_text("La lumière est allumée."),
        ]
        with mock.patch("bridge.providers.openai_compatible_provider.execute_ha_tool", return_value={"state": "on"}):
            events = self.run_stream()
        self.assertEqual(len(self.backend.requests), 3)
        self.assertEqual(self.backend.requests[2]["body"]["tool_choice"], "none")
        self.assertEqual(events[-1]["response"], "La lumière est allumée.")

    def test_gemini_live_model_falls_back_to_chat_model(self) -> None:
        self.provider._provider_id = "gemini"
        self.provider.default_model = "gemini-2.5-flash"
        self.backend.responses.append(openai_text("ok"))
        self.run_stream(model="gemini-3.8-live")
        self.assertEqual(self.backend.requests[0]["body"]["model"], "gemini-2.5-flash")

    def test_keyless_custom_endpoint_is_configured(self) -> None:
        p = OpenAICompatibleProvider("custom", "Local", "", base_url="http://localhost:1234/v1", key_required=False)
        self.assertTrue(p.is_configured())
        self.assertFalse(OpenAICompatibleProvider("custom", "x", "", base_url="", key_required=False).is_configured())


# --------------------------------------------------------------------------- #
# Claude provider (real SDK against a fake Messages API)
# --------------------------------------------------------------------------- #
def claude_message(blocks: List[Dict[str, Any]], stop_reason: str, model: str = "claude-opus-5-5",
                   container: Optional[str] = None) -> Callable[[BaseHTTPRequestHandler], None]:
    """Stream a Messages API response made of text and tool_use blocks."""
    events: List[Tuple[Optional[str], Dict[str, Any]]] = [("message_start", {
        "type": "message_start",
        "message": {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
                    "stop_reason": None, "stop_sequence": None,
                    "usage": {"input_tokens": 100, "output_tokens": 1, "cache_read_input_tokens": 50, "cache_creation_input_tokens": 0}},
    })]
    for i, block in enumerate(blocks):
        if block["type"] == "text":
            events.append(("content_block_start", {"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}}))
            for piece in (block["text"][: len(block["text"]) // 2], block["text"][len(block["text"]) // 2:]):
                events.append(("content_block_delta", {"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": piece}}))
        elif block["type"].endswith("_tool_result"):
            events.append(("content_block_start", {"type": "content_block_start", "index": i, "content_block": block}))
        else:
            events.append(("content_block_start", {"type": "content_block_start", "index": i, "content_block": {
                "type": block["type"], "id": block["id"], "name": block["name"], "input": {}}}))
            events.append(("content_block_delta", {"type": "content_block_delta", "index": i, "delta": {
                "type": "input_json_delta", "partial_json": block["raw_input"]}}))
        events.append(("content_block_stop", {"type": "content_block_stop", "index": i}))
    delta: Dict[str, Any] = {"stop_reason": stop_reason, "stop_sequence": None}
    if container:
        delta["container"] = {"id": container, "expires_at": "2026-12-05T12:00:00Z"}
    events.append(("message_delta", {"type": "message_delta", "delta": delta, "usage": {"output_tokens": 20}}))
    events.append(("message_stop", {"type": "message_stop"}))
    return lambda h: send_sse(h, events)


@unittest.skipUnless(HAS_SDK, "anthropic SDK not installed")
class TestAnthropicProvider(unittest.TestCase):
    def setUp(self) -> None:
        import anthropic

        from bridge.providers.anthropic_provider import AnthropicProvider

        self.backend = FakeBackend()
        factory = lambda key: anthropic.Anthropic(api_key=key, base_url=self.backend.url, max_retries=0)  # noqa: E731
        self.provider = AnthropicProvider(api_key="sk-ant-test", client_factory=factory)
        self.ctx = mock.patch("bridge.providers.common.get_ha_context_snippet", return_value="")
        self.ctx.start()

    def tearDown(self) -> None:
        self.ctx.stop()
        self.backend.close()

    def run_stream(self, **kwargs: Any) -> List[Dict[str, Any]]:
        kwargs.setdefault("prompt", "Allume la cuisine")
        return list(self.provider.process_stream(**kwargs))

    def test_text_answer_request_shape(self) -> None:
        self.backend.responses.append(claude_message([{"type": "text", "text": "Bonjour !"}], "end_turn"))
        events = self.run_stream(effort="high", pre_prompt="Sois bref.", history=[
            {"role": "user", "text": "Salut"}, {"role": "assistant", "text": "Bonjour."},
        ])
        req = self.backend.requests[0]
        body = req["body"]
        self.assertTrue(req["path"].startswith("/v1/messages"))
        # SDK 2.x sends the key as a bearer token, older releases as x-api-key.
        sent_key = req["headers"].get("x-api-key") or req["headers"].get("authorization", "").removeprefix("Bearer ")
        self.assertEqual(sent_key, "sk-ant-test")
        self.assertIn("server-side-fallback-2026-07-01", req["headers"].get("anthropic-beta", ""))
        self.assertEqual(body["model"], "claude-opus-5-5")
        self.assertEqual(body["fallbacks"], "default")
        self.assertEqual(body["output_config"], {"effort": "high"})
        self.assertEqual(body["cache_control"], {"type": "ephemeral"})
        self.assertTrue(body["system"].startswith("Sois bref."))
        self.assertEqual([t["name"] for t in body["tools"]],
                         ["ha_get_state", "ha_call_service", "ha_search", "ha_get_history", "ha_get_statistics", "ha_notes_update",
                                 "docs_search", "docs_read", "docs_save",
                          "web_search", "web_fetch", "code_execution"])
        self.assertTrue(all(t["eager_input_streaming"] for t in body["tools"][:9]))
        self.assertEqual([t["type"] for t in body["tools"][9:]],
                         ["web_search_20260209", "web_fetch_20260209", "code_execution_20260521"])
        self.assertIn("code_execution", body["system"])
        self.assertNotIn("container", body)  # no sandbox yet in a new conversation
        self.assertTrue(all("eager_input_streaming" not in t for t in body["tools"][9:]))
        self.assertNotIn("thinking", body)  # adaptive by default on current models
        self.assertNotIn("temperature", body)
        self.assertEqual([m["role"] for m in body["messages"]], ["user", "assistant", "user"])

        self.assertEqual("".join(e["delta"] for e in events if e["type"] == "text_delta"), "Bonjour !")
        done = events[-1]
        self.assertEqual(done["type"], "done")
        self.assertEqual(done["response"], "Bonjour !")
        self.assertEqual(done["usage"]["input_tokens"], 150)  # uncached + cache read
        self.assertEqual(done["usage"]["output_tokens"], 20)
        self.assertEqual(done["usage"]["cache_read_input_tokens"], 50)

    def test_images_come_before_the_text(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        try:
            img = tmp / "a.png"
            img.write_bytes(PNG_BYTES)
            self.backend.responses.append(claude_message([{"type": "text", "text": "Une prise."}], "end_turn"))
            self.run_stream(prompt="C'est quoi ?", images=[{"path": str(img), "mime": "image/png"}])
            content = self.backend.requests[0]["body"]["messages"][-1]["content"]
            self.assertEqual(content[0]["type"], "image")
            self.assertEqual(content[0]["source"], {
                "type": "base64", "media_type": "image/png", "data": base64.b64encode(PNG_BYTES).decode(),
            })
            self.assertEqual(content[1], {"type": "text", "text": "C'est quoi ?"})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_haiku_has_no_fallback(self) -> None:
        self.backend.responses.append(claude_message([{"type": "text", "text": "ok"}], "end_turn", "claude-haiku-5-5"))
        self.run_stream(model="claude-haiku-5-5", effort="nonsense")
        req = self.backend.requests[0]
        self.assertEqual(req["body"]["model"], "claude-haiku-5-5")
        self.assertNotIn("fallbacks", req["body"])
        self.assertNotIn("output_config", req["body"])  # unknown effort is not forwarded
        self.assertNotIn("server-side-fallback", req["headers"].get("anthropic-beta", ""))
        self.assertEqual([t.get("type") for t in req["body"]["tools"][9:]],
                         ["web_search_20250305", "web_fetch_20250910", "code_execution_20260521"])

    def test_tool_loop(self) -> None:
        self.backend.responses += [
            claude_message([{"type": "text", "text": "Je regarde."},
                            {"type": "tool_use", "id": "toolu_1", "name": "ha_get_state", "raw_input": '{"entity_id": "light.cuisine"}'}],
                           "tool_use"),
            claude_message([{"type": "text", "text": " Elle est allumée."}], "end_turn"),
        ]
        with mock.patch("bridge.providers.anthropic_provider.execute_ha_tool", return_value={"state": "on"}) as tool:
            events = self.run_stream()
        tool.assert_called_once_with("ha_get_state", {"entity_id": "light.cuisine"})
        second = self.backend.requests[1]["body"]["messages"]
        self.assertEqual([m["role"] for m in second], ["user", "assistant", "user"])
        self.assertEqual([b["type"] for b in second[1]["content"]], ["text", "tool_use"])
        result = second[2]["content"][0]
        self.assertEqual((result["type"], result["tool_use_id"]), ("tool_result", "toolu_1"))
        self.assertEqual(json.loads(result["content"]), {"state": "on"})
        types = [e["type"] for e in events]
        self.assertLess(types.index("tool_start"), types.index("tool_end"))
        self.assertEqual(events[-1]["response"], "Je regarde. Elle est allumée.")
        self.assertEqual(events[-1]["usage"]["output_tokens"], 40)  # summed over both rounds

    def test_web_search_pause_turn_is_resumed(self) -> None:
        search = {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "raw_input": '{"query": "météo Paris"}'}
        result = {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": [
            {"type": "web_search_result", "title": "Météo Paris", "url": "https://meteo.example/paris",
             "encrypted_content": "x", "page_age": None}]}
        self.backend.responses += [
            claude_message([search, result], "pause_turn"),
            claude_message([{"type": "text", "text": "Il pleuvra."}], "end_turn"),
        ]
        with mock.patch("bridge.providers.anthropic_provider.execute_ha_tool") as tool:
            events = self.run_stream(prompt="Quel temps demain ?")
        tool.assert_not_called()  # server-side tool: nothing runs in the add-on
        second = self.backend.requests[1]["body"]["messages"]
        self.assertEqual([m["role"] for m in second], ["user", "assistant"])  # no extra "continue" message
        self.assertEqual([b["type"] for b in second[1]["content"]], ["server_tool_use", "web_search_tool_result"])
        start = next(e for e in events if e["type"] == "tool_start")
        end = next(e for e in events if e["type"] == "tool_end")
        self.assertEqual((start["tool"], start["parameters"]), ("web_search", {"query": "météo Paris"}))
        self.assertEqual(json.loads(end["output"]), [{"title": "Météo Paris", "url": "https://meteo.example/paris"}])
        self.assertEqual(events[-1]["response"], "Il pleuvra.")

    def test_code_execution_is_shown_and_its_container_reused(self) -> None:
        run = {"type": "server_tool_use", "id": "srvtoolu_1", "name": "bash_code_execution",
               "raw_input": '{"command": "python3 -c \'print(12*0.2516)\'"}'}
        result = {"type": "bash_code_execution_tool_result", "tool_use_id": "srvtoolu_1", "content": {
            "type": "bash_code_execution_result", "stdout": "3.0192\n", "stderr": "", "return_code": 0, "content": []}}
        self.backend.responses += [
            claude_message([run, result, {"type": "text", "text": "Environ 3,02 €."}], "end_turn", container="container_1"),
            claude_message([{"type": "text", "text": "Toujours là."}], "end_turn", container="container_1"),
        ]
        with mock.patch("bridge.providers.anthropic_provider.execute_ha_tool") as tool:
            events = self.run_stream(prompt="Combien coûtent 12 kWh ?", conversation_id="conv-1")
        tool.assert_not_called()  # runs in Anthropic's sandbox, not in the add-on
        start = next(e for e in events if e["type"] == "tool_start")
        end = next(e for e in events if e["type"] == "tool_end")
        self.assertEqual(start["tool"], "bash_code_execution")
        self.assertEqual(json.loads(end["output"]), {"return_code": 0, "stdout": "3.0192\n", "stderr": ""})
        self.assertEqual(events[-1]["response"], "Environ 3,02 €.")
        # The next turn of the same conversation goes back to the same sandbox.
        self.run_stream(prompt="Et le fichier ?", conversation_id="conv-1")
        self.assertEqual(self.backend.requests[1]["body"]["container"], "container_1")

    def test_expired_container_starts_a_new_one(self) -> None:
        self.provider._remember_container("conv-1", "container_old")
        self.backend.responses += [
            lambda h: send_json(h, 400, {"type": "error", "error": {
                "type": "invalid_request_error", "message": "container container_old has expired"}}),
            claude_message([{"type": "text", "text": "ok"}], "end_turn"),
        ]
        events = self.run_stream(conversation_id="conv-1")
        self.assertEqual(self.backend.requests[0]["body"]["container"], "container_old")
        self.assertNotIn("container", self.backend.requests[1]["body"])
        self.assertEqual(events[-1]["response"], "ok")

    def _attached_files(self) -> List[Dict[str, Any]]:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "notice.pdf").write_bytes(make_pdf("Mode ECO"))
        (tmp / "conso.csv").write_text("date;kWh\n01/12;12,5")
        return [
            {"id": "p1", "name": "notice.pdf", "mime": "application/pdf", "size": (tmp / "notice.pdf").stat().st_size,
             "kind": "PDF", "text": "Mode ECO", "truncated": False, "path": str(tmp / "notice.pdf")},
            {"id": "c1", "name": "conso.csv", "mime": "text/csv", "size": 20, "kind": "CSV",
             "text": "date;kWh\n01/12;12,5", "truncated": False, "path": str(tmp / "conso.csv")},
        ]

    @staticmethod
    def _uploaded(file_id: str) -> Callable[[BaseHTTPRequestHandler], None]:
        return lambda h: send_json(h, 200, {
            "id": file_id, "type": "file", "filename": "x", "mime_type": "text/plain", "size_bytes": 1,
            "created_at": "2026-12-05T10:00:00Z", "downloadable": False,
        })

    def test_files_go_to_claude_and_its_sandbox(self) -> None:
        files = self._attached_files()
        self.backend.responses += [
            self._uploaded("file_pdf"), self._uploaded("file_csv"),
            claude_message([{"type": "text", "text": "Résumé."}], "end_turn"),
        ]
        events = self.run_stream(prompt="Résume", files=files)
        uploads = [r for r in self.backend.requests if r["path"].startswith("/v1/files")]
        self.assertEqual(len(uploads), 2)
        self.assertIn(b'filename="conso.csv"', uploads[1]["body"]["multipart"])
        self.assertIn(b"date;kWh", uploads[1]["body"]["multipart"])
        content = self.backend.requests[2]["body"]["messages"][-1]["content"]
        self.assertEqual([b["type"] for b in content], ["document", "container_upload", "container_upload", "text"])
        self.assertEqual([b.get("file_id") for b in content[1:3]], ["file_pdf", "file_csv"])
        self.assertIn("01/12;12,5", content[-1]["text"])
        self.assertEqual(events[-1]["response"], "Résumé.")

        # Same files on a later request: not uploaded again.
        self.backend.responses.append(claude_message([{"type": "text", "text": "ok"}], "end_turn"))
        self.run_stream(prompt="Encore", files=files)
        self.assertEqual(len([r for r in self.backend.requests if r["path"].startswith("/v1/files")]), 2)

    def test_refused_files_fall_back_to_text(self) -> None:
        files = self._attached_files()
        self.backend.responses += [
            lambda h: send_json(h, 500, {"type": "error", "error": {"type": "api_error", "message": "down"}}),
            lambda h: send_json(h, 500, {"type": "error", "error": {"type": "api_error", "message": "down"}}),
            lambda h: send_json(h, 400, {"type": "error", "error": {
                "type": "invalid_request_error", "message": "Invalid file type for container_upload"}}),
            claude_message([{"type": "text", "text": "Lu."}], "end_turn"),
        ]
        events = self.run_stream(prompt="Résume", files=files)
        # Uploads failed: no sandbox copy, but the PDF is still read natively.
        first = self.backend.requests[2]["body"]["messages"][-1]["content"]
        self.assertEqual([b["type"] for b in first], ["document", "text"])
        # Refused: everything as text.
        retry = self.backend.requests[3]["body"]["messages"][-1]["content"]
        self.assertEqual([b["type"] for b in retry], ["text"])
        self.assertIn("Mode ECO", retry[0]["text"])
        self.assertEqual(events[-1]["response"], "Lu.")

    def test_invalid_tool_input_is_not_executed(self) -> None:
        self.backend.responses += [
            claude_message([{"type": "tool_use", "id": "toolu_1", "name": "ha_get_state", "raw_input": '{"entity_id": 42}'}], "tool_use"),
            claude_message([{"type": "text", "text": "Désolé."}], "end_turn"),
        ]
        with mock.patch("bridge.providers.anthropic_provider.execute_ha_tool") as tool:
            self.run_stream()
        tool.assert_not_called()
        result = self.backend.requests[1]["body"]["messages"][2]["content"][0]
        self.assertTrue(result["is_error"])

    def test_refusal_and_auth_error(self) -> None:
        self.backend.responses.append(claude_message([], "refusal"))
        events = self.run_stream()
        self.assertIn("refusé", events[-1]["response"])

        self.backend.responses.append(lambda h: send_json(h, 401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}))
        events = self.run_stream()
        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("invalide", events[-1]["error"])

    def test_cancel(self) -> None:
        self.backend.responses.append(claude_message([{"type": "text", "text": "Long texte"}], "end_turn"))
        cancel = threading.Event()
        cancel.set()
        events = self.run_stream(cancel_event=cancel)
        self.assertEqual(events[-1]["type"], "cancelled")
        self.assertEqual(self.backend.requests, [])  # cancelled before any call

    def test_check_auth_is_cached(self) -> None:
        self.backend.get_handler = lambda h: send_json(h, 200, {"data": [], "has_more": False, "first_id": None, "last_id": None})
        self.assertEqual(self.provider.check_auth(), (True, "Clé API Anthropic valide."))
        self.provider.check_auth()
        self.assertEqual(len(self.backend.requests), 1)


class TestAnthropicProviderWithoutKey(unittest.TestCase):
    def test_not_configured(self) -> None:
        from bridge.providers.anthropic_provider import AnthropicProvider

        p = AnthropicProvider(api_key="")
        self.assertFalse(p.is_configured())
        self.assertFalse(p.check_auth()[0])
        events = list(p.process_stream(prompt="x"))
        self.assertEqual(events[-1]["type"], "error")
        self.assertEqual([m["id"] for m in p.list_models()], ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"])


# --------------------------------------------------------------------------- #
# Factory & turn manager integration
# --------------------------------------------------------------------------- #
class TestFactory(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.options: Dict[str, Any] = {}
        self.patch = mock.patch.object(AuthManager, "_read_addon_options", side_effect=lambda: self.options)
        self.patch.start()
        self.auth = AuthManager(config_dir=self.tmp)

    def tearDown(self) -> None:
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def factory(self) -> Any:
        from bridge.providers.factory import ProviderFactory

        agy = mock.Mock()
        agy.list_models.return_value = []
        agy.check_auth.return_value = (False, "non connecté")
        agy.is_installed.return_value = False
        return ProviderFactory(self.auth, agy)

    def test_new_providers_and_key_precedence(self) -> None:
        self.options = {"anthropic_api_key": "from-options", "provider": "anthropic"}
        f = self.factory()
        self.assertEqual(f.get_active_provider_id(), "anthropic")
        self.assertEqual(f.get_provider("anthropic").api_key, "from-options")
        f.update_provider_config("anthropic", {"api_key": "from-ui", "model": "claude-haiku-5-5"})
        self.assertEqual(f.get_provider("anthropic").api_key, "from-ui")  # UI wins over add-on option
        self.assertEqual(f.get_provider("anthropic").default_model, "claude-haiku-5-5")
        ids = [p["id"] for p in f.list_providers()]
        for pid in ("anthropic", "gemini", "custom"):
            self.assertIn(pid, ids)
        self.assertNotIn("from-ui", json.dumps(f.list_providers()))  # key never exposed

    def test_custom_and_gemini_config(self) -> None:
        f = self.factory()
        f.update_provider_config("custom", {"url": "http://lmstudio:1234/v1/", "model": "qwen", "api_key": ""})
        custom = f.get_provider("custom")
        self.assertEqual((custom.base_url, custom.default_model), ("http://lmstudio:1234/v1", "qwen"))
        self.assertTrue(custom.is_configured())
        gemini = f.get_provider("gemini")
        self.assertTrue(gemini.base_url.startswith("https://generativelanguage.googleapis.com/"))
        self.assertFalse(gemini.is_configured())
        f.update_provider_config("gemini", {"api_key": "AIza-test"})
        self.assertTrue(f.get_provider("gemini").is_configured())


class HistoryRecordingProvider:
    provider_id = "rec"
    display_name = "Recorder"
    supports_history = True

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def process_stream(self, prompt: str, **kwargs: Any):
        self.calls.append({"prompt": prompt, **kwargs})
        yield {"type": "text_delta", "delta": "ok"}
        yield {"type": "done", "response": "ok", "usage": {}}


class TestTurnManagerHistory(unittest.TestCase):
    def test_history_passed_and_pre_prompt_not_inlined(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        try:
            store = ConversationStore(data_dir=tmp)
            conv = store.create_conversation(title="t")
            store.add_message(conv["id"], "user", "Q1")
            store.add_message(conv["id"], "assistant", "R1")
            store.add_message(conv["id"], "user", "Q2")
            provider = HistoryRecordingProvider()
            turn = TurnManager().start_turn(conv["id"], "Q2", agy_client=None, conv_store=store,
                                            pre_prompt="Sois bref.", provider=provider)
            for _ in range(100):
                if turn.status != "running":
                    break
                time.sleep(0.02)
            call = provider.calls[0]
            self.assertEqual(call["prompt"], "Q2")  # no inline "[Consignes système...]"
            self.assertEqual([m["text"] for m in call["history"]], ["Q1", "R1"])
            self.assertEqual(call["pre_prompt"], "Sois bref.")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestHaSearch(unittest.TestCase):
    def test_matching_ignores_accents_case_and_word_order(self) -> None:
        from bridge.providers.ha_tools import entity_matches
        eid, name = "climate.thermostat_bibliotheque", "Thermostat Bibliothèque"
        self.assertTrue(entity_matches("bibliothèque", eid, name))
        self.assertTrue(entity_matches("Bibliotheque thermostat", eid, name))
        self.assertTrue(entity_matches("thermostat_bibliotheque", eid, name))
        self.assertFalse(entity_matches("salon thermostat", eid, name))

    def test_search_reports_totals_and_hints(self) -> None:
        from bridge.providers import ha_tools
        states = [{"entity_id": f"sensor.t{i}", "state": "20", "attributes": {"friendly_name": f"Température {i}"}}
                  for i in range(40)]

        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with mock.patch.object(ha_tools, "get_token", return_value="t"), \
             mock.patch.object(ha_tools.urllib.request, "urlopen", side_effect=lambda *a, **k: Resp(json.dumps(states).encode())):
            many = ha_tools.execute_ha_tool("ha_search", {"query": "temperature"})
            none = ha_tools.execute_ha_tool("ha_search", {"domain": "light"})
        self.assertEqual((many["count"], len(many["entities"])), (40, 30))
        self.assertIn("note", many)
        self.assertEqual(none["count"], 0)
        self.assertIn("note", none)


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()


class TestAttachments(unittest.TestCase):
    def setUp(self) -> None:
        from bridge.attachments import AttachmentStore

        self.tmp = Path(tempfile.mkdtemp())
        self.store = AttachmentStore(self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_save_resolve_find_delete(self) -> None:
        refs = self.store.save_images("conv-1", [PNG_DATA_URL])
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0]["mime"], "image/png")
        images = self.store.resolve("conv-1", refs)
        self.assertEqual(Path(images[0]["path"]).read_bytes(), PNG_BYTES)
        self.assertEqual(self.store.find("conv-1", refs[0]["id"])["mime"], "image/png")
        self.assertIsNone(self.store.find("conv-2", refs[0]["id"]))
        self.store.delete_conversation("conv-1")
        self.assertEqual(self.store.resolve("conv-1", refs), [])

    def test_validation(self) -> None:
        from bridge.attachments import AttachmentError

        bad = [
            ["data:image/png;base64,aGVsbG8="],             # not a PNG
            ["data:image/svg+xml;base64,PHN2Zz4="],         # SVG refused (scripts)
            ["data:image/png;base64,@@@"],                  # bad base64
            ["https://example.com/a.png"],                  # not a data URL
            [PNG_DATA_URL] * 5,                             # too many
            PNG_DATA_URL,                                   # not a list
        ]
        for images in bad:
            with self.subTest(images=str(images)[:40]):
                with self.assertRaises(AttachmentError):
                    self.store.save_images("conv-1", images)
        self.assertFalse((self.tmp / "attachments" / "conv-1").exists())  # nothing written
        self.assertEqual(self.store.save_images("conv-1", None), [])
        jpg = "data:image/jpg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0rest").decode()
        self.assertEqual(self.store.save_images("conv-1", [jpg])[0]["mime"], "image/jpeg")

    def test_path_traversal_is_neutralized(self) -> None:
        refs = self.store.save_images("../evil", [PNG_DATA_URL])
        self.assertTrue((self.tmp / "attachments" / "evil" / f"{refs[0]['id']}.png").is_file())
        self.assertIsNone(self.store.path_for("conv", {"id": "../x", "mime": "image/png"}))

    def test_history_shows_a_note_instead_of_old_photos(self) -> None:
        msgs = history_to_messages([
            {"role": "user", "text": "", "images": [{"id": "a", "mime": "image/png"}]},
            {"role": "assistant", "text": "Une prise."},
            {"role": "user", "text": "Et ça ?", "images": [{"id": "b", "mime": "image/png"}]},
            {"role": "assistant", "text": "Un relais."},
        ])
        self.assertEqual(msgs[0], {"role": "user", "content": "[photo jointe]"})
        self.assertEqual(msgs[2]["content"], "Et ça ?\n[photo jointe]")

    def test_photo_without_text_is_not_repeated_in_history(self) -> None:
        conv = {"messages": [
            {"role": "user", "text": "Q1"}, {"role": "assistant", "text": "R1"},
            {"role": "user", "text": "", "images": [{"id": "a", "mime": "image/png"}]},
        ]}
        self.assertEqual([m["text"] for m in conversation_history(conv, "Voici une photo.")], ["Q1", "R1"])

    def test_agy_gets_file_mentions_and_workspace_dir(self) -> None:
        from bridge.providers.agy_provider import AgyProvider

        client = mock.Mock()
        client.process_stream.return_value = iter([])
        images = [{"path": "/data/attachments/c/abc.jpg", "mime": "image/jpeg"}]
        AgyProvider(client).process_stream(prompt="C'est quoi ?", images=images)
        kwargs = client.process_stream.call_args.kwargs
        self.assertIn("@/data/attachments/c/abc.jpg", kwargs["prompt"])
        self.assertTrue(kwargs["prompt"].startswith("C'est quoi ?"))
        self.assertEqual(kwargs["add_dirs"], ["/data/attachments/c"])

        AgyProvider(client).process_stream(prompt="Salut")
        self.assertNotIn("add_dirs", client.process_stream.call_args.kwargs)

    def test_agy_client_adds_workspace_dirs(self) -> None:
        from bridge.agy_client import AgyClient

        client = AgyClient(binary_path="/bin/agy")
        with mock.patch.object(client, "is_installed", return_value=True), \
                mock.patch("bridge.agy_client.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0, stdout='{"status": "SUCCESS", "response": "ok"}', stderr="")
            client.process(prompt="p", add_dirs=["/data/attachments/c"])
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--add-dir") + 1], "/data/attachments/c")

    def test_codex_image_flag(self) -> None:
        from bridge.providers.codex_provider import CodexProvider

        codex = CodexProvider(binary_path="/bin/codex")
        codex._cached_flags = []
        images = [{"path": "/d/a.jpg", "mime": "image/jpeg"}, {"path": "/d/b.png", "mime": "image/png"}]
        codex._supports_image_flag = True
        cmd = codex.build_command("Décris", images=images)
        self.assertEqual(cmd[-3:], ["--image=/d/a.jpg,/d/b.png", "--", "Décris"])

        codex._supports_image_flag = False  # older CLI: paths in the prompt
        cmd = codex.build_command("Décris", images=images)
        self.assertNotIn("--image=/d/a.jpg,/d/b.png", cmd)
        self.assertIn("/d/b.png", cmd[-1])

        self.assertEqual(codex.build_command("Salut")[-1], "Salut")
        self.assertNotIn("--", codex.build_command("Salut"))

    def test_codex_lists_files_in_the_prompt(self) -> None:
        from bridge.providers.codex_provider import CodexProvider

        codex = CodexProvider(binary_path="/bin/codex")
        codex._cached_flags = []
        files = [{"name": "conso.csv", "kind": "CSV", "size": 20, "path": "/d/f/conso.csv", "text": "x",
                  "text_path": "/d/f/.text.json"}]
        cmd = codex.build_command("Total ?", files=files)
        self.assertIn("conso.csv (CSV, 20 o) : /d/f/conso.csv", cmd[-1])
        self.assertTrue(cmd[-1].startswith("Total ?"))

    def test_turn_manager_passes_files_and_their_history_text(self) -> None:
        from bridge.attachments import AttachmentStore

        store = ConversationStore(data_dir=self.tmp)
        attachments = AttachmentStore(self.tmp)
        conv = store.create_conversation(title="t")
        refs = attachments.save_files(conv["id"], [{"name": "a.txt", "data": "data:text/plain;base64,Ym9uam91cg=="}])
        store.add_message(conv["id"], "user", "Lis", files=refs)
        store.add_message(conv["id"], "assistant", "Lu.")
        store.add_message(conv["id"], "user", "Et ?")
        provider = HistoryRecordingProvider()
        files = attachments.resolve_files(conv["id"], refs)
        turn = TurnManager().start_turn(conv["id"], "Et ?", agy_client=None, conv_store=store,
                                        provider=provider, files=files, attachments=attachments)
        for _ in range(100):
            if turn.status != "running":
                break
            time.sleep(0.02)
        self.assertEqual(provider.calls[0]["files"], files)
        self.assertEqual(provider.calls[0]["history"][0]["files"][0]["text"], "bonjour")

    def test_turn_manager_passes_images(self) -> None:
        store = ConversationStore(data_dir=self.tmp)
        conv = store.create_conversation(title="t")
        store.add_message(conv["id"], "user", "Q", images=[{"id": "a", "mime": "image/png"}])
        provider = HistoryRecordingProvider()
        images = [{"path": "/x.png", "mime": "image/png"}]
        turn = TurnManager().start_turn(conv["id"], "Q", agy_client=None, conv_store=store,
                                        provider=provider, images=images)
        for _ in range(100):
            if turn.status != "running":
                break
            time.sleep(0.02)
        self.assertEqual(provider.calls[0]["images"], images)
        self.assertEqual(provider.calls[0]["history"], [])


class TestHaMcpLauncher(unittest.TestCase):
    def test_websocket_url_keeps_the_supervisor_proxy_path(self) -> None:
        from bridge.ha_mcp_launcher import websocket_url

        self.assertEqual(websocket_url("http://supervisor/core"), "ws://supervisor/core/websocket")
        self.assertEqual(websocket_url("http://supervisor/core/"), "ws://supervisor/core/websocket")
        self.assertEqual(websocket_url("http://homeassistant:8123"), "ws://homeassistant:8123/api/websocket")
        self.assertEqual(websocket_url("https://ha.example.com/"), "wss://ha.example.com/api/websocket")
        self.assertEqual(websocket_url("https://example.com/ha"), "wss://example.com/ha/api/websocket")


class TestWebTools(unittest.TestCase):
    def test_parse_bing_results_decodes_redirect_links(self) -> None:
        import base64

        from bridge.providers.web_tools import parse_bing_results
        target = "https://meteofrance.com/paris"
        u = "a1" + base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")
        page = (
            '<ol><li class="b_algo" data-id><div class="b_tpcn"><a class="tilk" href="x">logo</a></div>'
            f'<h2><a target="_blank" href="https://www.bing.com/ck/a?!&amp;&amp;p=1&amp;u={u}&amp;ntb=1">M&#233;t&#233;o <strong>Paris</strong></a></h2>'
            '<div class="b_caption"><p class="b_lineclamp2">Pr&#233;visions du jour …Lire la suite</p></div></li>'
            '<li class="b_algo"><h2><a href="https://example.org/">Direct</a></h2></li></ol>'
        )
        self.assertEqual(parse_bing_results(page), [
            {"title": "Météo Paris", "url": target, "snippet": "Prévisions du jour…"},
            {"title": "Direct", "url": "https://example.org/", "snippet": ""},
        ])

    def test_parse_ddg_results(self) -> None:
        from bridge.providers.web_tools import parse_ddg_results
        page = ('<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&amp;rut=1">A &amp; B</a>'
                '<a class="result__snippet" href="#">Extrait <b>ici</b></a>')
        self.assertEqual(parse_ddg_results(page), [{"title": "A & B", "url": "https://example.com/a", "snippet": "Extrait ici"}])

    def test_fetch_refuses_local_network(self) -> None:
        from bridge.providers.web_tools import execute_web_tool
        for url in ("http://127.0.0.1:8123/api/states", "http://192.168.1.1/", "http://localhost/", "file:///etc/passwd"):
            self.assertIn("error", execute_web_tool("web_fetch", {"url": url}), url)

    @staticmethod
    def _fake_response(body: bytes, ctype: str, url: str) -> Any:
        from email.message import Message
        headers = Message()
        if ctype:
            headers["Content-Type"] = ctype
        resp = io.BytesIO(body)
        resp.headers = headers  # type: ignore[attr-defined]
        resp.geturl = lambda: url  # type: ignore[attr-defined]
        return resp

    def _fetch(self, body: bytes, ctype: str, url: str, **args: Any) -> Dict[str, Any]:
        from bridge.providers import web_tools
        with mock.patch.object(web_tools, "_is_public_host", return_value=True), \
             mock.patch.object(web_tools, "_open", return_value=self._fake_response(body, ctype, url)):
            return web_tools.execute_web_tool("web_fetch", {"url": url, **args})

    def test_fetch_keeps_links_and_lists_documents_even_in_the_footer(self) -> None:
        page = (
            '<html><head><title>Alfea</title></head><body><nav><a href="/">Accueil</a></nav>'
            '<p>Voir la <a href="/fiche">fiche <b>produit</b></a>.</p><a href="#top">haut</a>'
            '<footer><h3>Notices</h3><a href="/docs/Notice%20alfea.pdf"><div>Notice utilisation alfea</div></a>'
            '<a href="javascript:void(0)">x</a></footer></body></html>'
        ).encode()
        out = self._fetch(page, "text/html; charset=utf-8", "https://example.com/pompe/")
        self.assertEqual(out["title"], "Alfea")
        self.assertIn("[fiche produit](https://example.com/fiche)", out["content"])
        self.assertNotIn("Accueil", out["content"])  # navigation chrome stays out of the text
        self.assertEqual(out["documents"], [
            {"title": "Notice utilisation alfea", "url": "https://example.com/docs/Notice%20alfea.pdf"},
        ])

    def test_fetch_pages_through_long_content(self) -> None:
        from bridge.providers.web_tools import MAX_PAGE_CHARS
        body = ("a" * MAX_PAGE_CHARS + "suite").encode()
        first = self._fetch(body, "text/plain", "https://example.com/long.txt")
        self.assertEqual(first["next_offset"], MAX_PAGE_CHARS)
        second = self._fetch(body, "text/plain", "https://example.com/long.txt", offset=first["next_offset"])
        self.assertEqual(second["content"], "suite")
        self.assertNotIn("next_offset", second)

    def test_fetch_reads_a_pdf(self) -> None:
        try:
            import pypdf  # noqa: F401
        except ImportError:
            self.skipTest("pypdf not installed")
        pdf = make_pdf("Mode ECO de la pompe")
        # Served as a generic binary type: the %PDF magic bytes are enough to recognise it.
        out = self._fetch(pdf, "application/octet-stream", "https://example.com/download?id=42")
        self.assertEqual(out["pages"], 1)
        self.assertIn("Mode ECO de la pompe", out["content"])

    def test_fetch_still_refuses_other_binaries(self) -> None:
        out = self._fetch(b"\x89PNG....", "image/png", "https://example.com/a.png")
        self.assertIn("non textuel", out["error"])

    def test_ha_tool_dispatch_needs_no_ha_token(self) -> None:
        from bridge.providers import ha_tools
        with mock.patch.object(ha_tools, "get_token", return_value=None), \
             mock.patch("bridge.providers.web_tools.web_search", return_value={"results": [1]}):
            self.assertEqual(ha_tools.execute_ha_tool("web_search", {"query": "x"}), {"results": [1]})


FAKE_MCP_SERVER = r"""
import json, os, sys, time
time.sleep(float(os.environ.get("FAKE_START_DELAY", "0")))
print("Importing...", file=sys.stderr, flush=True)
TOOLS = [
    {"name": "ha_config_set_script", "description": "long upstream text", "inputSchema": {"type": "object",
        "additionalProperties": False, "required": ["script_id", "config"], "properties": {
            "script_id": {"type": "string", "title": "Script Id"},
            "config": {"anyOf": [{"type": "string"}, {"type": "object", "additionalProperties": True}], "description": "cfg"},
            "labels": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}, {"type": "null"}], "default": None}}}},
    {"name": "ha_config_remove_script", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "ha_get_overview", "inputSchema": {"type": "object", "properties": {}}},
]
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    if msg["method"] == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}
    elif msg["method"] == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message", "params": {}}), flush=True)
        result = {"tools": TOOLS}
    elif msg["method"] == "tools/call":
        args = msg["params"]["arguments"]
        result = {"content": [{"type": "text", "text": json.dumps({"success": True, "args": args})}], "isError": False}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
"""


class TestHaMcpTools(unittest.TestCase):
    def setUp(self) -> None:
        from bridge.providers import ha_mcp_tools
        self.m = ha_mcp_tools
        self.tmp = tempfile.mkdtemp()
        script = Path(self.tmp) / "fake_mcp.py"
        script.write_text(FAKE_MCP_SERVER, encoding="utf-8")
        self.script = script
        self.client = ha_mcp_tools.McpStdioClient([sys.executable, str(script)], env={})
        self.patches = [
            mock.patch.object(ha_mcp_tools, "_client", self.client),
            mock.patch.object(ha_mcp_tools, "_server_tools", None),
            mock.patch.object(ha_mcp_tools, "_defs_cache", {}),
            mock.patch.object(ha_mcp_tools, "_mode", "eco"),
            mock.patch.object(ha_mcp_tools, "_last_failure", 0.0),
            mock.patch.object(ha_mcp_tools, "_loader", None),
            mock.patch.object(ha_mcp_tools, "_loaded", threading.Event()),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        self.client.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_only_curated_tools_with_simplified_schemas(self) -> None:
        defs = self.m.get_config_tool_definitions(wait=10)
        self.assertEqual([d["function"]["name"] for d in defs], ["ha_config_set_script"])  # no remove, no overview
        fn = defs[0]["function"]
        self.assertTrue(fn["description"].startswith("Crée ou remplace un script"))
        self.assertEqual(fn["parameters"], {"type": "object", "required": ["script_id", "config"], "properties": {
            "script_id": {"type": "string"},
            "config": {"type": "object", "description": "cfg"},
            "labels": {"type": "array", "items": {"type": "string"}},
        }})

    def test_call_goes_through_ha_mcp_and_drops_nulls(self) -> None:
        from bridge.providers import ha_tools
        out = ha_tools.execute_ha_tool("ha_config_set_script", {"script_id": "s", "config": {"sequence": []}, "labels": None})
        self.assertEqual(out, {"success": True, "args": {"script_id": "s", "config": {"sequence": []}}})

    def test_providers_get_config_tools_and_hint(self) -> None:
        from bridge.providers.common import build_system_prompt
        from bridge.providers.ha_tools import get_tool_definitions
        names = [d["function"]["name"] for d in get_tool_definitions()]
        self.assertEqual(names, ["ha_get_state", "ha_call_service", "ha_search", "ha_get_history", "ha_get_statistics", "ha_notes_update",
                                 "docs_search", "docs_read", "docs_save",
                                 "ha_config_set_script"])
        with mock.patch("bridge.providers.common.get_ha_context_snippet", return_value=""):
            self.assertIn("ha_config_set_automation", build_system_prompt(None))

    def test_full_profile_adds_deletions_live(self) -> None:
        from bridge.providers.common import build_system_prompt
        from bridge.providers.ha_tools import execute_ha_tool
        self.assertEqual(len(self.m.get_config_tool_definitions(wait=10)), 1)
        refused = execute_ha_tool("ha_config_remove_script", {"script_id": "s"})
        self.assertIn("mode Complet", refused["error"])  # not offered in eco, not run either

        self.m.set_mode("full")
        names = [d["function"]["name"] for d in self.m.get_config_tool_definitions()]
        self.assertEqual(names, ["ha_config_set_script", "ha_config_remove_script"])  # same ha-mcp, no restart
        self.assertTrue(execute_ha_tool("ha_config_remove_script", {"script_id": "s"})["success"])
        with mock.patch("bridge.providers.common.get_ha_context_snippet", return_value=""):
            self.assertIn("confirmation explicite", build_system_prompt(None))
        self.m.set_mode("eco")
        with mock.patch("bridge.providers.common.get_ha_context_snippet", return_value=""):
            self.assertIn("mode Complet", build_system_prompt(None))

    def test_slow_start_does_not_block_turns(self) -> None:
        slow = self.m.McpStdioClient([sys.executable, str(self.script)], env={**os.environ, "FAKE_START_DELAY": "1.5"})
        with mock.patch.object(self.m, "_client", slow):
            t0 = time.time()
            self.assertEqual(self.m.get_config_tool_definitions(wait=0.2), [])  # still starting
            self.assertLess(time.time() - t0, 1.0)
            self.assertEqual(len(self.m.get_config_tool_definitions(wait=10)), 1)  # same load, now ready
            self.assertIn("Importing...", list(slow.stderr_tail))
        slow.close()

    def test_failed_start_is_logged_with_stderr_and_retried_later(self) -> None:
        broken = self.m.McpStdioClient([sys.executable, "-c", "import sys; print('ImportError: boom', file=sys.stderr)"], env={})
        with mock.patch.object(self.m, "_client", broken), self.assertLogs("chassitant.providers.ha_mcp", "WARNING") as logs:
            self.assertEqual(self.m.get_config_tool_definitions(wait=10), [])
        self.assertIn("ImportError: boom", logs.output[0])
        self.assertGreater(self.m._last_failure, 0)
        loader = self.m._loader
        self.m._start_loading()
        self.assertIs(self.m._loader, loader)  # no new attempt before RETRY_AFTER

    def test_unavailable_ha_mcp_means_no_tools_and_no_hint(self) -> None:
        from bridge.providers.common import build_system_prompt
        with mock.patch.object(self.m, "_client", None), mock.patch.object(self.m, "_get_client", return_value=None), \
             mock.patch("bridge.providers.common.get_ha_context_snippet", return_value=""):
            self.assertEqual(self.m.get_config_tool_definitions(), [])
            self.assertNotIn("ha_config_set_automation", build_system_prompt(None))
            self.assertIn("error", self.m.execute_config_tool("ha_config_set_script", {}))


class FakeHAWebSocket:
    """Tiny Home Assistant WebSocket server: auth, then canned results per command type."""

    def __init__(self, results: Dict[str, Any], token: str = "t",
                 events: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> None:
        import socket
        self.results, self.token, self.commands = results, token, []
        self.events = events or {}  # command type -> events sent after its result
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    @staticmethod
    def _send(conn: Any, msg: Dict[str, Any]) -> None:
        import struct
        data = json.dumps(msg).encode()
        n = len(data)
        head = bytes([0x81, n]) if n < 126 else (bytes([0x81, 126]) + struct.pack("!H", n) if n < 65536
                                                 else bytes([0x81, 127]) + struct.pack("!Q", n))
        conn.sendall(head + data)

    @staticmethod
    def _recv(f: Any) -> Optional[Dict[str, Any]]:
        import struct
        b1, b2 = f.read(2)
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack("!H", f.read(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", f.read(8))[0]
        mask = f.read(4)
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(f.read(n)))
        return None if b1 & 0x0F == 0x8 else json.loads(payload)

    def _serve(self) -> None:
        conn, _ = self.server.accept()
        self.server.close()
        f = conn.makefile("rb")
        while f.readline() not in (b"\r\n", b""):
            pass
        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
        self._send(conn, {"type": "auth_required"})
        auth = self._recv(f)
        if auth.get("access_token") != self.token:
            self._send(conn, {"type": "auth_invalid", "message": "bad token"})
            return conn.close()
        self._send(conn, {"type": "auth_ok"})
        while True:
            msg = self._recv(f)
            if msg is None:
                break
            self.commands.append(msg)
            self._send(conn, {"type": "event", "id": 99})  # unrelated message to skip
            self._send(conn, {"id": msg["id"], "type": "result", "success": True, "result": self.results[msg["type"]]})
            for event in self.events.get(msg["type"], []):
                self._send(conn, {"id": msg["id"], "type": "event", "event": event})
        conn.close()


class TestHistoryTools(unittest.TestCase):
    def setUp(self) -> None:
        from zoneinfo import ZoneInfo
        from bridge.providers import ha_history_tools
        self.m = ha_history_tools
        self.patch = mock.patch.object(ha_history_tools, "_home_tz", return_value=ZoneInfo("Europe/Paris"))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_history_builds_the_rest_query_and_compacts(self) -> None:
        series = [{"entity_id": "sensor.ecs", "state": "50.0", "last_changed": "2026-12-04T10:00:00+00:00",
                   "attributes": {"unit_of_measurement": "°C", "friendly_name": "ECS"}}]
        series += [{"state": str(40 + i % 20), "last_changed": f"2026-12-04T{10 + i // 60:02d}:{i % 60:02d}:00+00:00"}
                   for i in range(1, 300)]
        series.insert(5, {"state": "unavailable", "last_changed": "2026-12-04T10:04:30+00:00"})
        seen = []

        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def urlopen(req: Any, timeout: float = 0) -> Resp:
            seen.append(req.full_url)
            return Resp(json.dumps([series]).encode())

        with mock.patch.object(self.m.urllib.request, "urlopen", side_effect=urlopen):
            out = self.m.execute_history_tool("ha_get_history", {
                "entity_ids": ["sensor.ecs", "sensor.absent"],
                "start_time": "2026-12-04T00:00:00", "end_time": "2026-12-05T00:00:00", "hours": None,
            }, "http://ha", "t")
        url = seen[0]
        self.assertTrue(url.startswith("http://ha/api/history/period/2026-12-04T00%3A00%3A00%2B01%3A00?"), url)
        self.assertIn("filter_entity_id=sensor.ecs%2Csensor.absent", url)
        self.assertIn("end_time=2026-12-05T00%3A00%3A00%2B01%3A00", url)
        ecs = out["entities"][0]
        self.assertEqual((ecs["unit"], ecs["name"], ecs["count"], ecs["non_numeric_states"]), ("°C", "ECS", 300, 1))
        self.assertEqual(len(ecs["points"]), self.m.MAX_HISTORY_POINTS)
        self.assertEqual(ecs["points"][0], ["2026-12-04T11:00:00+01:00", 50.0])
        self.assertEqual(ecs["numeric"]["min"], 40.0)
        self.assertEqual(out["missing"], ["sensor.absent"])

    def test_history_refuses_long_periods_and_bad_input(self) -> None:
        long = self.m.execute_history_tool("ha_get_history", {"entity_ids": ["sensor.x"], "hours": 24 * 60}, "http://ha", "t")
        self.assertIn("ha_get_statistics", long["error"])
        self.assertIn("error", self.m.execute_history_tool("ha_get_history", {"entity_ids": []}, "http://ha", "t"))
        bad = self.m.execute_history_tool("ha_get_history", {"entity_ids": "sensor.x", "start_time": "hier"}, "http://ha", "t")
        self.assertIn("Paramètre invalide", bad["error"])

    def test_statistics_over_websocket(self) -> None:
        day = 86400000
        server = FakeHAWebSocket({
            "recorder/statistics_during_period": {"sensor.pac_kwh": [
                {"start": 1764889200000 + i * day, "end": 1764889200000 + (i + 1) * day, "change": 10.5 + i, "mean": None}
                for i in range(3)
            ]},
            "recorder/get_statistics_metadata": [
                {"statistic_id": "sensor.pac_kwh", "name": "PAC", "statistics_unit_of_measurement": "kWh"},
            ],
        })
        with mock.patch.object(self.m, "_websocket_url", return_value=f"ws://127.0.0.1:{server.port}/core/websocket"):
            out = self.m.execute_history_tool("ha_get_statistics", {
                "statistic_ids": ["sensor.pac_kwh", "sensor.nope"], "period": "day",
                "start_time": "2025-12-05", "end_time": "2025-12-08",
            }, "http://supervisor/core", "t")
        query, meta = server.commands
        self.assertEqual((query["id"], meta["id"]), (1, 2))
        self.assertEqual(query["start_time"], "2025-12-05T00:00:00+01:00")
        self.assertEqual((query["period"], query["types"]), ("day", ["change", "mean", "min", "max"]))
        pac, nope = out["statistics"]
        self.assertEqual((pac["unit"], pac["name"], pac["total_change"]), ("kWh", "PAC", 34.5))
        self.assertEqual(pac["rows"][0], {"start": "2025-12-05T00:00:00+01:00", "change": 10.5})
        self.assertEqual(nope["rows"], [])
        self.assertIn("state_class", nope["note"])

    def test_statistics_rejects_unknown_period(self) -> None:
        out = self.m.execute_history_tool("ha_get_statistics", {"statistic_ids": ["s"], "period": "year"}, "http://ha", "t")
        self.assertIn("period", out["error"])

    def test_tools_are_routed_and_validated(self) -> None:
        from bridge.providers import ha_tools
        from bridge.providers.anthropic_provider import _valid_tool_input
        with mock.patch.object(ha_tools, "get_token", return_value="t"), \
             mock.patch.object(ha_tools, "execute_history_tool", return_value={"ok": 1}) as run:
            self.assertEqual(ha_tools.execute_ha_tool("ha_get_statistics", {"statistic_ids": ["s"]}), {"ok": 1})
        run.assert_called_once()
        self.assertTrue(_valid_tool_input("ha_get_history", {"entity_ids": ["sensor.x"]}))
        self.assertFalse(_valid_tool_input("ha_get_statistics", {"statistic_ids": []}))


class TestChartData(unittest.TestCase):
    """```chart blocks naming entities: the values come from Home Assistant, not from the reply."""

    def setUp(self) -> None:
        from zoneinfo import ZoneInfo
        from bridge.providers import chart_data, ha_history_tools
        self.m = chart_data
        patch = mock.patch.object(ha_history_tools, "_home_tz", return_value=ZoneInfo("Europe/Paris"))
        patch.start()
        self.addCleanup(patch.stop)

    def test_statistics_series_with_default_stat_and_history_fallback(self) -> None:
        hour = 3600000
        t0 = 1764889200000  # 2025-12-05T00:00+01:00
        stats = {"sensor.pac_kwh": [{"start": t0 + i * hour, "change": 0.5 + i, "mean": None, "state": 100 + i}
                                    for i in range(3)]}
        meta = [{"statistic_id": "sensor.pac_kwh", "name": "PAC", "statistics_unit_of_measurement": "kWh",
                 "has_sum": True}]
        history = {"sensor.text": {"name": "Ext", "unit": "°C",
                                   "points": [["2025-12-05T00:10:00+00:00", 7.5], ["2025-12-05T01:10:00+00:00", 8.0]]}}
        spec = {"type": "line", "title": "PAC", "start": "2025-12-05", "end": "2025-12-06", "series": [
            {"entity_id": "sensor.pac_kwh", "name": "Chauffage"},
            {"entity_id": "sensor.text"},
            {"name": "Calcul", "unit": "kWh", "data": [["2025-12-05T00:00:00+01:00", 1]]},
            {"entity_id": "sensor.absent"},
        ]}
        with mock.patch.object(self.m.hist, "ws_commands", return_value=[stats, meta]) as ws, \
                mock.patch.object(self.m, "_fetch_history", return_value=history) as fetch:
            out = self.m.resolve_chart(spec, "http://ha", "t")
        query = ws.call_args[0][2][0]
        self.assertEqual((query["period"], query["start_time"]), ("hour", "2025-12-05T00:00:00+01:00"))
        self.assertEqual(fetch.call_args[0][2], ["sensor.text", "sensor.absent"])
        pac, ext, calc = out["series"]
        self.assertEqual((pac["name"], pac["unit"]), ("Chauffage", "kWh"))
        self.assertEqual(pac["data"][0], ["2025-12-05T00:00:00+01:00", 0.5])  # change, not the meter state
        self.assertEqual((ext["name"], ext["unit"], ext["data"][0]), ("Ext", "°C", ["2025-12-05T01:10:00+01:00", 7.5]))
        self.assertEqual(calc["name"], "Calcul")
        self.assertIn("sensor.absent", out["warnings"][0])

    def test_raw_period_and_limits(self) -> None:
        spec = {"period": "raw", "hours": 6, "series": [{"entity_id": "sensor.t", "stat": "max"}]}
        history = {"sensor.t": {"name": None, "unit": "°C", "points": [["2025-12-05T00:00:00+00:00", 1.0]]}}
        with mock.patch.object(self.m.hist, "ws_commands") as ws, \
                mock.patch.object(self.m, "_fetch_history", return_value=history):
            out = self.m.resolve_chart(spec, "http://ha", "t")
        ws.assert_not_called()
        self.assertEqual(out["series"][0]["name"], "sensor.t")
        too_many = {"series": [{"entity_id": f"sensor.s{i}"} for i in range(11)]}
        self.assertIn("error", self.m.resolve_chart(too_many, "http://ha", "t"))
        self.assertIn("error", self.m.resolve_chart({"series": []}, "http://ha", "t"))
        bad = {"start": "2025-12-06", "end": "2025-12-05", "series": [{"entity_id": "sensor.t"}]}
        self.assertIn("Période invalide", self.m.resolve_chart(bad, "http://ha", "t")["error"])

    def test_meter_falls_back_to_mean_when_change_is_missing(self) -> None:
        rows = [{"start": 1764889200000, "change": None, "mean": 21.5}]
        self.assertEqual(self.m._pick_stat(None, {"has_sum": True}, rows), "mean")
        self.assertEqual(self.m._pick_stat("max", {}, [{"max": 3}]), "max")

    def test_system_prompt_asks_for_entity_charts(self) -> None:
        from bridge.providers.common import VISUALS_HINT
        self.assertIn("entity_id", VISUALS_HINT)
        self.assertIn("Ne recopie jamais", VISUALS_HINT)


class TestHouseNotes(unittest.TestCase):
    def setUp(self) -> None:
        from bridge.providers import notes_tools
        self.m = notes_tools
        self.path = Path(tempfile.mkdtemp()) / "HA_NOTES.md"
        patch = mock.patch.dict(os.environ, {"CHASSITANT_NOTES_PATH": str(self.path)})
        patch.start()
        self.addCleanup(patch.stop)

    def test_add_groups_by_topic_and_dates_notes(self) -> None:
        from bridge.providers.ha_tools import execute_ha_tool
        self.assertTrue(execute_ha_tool("ha_notes_update", {"action": "add", "topic": "PAC Alfea", "text": "Mode Éco : relance vers 44 °C."})["success"])
        self.m.update_notes({"action": "add", "topic": "Volets", "text": "Volet rue : assumed_state."})
        self.m.update_notes({"action": "add", "topic": "PAC Alfea", "text": "Capteur résistance peu fiable."})
        dup = self.m.update_notes({"action": "add", "topic": "PAC Alfea", "text": "Capteur résistance peu fiable."})
        text = self.path.read_text(encoding="utf-8")
        self.assertEqual(dup["note"], "Déjà enregistré.")
        self.assertTrue(text.startswith("# Notes de la maison"))
        pac = text.split("## PAC Alfea\n")[1].split("\n\n## ")[0].splitlines()
        self.assertEqual(len(pac), 2)
        self.assertRegex(pac[1], r"^- \[\d{4}-\d{2}-\d{2}\] Capteur résistance peu fiable\.$")
        self.assertIn("## Volets", text)

    def test_replace_delete_and_limits(self) -> None:
        self.m.update_notes({"action": "add", "text": "Consigne ECS 54 °C."})
        self.assertIn("error", self.m.update_notes({"action": "replace", "old_text": "absent", "text": "x"}))
        self.assertTrue(self.m.update_notes({"action": "replace", "old_text": "54 °C", "text": "55 °C"})["success"])
        self.assertIn("55 °C", self.path.read_text(encoding="utf-8"))
        self.m.update_notes({"action": "delete", "old_text": "Consigne ECS"})
        self.assertNotIn("Consigne", self.path.read_text(encoding="utf-8"))
        with mock.patch.object(self.m, "MAX_NOTES_CHARS", 200):
            self.m.update_notes({"action": "add", "text": "a" * 100})
            full = self.m.update_notes({"action": "add", "text": "b" * 100})
        self.assertIn("Notes pleines", full["error"])
        self.assertIn("error", self.m.update_notes({"action": "oops"}))

    def test_notes_reach_the_system_prompt_fresh(self) -> None:
        from bridge.providers.common import build_system_prompt
        with mock.patch("bridge.providers.common.get_ha_context_snippet", return_value=""):
            self.assertNotIn("NOTES DE LA MAISON", build_system_prompt(None))
            self.m.update_notes({"action": "add", "topic": "PAC", "text": "Priorité ECS : chauffage en pause."})
            prompt = build_system_prompt(None)
        self.assertIn("NOTES DE LA MAISON", prompt)
        self.assertIn("Priorité ECS : chauffage en pause.", prompt)


class TestDocsLibrary(unittest.TestCase):
    def setUp(self) -> None:
        from bridge.providers import docs_tools
        self.m = docs_tools
        patch = mock.patch.dict(os.environ, {"CHASSITANT_DOCS_DIR": tempfile.mkdtemp()})
        patch.start()
        self.addCleanup(patch.stop)

    NOTICE = (
        "--- Page 1 ---\nSommaire et consignes de sécurité.\n\n"
        "--- Page 3 ---\nEau chaude : mode de chauffe Confort ou Éco. Le mode Éco permet un maximum d'économie.\n\n"
        "--- Page 4 ---\nL'appoint électrique complète la pompe à chaleur si nécessaire."
    )

    def test_pdf_pages_are_kept_and_searched(self) -> None:
        saved = self.m.add_document(self.NOTICE, "Notice Alfea", "https://atlantic.example/notice.pdf", "PAC Alfea")
        self.assertEqual(saved["pages"], 4)  # page 2 had no text: kept empty so numbers match the PDF
        out = self.m.execute_docs_tool("docs_search", {"query": "mode éco eau chaude"})
        top = out["results"][0]
        self.assertEqual((top["page"], top["title"], top["device"]), (3, "Notice Alfea", "PAC Alfea"))
        self.assertIn("maximum d'économie", top["excerpt"])
        self.assertEqual(self.m.search("appoint", device="volet")["results"], [])
        read = self.m.execute_docs_tool("docs_read", {"doc_id": saved["id"], "page": 3, "count": 1})
        self.assertIn("--- Page 3 ---", read["content"])
        self.assertEqual(read["next_page"], 4)
        self.assertIn("error", self.m.read("../etc", 1))

    def test_rare_words_outrank_common_ones(self) -> None:
        # "mode" and "fonctionnement" are on most pages, "legionellose" on one: that page wins
        # although it matches fewer words of the query (a plain match count would rank it last).
        filler = "Le mode de fonctionnement est décrit ici. " * 3
        text = "\n\n".join(f"--- Page {i} ---\n{filler}" for i in range(1, 6))
        text += "\n\n--- Page 6 ---\nCycle anti-légionellose : chauffe à 60 °C une fois par semaine."
        self.m.add_document(text, "Notice ECS", "u", "Ballon")
        top = self.m.search("mode fonctionnement légionellose")["results"][0]
        self.assertEqual(top["page"], 6)
        self.assertIn("légionellose", top["excerpt"])

    def test_bilingual_query_finds_an_english_datasheet(self) -> None:
        self.m.add_document("--- Page 1 ---\nOverview.\n\n--- Page 2 ---\nStandby power consumption: 0.5 W.",
                            "Datasheet", "u", "Prise")
        top = self.m.search("consommation veille standby power")["results"][0]
        self.assertEqual(top["page"], 2)
        self.assertIn("langue du document", self.m.search("introuvable")["note"])
        self.assertIn("langue du document", self.m.DOCS_TOOL_DEFINITIONS[0]["function"]["description"])

    def test_same_source_replaces_and_snippet_lists_docs(self) -> None:
        first = self.m.add_document("texte " * 1500, "Fiche", "https://x.example/a", "Volets")
        again = self.m.add_document("autre texte", "Fiche v2", "https://x.example/a", "Volets")
        self.assertEqual((again["id"], again["replaced"]), (first["id"], True))
        self.assertEqual(len(self.m.list_docs()), 1)
        self.assertIn(f"{first['id']} : Fiche v2 — Volets (1 p.)", self.m.get_docs_snippet())
        self.assertTrue(self.m.delete_document(first["id"]))
        self.assertEqual(self.m.get_docs_snippet(), "")
        self.assertIn("error", self.m.add_document("   ", "Vide", "s"))

    def test_long_text_is_chunked(self) -> None:
        pages = self.m.split_pages(("paragraphe " * 50 + "\n\n") * 40)
        self.assertGreater(len(pages), 5)
        self.assertTrue(all(len(p) <= self.m.CHUNK_CHARS for p in pages))

    def test_save_from_url_uses_the_fetcher(self) -> None:
        with mock.patch("bridge.providers.web_tools.fetch_document",
                        return_value={"url": "https://a.example/n.pdf", "title": "Notice", "text": self.NOTICE}):
            out = self.m.execute_docs_tool("docs_save", {"url": "https://a.example/n.pdf", "device": "PAC"})
        self.assertEqual((out["title"], out["device"], out["source"]), ("Notice", "PAC", "https://a.example/n.pdf"))

    def test_docs_and_honesty_rules_in_prompt(self) -> None:
        from bridge.providers.common import build_system_prompt
        self.m.add_document(self.NOTICE, "Notice Alfea", "u", "PAC")
        with mock.patch("bridge.providers.common.get_ha_context_snippet", return_value=""):
            prompt = build_system_prompt(None, ["ha_get_state", "web_search"])
        self.assertIn("BIBLIOTHÈQUE DE DOCUMENTS", prompt)
        self.assertIn("Notice Alfea — PAC (4 p.)", prompt)
        self.assertIn("Tes outils dans cette conversation : ha_get_state, web_search.", prompt)
        self.assertIn("N'annonce une action comme faite", prompt)


class TestUsageAndCost(unittest.TestCase):
    def test_openai_usage_is_summed_over_tool_rounds(self) -> None:
        from bridge.providers.openai_compatible_provider import add_usage
        total: Dict[str, Any] = {}
        add_usage(total, {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050,
                          "prompt_tokens_details": {"cached_tokens": 800}})
        add_usage(total, {"prompt_tokens": 1200, "completion_tokens": 100, "total_tokens": 1300,
                          "completion_tokens_details": {"reasoning_tokens": 40}, "cost": 0.002})
        add_usage(total, {})
        self.assertEqual(total, {"input_tokens": 2200, "output_tokens": 150, "total_tokens": 2350,
                                 "cache_read_input_tokens": 800, "thinking_tokens": 40, "requests": 2,
                                 "cost": 0.002})

    def test_cost_from_price_table_with_cache(self) -> None:
        from bridge.pricing import estimate_cost
        # Opus 5.5: $4 in, $20 out, $0.20 cache read, cache write 1.25x the input price.
        usage = {"input_tokens": 1_000_000, "cache_read_input_tokens": 500_000,
                 "cache_creation_input_tokens": 100_000, "output_tokens": 10_000}
        expected = 0.4 * 4 + 0.5 * 0.20 + 0.1 * 4 * 1.25 + 0.01 * 20
        self.assertAlmostEqual(estimate_cost("anthropic", "claude-opus-5-5", usage), expected)
        # Longest prefix wins: flash-lite is not priced as flash.
        self.assertAlmostEqual(estimate_cost("gemini", "models/gemini-2.5-flash-lite", {"input_tokens": 1_000_000}), 0.10)
        self.assertIsNone(estimate_cost("gemini", "gemini-9-ultra", {"input_tokens": 10}))
        self.assertIsNone(estimate_cost("groq", "llama", {"input_tokens": 10}))
        self.assertEqual(estimate_cost("ollama", "llama3", {"input_tokens": 10}), 0.0)
        self.assertEqual(estimate_cost("openrouter", "x", {"input_tokens": 10, "cost": 0.0123}), 0.0123)

    def test_normalized_usage_keeps_cache_and_uses_the_real_model(self) -> None:
        from bridge.turn_manager import normalize_token_usage
        raw = {"input_tokens": 20_000, "output_tokens": 500, "total_tokens": 20_500,
               "cache_read_input_tokens": 18_000, "requests": 3, "model": "claude-opus-5-5"}
        res = normalize_token_usage(raw, provider_id="anthropic", model="default")
        self.assertEqual((res["model"], res["cache_read_input_tokens"], res["requests"]), ("claude-opus-5-5", 18_000, 3))
        self.assertAlmostEqual(res["cost_usd"], round((2000 * 4 + 18_000 * 0.2 + 500 * 20) / 1e6, 6))
        self.assertNotIn("cost_usd", normalize_token_usage({"input_tokens": 5}, provider_id="groq", model="llama"))


class TestHaIndexer(unittest.TestCase):
    STATES = [
        {"entity_id": "climate.salon", "state": "heat", "attributes": {"friendly_name": "Salon"}},
        {"entity_id": "sensor.salon_temperature", "state": "19.5",
         "attributes": {"friendly_name": "Température Salon", "unit_of_measurement": "°C", "device_class": "temperature"}},
        {"entity_id": "cover.volet_bureau", "state": "closing", "attributes": {"friendly_name": "Volet Bureau"}},
        {"entity_id": "weather.home", "state": "sunny", "attributes": {"friendly_name": "Maison"}},
    ]

    def _indexer(self, states: List[Dict[str, Any]]) -> Any:
        from bridge.ha_indexer import HaIndexer
        indexer = HaIndexer(token="t", base_url="http://ha.invalid")
        indexer.fetch_all_states = lambda: [dict(s) for s in states]  # type: ignore[method-assign]
        return indexer

    def test_context_has_ids_but_no_values_or_timestamp(self) -> None:
        indexer = self._indexer(self.STATES)
        md = indexer.generate_markdown(indexer.categorize_entities(self.STATES))
        for eid in ("climate.salon", "sensor.salon_temperature", "cover.volet_bureau", "weather.home"):
            self.assertIn(eid, md)
        for value in ("19.5", "heat", "closing", "sunny", "Dernière mise à jour"):
            self.assertNotIn(value, md)
        self.assertIn("ha_get_state", md)

    def test_file_rewritten_only_when_the_house_changes(self) -> None:
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work, True)
        md_path = work / "HA_CONTEXT.md"

        def run(states: List[Dict[str, Any]]) -> Dict[str, Any]:
            indexer = self._indexer(states)
            indexer.output_targets = lambda *a: ([md_path], [work / "ha_inventory.json"])  # type: ignore[method-assign]
            return indexer.run_indexing()

        self.assertTrue(run(self.STATES)["changed"])
        before = md_path.read_text(encoding="utf-8")
        # Same entities, other values, sensors offline: the file (and the prompt cache) stay as they are.
        self.assertFalse(run([dict(s, state="unavailable") for s in self.STATES])["changed"])
        self.assertEqual(md_path.read_text(encoding="utf-8"), before)
        # A new device: rewritten.
        garage = {"entity_id": "cover.garage", "state": "closed", "attributes": {"friendly_name": "Garage"}}
        self.assertTrue(run(self.STATES + [garage])["changed"])
        self.assertIn("cover.garage", md_path.read_text(encoding="utf-8"))
        # Home Assistant unreachable: the last inventory is kept.
        self.assertFalse(run([])["success"])
        self.assertIn("cover.garage", md_path.read_text(encoding="utf-8"))


class TestLocalCommands(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = FakeBackend()
        self.addCleanup(self.backend.close)

    def test_only_short_command_like_messages_are_tried(self) -> None:
        from bridge.local_commands import looks_like_command
        for text in ("Allume la cuisine", "ferme les volets du salon", "Quelle est la température du salon ?"):
            self.assertTrue(looks_like_command(text), text)
        for text in ("", "/usage", "Pourquoi ma PAC se met en défaut ?", "Crée une automatisation pour les volets",
                     "Comment régler le mode éco", "ligne 1\nligne 2", "allume " * 30):
            self.assertFalse(looks_like_command(text), text)

    def test_handled_by_home_assistant(self) -> None:
        from bridge.local_commands import LOCAL_AGENT_ID, LocalAnswerProvider, try_local_command
        self.backend.responses.append(lambda h: send_json(h, 200, {"response": {
            "response_type": "action_done", "speech": {"plain": {"speech": "Cuisine allumée"}},
            "data": {"success": [{"name": "Cuisine"}], "failed": [{"name": "Hotte"}]}}}))
        out = try_local_command("Allume la cuisine", token="t", base_url=self.backend.url)
        req = self.backend.requests[0]
        self.assertEqual(req["path"], "/api/conversation/process")
        self.assertEqual(req["body"], {"text": "Allume la cuisine", "agent_id": LOCAL_AGENT_ID})
        self.assertEqual(req["headers"]["authorization"], "Bearer t")
        self.assertEqual((out["speech"], out["failed"]), ("Cuisine allumée", ["Hotte"]))
        events = list(LocalAnswerProvider("Allume la cuisine", out).process_stream())
        self.assertEqual([e["type"] for e in events], ["tool_start", "tool_end", "text_delta", "done"])
        self.assertIn("Sans réponse : Hotte", events[-1]["response"])
        self.assertEqual(events[-1]["usage"], {"local": True})

    def test_not_understood_or_unreachable_goes_to_the_ai(self) -> None:
        from bridge.local_commands import try_local_command
        self.backend.responses.append(lambda h: send_json(h, 200, {"response": {
            "response_type": "error", "speech": {"plain": {"speech": "Désolé, je n'ai pas compris"}},
            "data": {"code": "no_intent_match"}}}))
        self.assertIsNone(try_local_command("Range la cuisine", token="t", base_url=self.backend.url))
        self.backend.responses.append(lambda h: send_json(h, 500, {"message": "boom"}))
        self.assertIsNone(try_local_command("Allume", token="t", base_url=self.backend.url))
        self.assertIsNone(try_local_command("Allume", token="t", base_url="http://127.0.0.1:9"))

    def test_local_usage_is_zero_cost(self) -> None:
        from bridge.turn_manager import normalize_token_usage
        res = normalize_token_usage({"local": True}, provider_id="home_assistant", model=None)
        self.assertEqual((res["source"], res["total_tokens"], res["cost_usd"]), ("local", 0, 0.0))


class TestServiceResult(unittest.TestCase):
    def test_changed_states_are_compacted(self) -> None:
        from bridge.providers.ha_tools import service_result
        out = service_result([{"entity_id": "switch.ecs", "state": "on", "attributes": {"big": "x" * 1000}}])
        self.assertEqual(out["changed_states"], [{"entity_id": "switch.ecs", "state": "on"}])
        self.assertNotIn("note", out)

    def test_no_change_warns_the_model(self) -> None:
        from bridge.providers.ha_tools import service_result
        out = service_result([])
        self.assertTrue(out["success"])
        self.assertIn("ha_get_state", out["note"])
        resp = service_result({"changed_states": [], "service_response": {"x": 1}})
        self.assertEqual(resp["service_response"], {"x": 1})


VT = "versatile_thermostat"
VT_SCHEMA = [
    {"name": "auto_regulation_mode", "required": True, "default": "auto_regulation_none",
     "selector": {"select": {"options": ["auto_regulation_none", "auto_regulation_valve"],
                             "translation_key": "auto_regulation_mode", "mode": "dropdown"}}},
    {"name": "opening_degree_entity_ids", "optional": True, "description": {"suggested_value": ["number.trv_open"]},
     "selector": {"entity": {"filter": [{"domain": ["number"]}], "multiple": True}}},
    {"name": "min_opening_degrees", "optional": True, "description": {"suggested_value": "10"}, "selector": {"text": {}}},
    {"name": "tpi_coef_int", "required": True, "default": 0.6,
     "selector": {"number": {"min": 0, "max": 1, "step": 0.01, "mode": "box"}}},
    {"name": "use_advanced", "optional": True, "default": False, "selector": {"boolean": {}}},
    {"name": "advanced", "type": "expandable", "required": True, "expanded": False, "schema": [
        {"name": "auto_fan", "optional": True, "description": {"suggested_value": "none"},
         "selector": {"select": {"options": [{"value": "none", "label": "Aucun"}, {"value": "high", "label": "Fort"}]}}},
    ]},
]
VT_TRANSLATIONS = {
    f"component.{VT}.options.step.menu.menu_options.valve_regulation": "Régulation par vanne",
    f"component.{VT}.options.step.valve_regulation.title": "Régulation par vanne",
    f"component.{VT}.options.step.valve_regulation.data.auto_regulation_mode": "Mode d'auto-régulation",
    f"component.{VT}.options.step.valve_regulation.data_description.opening_degree_entity_ids": "Entités d'ouverture",
    f"component.{VT}.options.step.valve_regulation.sections.advanced.name": "Avancé",
    f"component.{VT}.selector.auto_regulation_mode.options.auto_regulation_valve": "Contrôle direct de la vanne",
    f"component.{VT}.options.error.valve_required": "Choisis au moins une vanne",
}


class TestAdminTools(unittest.TestCase):
    """Integrations (options flow), registries, services, logs and Zigbee2MQTT, against fakes."""

    def setUp(self) -> None:
        from bridge.providers import ha_admin_tools, ha_mcp_tools
        self.m = ha_admin_tools
        self.http_calls: List[Tuple[str, str, Any]] = []
        self.http_answers: Dict[Tuple[str, str], Any] = {("GET", "/api/config"): {"language": "fr"}}
        self.ws_calls: List[Dict[str, Any]] = []
        self.ws_answers: Dict[str, Any] = {
            "frontend/get_translations": {"resources": VT_TRANSLATIONS},
            "config_entries/get_single": {"config_entry": {"entry_id": "vt1", "domain": VT, "title": "Salon",
                                                           "supports_options": True, "state": "loaded"}},
        }

        def http(ctx: Any, method: str, path: str, body: Any = None, raw: bool = False, url: Optional[str] = None) -> Any:
            self.http_calls.append((method, url or path, body))
            answer = self.http_answers[(method, url or path)]
            if isinstance(answer, Exception):
                raise answer
            return answer.pop(0) if isinstance(answer, list) and method == "POST" else answer

        def ws(base_url: str, token: str, commands: List[Dict[str, Any]]) -> List[Any]:
            self.ws_calls.extend(commands)
            return [self.ws_answers[c["type"]] for c in commands]

        for p in (mock.patch.object(ha_admin_tools._Ctx, "http", http),
                  mock.patch.object(ha_admin_tools.hist, "ws_commands", side_effect=ws),
                  mock.patch.object(ha_admin_tools, "_flows", {}),
                  mock.patch.object(ha_admin_tools, "_lang_cache", {}),
                  mock.patch.object(ha_admin_tools, "_tr_cache", {}),
                  mock.patch.object(ha_mcp_tools, "_mode", "full")):
            p.start()
            self.addCleanup(p.stop)

    def run_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        return self.m.execute_admin_tool(name, args, "http://ha", "t")

    def test_secrets_are_masked_recursively(self) -> None:
        masked = self.m.mask_secrets({"username": "a@b.c", "password": "x", "nested": [{"api_key": "k", "n": 1}],
                                      "access_token": "", "network_key": [1, 2], "refresh_token": "r"})
        self.assertEqual(masked, {"username": "a@b.c", "password": "***", "nested": [{"api_key": "***", "n": 1}],
                                  "access_token": "", "network_key": "***", "refresh_token": "***"})

    def test_multi_step_options_flow_with_selectors(self) -> None:
        path = "/api/config/config_entries/options/flow"
        self.http_answers[("POST", path)] = [{"type": "menu", "flow_id": "f1", "handler": "vt1", "step_id": "menu",
                                              "menu_options": ["main", "valve_regulation", "finalize"]}]
        self.http_answers[("POST", f"{path}/f1")] = [
            {"type": "form", "flow_id": "f1", "handler": "vt1", "step_id": "valve_regulation",
             "data_schema": VT_SCHEMA, "errors": {}, "last_step": False},
            {"type": "form", "flow_id": "f1", "handler": "vt1", "step_id": "valve_regulation",
             "data_schema": VT_SCHEMA, "errors": {"base": "valve_required"}},
            {"type": "menu", "flow_id": "f1", "handler": "vt1", "step_id": "menu",
             "menu_options": ["main", "valve_regulation", "finalize"]},
            {"type": "create_entry", "flow_id": "f1", "handler": "vt1", "title": ""},
        ]
        menu = self.run_tool("ha_config_options_flow", {"entry_id": "vt1"})
        self.assertEqual(self.http_calls[0], ("POST", path, {"handler": "vt1", "show_advanced_options": True}))
        self.assertEqual(menu["type"], "menu")
        self.assertIn({"id": "valve_regulation", "label": "Régulation par vanne"}, menu["menu_options"])

        form = self.run_tool("ha_config_options_flow", {"flow_id": "f1", "next_step_id": "valve_regulation"})
        self.assertEqual(self.http_calls[-1][2], {"next_step_id": "valve_regulation"})
        self.assertEqual(form["title"], "Régulation par vanne")
        fields = {f.get("name") or f.get("section"): f for f in form["fields"]}
        mode = fields["auto_regulation_mode"]
        self.assertEqual((mode["label"], mode["type"], mode["required"], mode["current"]),
                         ("Mode d'auto-régulation", "select", True, "auto_regulation_none"))
        self.assertIn({"value": "auto_regulation_valve", "label": "Contrôle direct de la vanne"}, mode["options"])
        self.assertEqual(fields["opening_degree_entity_ids"], {
            "name": "opening_degree_entity_ids", "help": "Entités d'ouverture", "type": "entity", "filter": ["number"],
            "multiple": True, "current": ["number.trv_open"]})
        self.assertEqual({k: fields["tpi_coef_int"][k] for k in ("min", "max", "step", "current")},
                         {"min": 0, "max": 1, "step": 0.01, "current": 0.6})
        self.assertIs(fields["use_advanced"]["current"], False)
        self.assertEqual(fields["advanced"]["label"], "Avancé")
        self.assertEqual(fields["advanced"]["fields"][0]["options"], [{"value": "none", "label": "Aucun"},
                                                                    {"value": "high", "label": "Fort"}])

        # Only the change is given: the other fields keep their current value, null clears one.
        retry = self.run_tool("ha_config_options_flow", {"flow_id": "f1", "user_input": {
            "auto_regulation_mode": "auto_regulation_valve", "min_opening_degrees": None}})
        self.assertEqual(self.http_calls[-1][2], {
            "auto_regulation_mode": "auto_regulation_valve", "opening_degree_entity_ids": ["number.trv_open"],
            "tpi_coef_int": 0.6, "use_advanced": False, "advanced": {"auto_fan": "none"}})
        self.assertEqual(retry["errors"], {"base": "Choisis au moins une vanne"})

        self.run_tool("ha_config_options_flow", {"flow_id": "f1", "user_input": {"auto_regulation_mode": "auto_regulation_valve"}})
        done = self.run_tool("ha_config_options_flow", {"flow_id": "f1", "next_step_id": "finalize"})
        self.assertEqual(done["type"], "create_entry")
        self.assertIn("ha_config_reload_entry", done["next"])
        self.assertEqual(self.m._flows, {})

    def test_flow_guards_abort_and_restart(self) -> None:
        path = "/api/config/config_entries/options/flow"
        self.http_answers[("GET", f"{path}/f9")] = {"type": "form", "flow_id": "f9", "handler": "vt1",
                                                     "step_id": "valve_regulation", "data_schema": VT_SCHEMA}
        self.http_answers[("DELETE", f"{path}/f9")] = None
        shown = self.run_tool("ha_config_options_flow", {"flow_id": "f9"})  # unknown here: read from HA
        self.assertEqual((shown["step_id"], shown["fields"][0]["label"]), ("valve_regulation", "Mode d'auto-régulation"))
        self.assertIn("next_step_id", self.run_tool("ha_config_options_flow", {"flow_id": "f9", "next_step_id": "x"})["error"])
        aborted = self.run_tool("ha_config_options_flow", {"flow_id": "f9", "abort": True})
        self.assertEqual(aborted["type"], "aborted")
        self.assertEqual(self.http_calls[-1][:2], ("DELETE", f"{path}/f9"))
        self.assertIn("entry_id", self.run_tool("ha_config_options_flow", {})["error"])
        self.ws_answers["config_entries/get_single"] = {"config_entry": {"domain": "sun", "supports_options": False}}
        self.assertIn("pas d'options", self.run_tool("ha_config_options_flow", {"entry_id": "s"})["error"])

    def test_get_entry_reads_storage_without_secrets_and_lists_entries(self) -> None:
        tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(tmp, ".storage"))
        with open(os.path.join(tmp, ".storage", "core.config_entries"), "w", encoding="utf-8") as f:
            json.dump({"data": {"entries": [{"entry_id": "vt1", "domain": VT,
                                             "data": {"name": "Salon", "password": "p"},
                                             "options": {"tpi_coef_int": 0.6}}]}}, f)
        with mock.patch.dict(os.environ, {"CHASSITANT_HA_CONFIG_DIR": tmp}):
            entry = self.run_tool("ha_config_get_entry", {"entry_id": "vt1"})
        self.assertEqual((entry["domain"], entry["data"], entry["options"]),
                         (VT, {"name": "Salon", "password": "***"}, {"tpi_coef_int": 0.6}))
        shutil.rmtree(tmp)
        self.ws_answers["config_entries/get"] = [
            {"entry_id": "vt1", "domain": VT, "title": "Salon", "state": "loaded", "supports_options": True},
            {"entry_id": "o1", "domain": "overkiz", "title": "Cozytouch", "state": "setup_retry", "reason": "timeout"},
        ]
        listed = self.run_tool("ha_config_list_entries", {"query": "cozytouch"})
        self.assertEqual(listed["entries"], [{"entry_id": "o1", "domain": "overkiz", "title": "Cozytouch",
                                              "state": "setup_retry", "reason": "timeout"}])
        self.run_tool("ha_config_list_entries", {"domain": "Overkiz"})
        self.assertEqual(self.ws_calls[-1], {"type": "config_entries/get", "domain": "overkiz"})
        self.http_answers[("POST", "/api/config/config_entries/entry/o1/reload")] = {"require_restart": False}
        self.assertEqual(self.run_tool("ha_config_reload_entry", {"entry_id": "o1"}), {"success": True})

    def test_registries(self) -> None:
        self.ws_answers.update({
            "config/entity_registry/list": [
                {"entity_id": "climate.radiateur_1", "name": None, "original_name": "Radiateur", "platform": "overkiz",
                 "device_id": "d1", "area_id": None, "disabled_by": None, "hidden_by": None},
                {"entity_id": "sensor.radiateur_1_conso", "original_name": "Conso", "platform": "overkiz",
                 "device_id": "d1", "area_id": "bureau"},
                {"entity_id": "climate.vt_salon", "platform": VT, "device_id": None, "area_id": "salon"},
            ],
            "config/device_registry/list": [{"id": "d1", "name": "Radiateur 1", "area_id": "salon",
                                             "manufacturer": "Atlantic", "config_entries": ["o1"]}],
            "config_entries/get": [{"entry_id": "o1", "domain": "overkiz"}],
            "config/entity_registry/update": {"entity_entry": {"entity_id": "climate.chambre", "name": "Chambre",
                                                               "hidden_by": "user"}},
        })
        salon = self.run_tool("ha_registry_list_entities", {"area_id": "salon"})
        self.assertEqual([e["entity_id"] for e in salon["entities"]], ["climate.radiateur_1", "climate.vt_salon"])
        self.assertEqual((salon["entities"][0]["device"], salon["entities"][0]["area_from_device"]), ("Radiateur 1", True))
        self.assertEqual(self.run_tool("ha_registry_list_entities", {"integration": "overkiz", "domain": "sensor"})["count"], 1)

        out = self.run_tool("ha_registry_update_entity", {"entity_id": "climate.radiateur_1", "name": "Chambre",
                                                          "hidden": True, "area_id": "", "new_entity_id": "climate.chambre"})
        self.assertEqual(self.ws_calls[-1], {"type": "config/entity_registry/update", "entity_id": "climate.radiateur_1",
                                             "name": "Chambre", "area_id": None, "hidden_by": "user",
                                             "new_entity_id": "climate.chambre"})
        self.assertEqual(out["entity"]["entity_id"], "climate.chambre")
        self.assertIn("error", self.run_tool("ha_registry_update_entity", {"entity_id": "climate.x"}))

        devices = self.run_tool("ha_registry_list_devices", {"integration": "overkiz"})
        self.assertEqual(devices["devices"][0]["integrations"], ["overkiz"])
        self.assertEqual(devices["devices"][0]["entities"], 2)

    def test_services_are_compacted(self) -> None:
        self.http_answers[("GET", "/api/services")] = [
            {"domain": VT, "services": {"set_presence": {
                "name": "Présence", "description": "Force la présence",
                "fields": {"presence": {"required": True, "example": "on",
                                        "selector": {"select": {"options": ["on", "off"]}}}},
                "target": {"entity": [{"domain": ["climate"]}]}}}},
            {"domain": "light", "services": {"turn_on": {}, "turn_off": {}}},
        ]
        domains = self.run_tool("ha_list_services", {"query": "light"})
        self.assertEqual(domains["domains"], [{"domain": "light", "services": ["turn_off", "turn_on"]}])
        vt = self.run_tool("ha_list_services", {"domain": VT})["services"][0]
        self.assertEqual(vt["service"], f"{VT}.set_presence")
        self.assertEqual(vt["target"], {"entity_domains": ["climate"]})
        self.assertEqual(vt["fields"]["presence"], {"required": True, "example": "on", "type": "select",
                                                    "options": ["on", "off"]})

    def test_error_log_structured_and_raw(self) -> None:
        self.ws_answers["system_log/list"] = [
            {"name": "custom_components.versatile_thermostat", "message": ["Valve not found"], "level": "ERROR",
             "source": ["vt.py", 12], "timestamp": 1765000000, "count": 3, "first_occurred": 1764990000,
             "exception": "Traceback..."},
            {"name": "homeassistant.components.mqtt", "message": ["slow"], "level": "WARNING", "timestamp": 1765000100},
        ]
        log = self.run_tool("ha_get_error_log", {"filter": "versatile"})
        self.assertEqual(log["count"], 1)
        self.assertEqual((log["entries"][0]["count"], log["entries"][0]["source"]), (3, "vt.py:12"))
        import urllib.error
        self.http_answers[("GET", "/api/error_log")] = urllib.error.HTTPError("u", 404, "nf", {}, io.BytesIO(b""))
        self.http_answers[("GET", "http://supervisor/core/logs")] = "\x1b[31m2026 ERROR overkiz boom\x1b[0m\nok line\n"
        raw = self.m.execute_admin_tool("ha_get_error_log", {"raw": True, "filter": "overkiz"}, "http://supervisor/core", "t")
        self.assertEqual(raw["log"], "2026 ERROR overkiz boom")

    def test_zigbee2mqtt_over_the_ha_websocket(self) -> None:
        devices = [{"type": "Coordinator", "friendly_name": "Coordinator"},
                   {"friendly_name": "TRV Salon", "ieee_address": "0x01", "type": "EndDevice", "supported": True,
                    "definition": {"model": "TS0601", "vendor": "Tuya", "exposes": [
                        {"type": "climate", "features": [{"type": "numeric", "name": "current_heating_setpoint",
                                                          "property": "current_heating_setpoint", "access": 7,
                                                          "value_min": 5, "value_max": 30, "unit": "°C"}]}],
                        "options": [{"type": "numeric", "name": "temperature_calibration",
                                     "property": "temperature_calibration", "access": 2}]},
                    "endpoints": {"1": {"configured_reportings": [{"cluster": "hvacThermostat",
                                                                   "attribute": "localTemp",
                                                                   "minimum_report_interval": 10}]}}}]
        info = {"version": "2.1.0", "config": {"mqtt": {"password": "p", "server": "mqtt://core-mosquitto"},
                                               "advanced": {"network_key": [1, 2]},
                                               "devices": {"0x01": {"friendly_name": "TRV Salon",
                                                                    "temperature_calibration": -1}}}}
        retained = {"zigbee2mqtt/bridge/devices": devices, "zigbee2mqtt/bridge/info": info}

        class Session:
            def __init__(self) -> None:
                self.subs: Dict[int, str] = {}
                self.sent: List[Dict[str, Any]] = []
                self.last_id = 0

            def __enter__(self) -> "Session": return self
            def __exit__(self, *a: Any) -> None: pass

            def command(self, cmd: Dict[str, Any]) -> None:
                self.last_id += 1
                self.sent.append(cmd)
                if cmd["type"] == "mqtt/subscribe":
                    self.subs[self.last_id] = cmd["topic"]

            def next_event(self, sub: int, timeout: float) -> Optional[Dict[str, Any]]:
                topic = self.subs[sub]
                if topic in retained:
                    return {"topic": topic, "payload": json.dumps(retained.pop(topic))}
                if topic.endswith("/response/device/options"):
                    published = json.loads(self.sent[-1]["service_data"]["payload"])
                    retained[topic] = None
                    return {"payload": json.dumps({"status": "ok", "transaction": published["transaction"],
                                                   "data": {"id": "TRV Salon", "to": {"temperature_calibration": 0}}})}
                return None

        session = Session()
        with mock.patch.object(self.m._Ctx, "session", return_value=session):
            device = self.run_tool("ha_z2m_get", {"what": "device", "device": "trv salon"})
            self.assertEqual((device["model"], device["current_options"]), ("TS0601", {"temperature_calibration": -1}))
            feature = device["exposes"][0]["features"][0]
            self.assertEqual((feature["access"], feature["min"], feature["unit"]), ("rwg", 5, "°C"))
            self.assertEqual(device["reporting"][0]["min_interval"], 10)
            retained["zigbee2mqtt/bridge/info"] = info
            got = self.run_tool("ha_z2m_get", {"what": "info"})
            self.assertEqual((got["config"]["mqtt"]["password"], got["config"]["advanced"]["network_key"]), ("***", "***"))
            self.assertNotIn("devices", got["config"])
            res = self.run_tool("ha_z2m_request", {"command": "device/options", "payload": {
                "id": "TRV Salon", "options": {"temperature_calibration": 0}}})
            self.assertEqual(res["status"], "ok")
            publish = session.sent[-1]
            self.assertEqual((publish["domain"], publish["service"], publish["service_data"]["topic"]),
                             ("mqtt", "publish", "zigbee2mqtt/bridge/request/device/options"))
            missing = self.run_tool("ha_z2m_get", {"what": "devices"})
            self.assertIn("Zigbee2MQTT", missing["error"])
        for refused in ("device/remove", "restart", "config/serial", "options"):
            self.assertIn("interface", self.run_tool("ha_z2m_request", {"command": refused})["error"])

    def test_ha_session_receives_subscription_events(self) -> None:
        from bridge.providers import ha_history_tools as hist
        server = FakeHAWebSocket({"mqtt/subscribe": None}, events={"mqtt/subscribe": [{"topic": "z/bridge/info",
                                                                                     "payload": "{}"}]})
        with mock.patch.object(hist, "_websocket_url", return_value=f"ws://127.0.0.1:{server.port}/core/websocket"):
            with hist.HASession("http://supervisor/core", "t") as session:
                session.command({"type": "mqtt/subscribe", "topic": "z/bridge/info"})
                self.assertEqual(session.next_event(session.last_id, 2)["topic"], "z/bridge/info")
                self.assertIsNone(session.next_event(session.last_id, 0.2))

    def test_profile_gating_routing_and_validation(self) -> None:
        from bridge.providers import ha_mcp_tools, ha_tools
        from bridge.providers.anthropic_provider import _valid_tool_input
        from bridge.providers.common import build_system_prompt
        names = [d["function"]["name"] for d in ha_tools.get_tool_definitions()]
        self.assertIn("ha_config_options_flow", names)
        self.assertIn("ha_config_options_flow", build_system_prompt(None))
        with mock.patch.object(ha_tools, "get_token", return_value="t"), \
                mock.patch.object(ha_tools, "execute_admin_tool", return_value={"ok": 1}) as run:
            self.assertEqual(ha_tools.execute_ha_tool("ha_list_services", {}), {"ok": 1})
        run.assert_called_once()
        self.assertTrue(_valid_tool_input("ha_config_options_flow", {"flow_id": "f", "user_input": {"a": None}}))
        self.assertFalse(_valid_tool_input("ha_config_options_flow", {"user_input": "x"}))
        self.assertFalse(_valid_tool_input("ha_registry_update_entity", {"name": "x"}))
        with mock.patch.object(ha_mcp_tools, "_mode", "eco"):
            names = [d["function"]["name"] for d in ha_tools.get_tool_definitions()]
            self.assertFalse(any(n.startswith(("ha_registry", "ha_z2m")) for n in names))
            self.assertIn("mode Complet", self.run_tool("ha_list_services", {})["error"])
            self.assertIn("mode Complet", build_system_prompt(None))


if __name__ == "__main__":
    unittest.main()
