"""Claude provider (Anthropic API key) using the official ``anthropic`` Python SDK.

Streams the answer, runs the Home Assistant tools (ha_get_state, ha_call_service,
ha_search) in a manual tool loop, gives Claude Anthropic's server-side web search,
web fetch and code execution tools, and sends the conversation history so Claude
remembers earlier turns.

Code execution runs in Anthropic's sandbox (no access to the house, the add-on
or the internet): Claude uses it for calculations. Its container is reused for
the rest of the conversation, so files and results stay available.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from bridge.providers.base import BaseProvider
from bridge.providers.common import CODE_EXECUTION_HINT, build_system_prompt, claude_user_content, history_to_messages
from bridge.providers.ha_mcp_tools import is_config_tool
from bridge.providers.ha_admin_tools import is_admin_tool, valid_admin_input
from bridge.providers.ha_history_tools import is_history_tool, valid_history_input
from bridge.providers.ha_tools import execute_ha_tool, get_tool_definitions
from bridge.providers.docs_tools import is_docs_tool, valid_docs_input
from bridge.providers.notes_tools import NOTES_TOOL_NAME, valid_notes_input

logger = logging.getLogger("chassitant.providers.anthropic")

CLAUDE_MODELS: List[Dict[str, str]] = [
    {"id": "claude-opus-5-5", "name": "Claude Opus 5.5 (Recommandé, le plus capable)"},
    {"id": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5 (Rapide, ~2x moins cher)"},
    {"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5 (Très économique, ~40x moins cher)"},
]
DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"

# Models that accept the server-side refusal fallback ("default" routing).
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"

_EFFORTS = {"low", "medium", "high", "xhigh", "max"}
_MAX_TOKENS = 64000  # streaming: no HTTP timeout concern
_MAX_TOOL_ROUNDS = 8
_MAX_JSON_RETRIES = 2
_AUTH_CACHE_TTL = 300.0


# Anthropic-hosted internet tools. The dynamic-filtering variants need Opus /
# Sonnet; other models (Haiku) get the basic ones.
_DYNAMIC_WEB_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}
_WEB_MAX_USES = 5
_MAX_PAUSE_TURNS = 5

# Anthropic-hosted Python sandbox. Free in requests that also carry the web tools.
_CODE_EXECUTION_TOOL = {"type": "code_execution_20260521", "name": "code_execution"}
_SERVER_RESULT_TYPES = (
    "web_search_tool_result",
    "web_fetch_tool_result",
    "bash_code_execution_tool_result",
    "text_editor_code_execution_tool_result",
)
_MAX_CODE_OUTPUT_CHARS = 2000
_MAX_CONTAINERS = 200  # conversations whose sandbox container is remembered
_UPLOAD_TTL_SECONDS = 30 * 24 * 3600  # Files API copies of attachments (sandbox containers live 30 days too)
_MAX_UPLOADS = 500  # attachments whose Files API id is remembered


def _web_tools(model: str) -> List[Dict[str, Any]]:
    dynamic = model in _DYNAMIC_WEB_MODELS
    return [
        {
            "type": "web_search_20260209" if dynamic else "web_search_20250305",
            "name": "web_search",
            "max_uses": _WEB_MAX_USES,
            "user_location": {"type": "approximate", "country": "FR", "timezone": "Europe/Paris"},
        },
        {
            "type": "web_fetch_20260209" if dynamic else "web_fetch_20250910",
            "name": "web_fetch",
            "max_uses": _WEB_MAX_USES,
            "max_content_tokens": 20000,
        },
    ]


def _server_tool_events(content: List[Any], step_counter: int) -> Tuple[List[Dict[str, Any]], int]:
    """UI events for the server-side tools (web, code execution) Claude ran during one response."""
    results = {
        getattr(b, "tool_use_id", None): b
        for b in content
        if getattr(b, "type", "") in _SERVER_RESULT_TYPES
    }
    events: List[Dict[str, Any]] = []
    for block in content:
        if getattr(block, "type", None) != "server_tool_use":
            continue
        step_counter += 1
        events.append({"type": "tool_start", "tool": block.name, "parameters": block.input, "step_index": step_counter})
        res = results.get(block.id)
        res_content = getattr(res, "content", None)
        if isinstance(res_content, list):
            output: Any = [{"title": getattr(r, "title", ""), "url": getattr(r, "url", "")} for r in res_content]
        elif res_content is not None and getattr(res_content, "error_code", None):
            output = {"error": res_content.error_code}
        elif getattr(res, "type", "") == "bash_code_execution_tool_result":
            output = {
                "return_code": getattr(res_content, "return_code", None),
                "stdout": (getattr(res_content, "stdout", "") or "")[:_MAX_CODE_OUTPUT_CHARS],
                "stderr": (getattr(res_content, "stderr", "") or "")[:_MAX_CODE_OUTPUT_CHARS],
            }
        elif getattr(res, "type", "") == "text_editor_code_execution_tool_result":
            output = {"result": getattr(res_content, "type", "")}
        elif res_content is not None:
            output = {"url": getattr(res_content, "url", "")}
        else:
            output = {}
        events.append({
            "type": "tool_end",
            "tool": block.name,
            "duration": 0.0,
            "output": json.dumps(output, ensure_ascii=False),
            "step_index": step_counter,
        })
    return events, step_counter


def _claude_tools(model: str = DEFAULT_CLAUDE_MODEL) -> List[Dict[str, Any]]:
    """Home Assistant tools in Messages API format (from the shared OpenAI-style definitions) + web tools."""
    tools = []
    for d in get_tool_definitions():
        fn = d["function"]
        tools.append({
            "name": fn["name"],
            "description": fn["description"],
            "input_schema": fn["parameters"],
            # Stream tool inputs as generated; inputs are validated below before running.
            "eager_input_streaming": True,
        })
    return tools + _web_tools(model) + [dict(_CODE_EXECUTION_TOOL)]


def _valid_tool_input(name: str, args: Any) -> bool:
    """The streaming parser can return a truncated or mistyped input: check before running."""
    if not isinstance(args, dict):
        return False
    if name == "ha_get_state":
        return isinstance(args.get("entity_id"), str) and bool(args["entity_id"].strip())
    if name == "ha_call_service":
        return (
            isinstance(args.get("domain"), str)
            and isinstance(args.get("service"), str)
            and isinstance(args.get("service_data", {}), dict)
        )
    if name == "ha_search":
        return all(isinstance(args.get(k, ""), str) for k in ("domain", "query"))
    if name == NOTES_TOOL_NAME:
        return valid_notes_input(args)
    if is_docs_tool(name):
        return valid_docs_input(name, args)
    if is_history_tool(name):
        return valid_history_input(name, args)
    if is_admin_tool(name):
        return valid_admin_input(name, args)
    if is_config_tool(name):
        return True  # validated by ha-mcp itself, errors come back as tool results
    return False


def _import_sdk() -> Any:
    """The SDK is imported lazily so the bridge keeps working when it is missing."""
    try:
        import anthropic

        return anthropic
    except ImportError:
        return None


def _usage_dict(usage: Any) -> Dict[str, int]:
    if usage is None:
        return {}
    uncached = getattr(usage, "input_tokens", 0) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    output = getattr(usage, "output_tokens", 0) or 0
    total_input = uncached + cache_read + cache_write
    return {
        "input_tokens": total_input,
        "output_tokens": output,
        "total_tokens": total_input + output,
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_write,
        "requests": 1,  # summed over the tool rounds of the turn
    }


class AnthropicProvider(BaseProvider):
    """Claude through the Anthropic Messages API (billed per token on the user's key)."""

    supports_history = True

    def __init__(
        self,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        client_factory: Optional[Callable[[str], Any]] = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.default_model = default_model or DEFAULT_CLAUDE_MODEL
        self._client_factory = client_factory  # injected by tests
        self._auth_cache: Optional[Tuple[str, float, Tuple[bool, str]]] = None
        self._auth_lock = threading.Lock()
        # conversation_id -> code execution container id (insertion-ordered, oldest dropped first).
        self._containers: Dict[str, str] = {}
        self._containers_lock = threading.Lock()
        # attached file id -> Files API id, so a file is uploaded once.
        self._uploads: Dict[str, str] = {}

    def _upload_files(self, client: Any, files: List[Dict[str, Any]]) -> Dict[str, str]:
        """Copy the attached files to the Files API, for the code execution sandbox.

        Best effort: a file that fails to upload is still read through its text.
        """
        uploaded: Dict[str, str] = {}
        for f in files:
            known = self._uploads.get(f["id"])
            if known:
                uploaded[f["id"]] = known
                continue
            try:
                meta = client.files.upload(
                    file=(f["name"], Path(f["path"]).read_bytes(), f.get("mime") or "application/octet-stream"),
                    expires_in_seconds=_UPLOAD_TTL_SECONDS,
                )
            except Exception as err:
                logger.warning("Upload of %s to the Files API failed: %s", f.get("name"), err)
                continue
            uploaded[f["id"]] = meta.id
            self._uploads[f["id"]] = meta.id
            while len(self._uploads) > _MAX_UPLOADS:
                self._uploads.pop(next(iter(self._uploads)))
        return uploaded

    def _remember_container(self, conversation_id: Optional[str], container_id: Optional[str]) -> None:
        if not conversation_id:
            return
        with self._containers_lock:
            self._containers.pop(conversation_id, None)
            if container_id:
                self._containers[conversation_id] = container_id
                while len(self._containers) > _MAX_CONTAINERS:
                    self._containers.pop(next(iter(self._containers)))

    # ------------------------------------------------------------------ #
    @property
    def provider_id(self) -> str:
        return "anthropic"

    @property
    def display_name(self) -> str:
        return "Claude (API Anthropic)"

    @property
    def description(self) -> str:
        return "Claude Opus / Sonnet / Haiku avec votre clé API Anthropic (facturé au token)."

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _client(self) -> Any:
        if self._client_factory:
            return self._client_factory(self.api_key)
        return _import_sdk().Anthropic(api_key=self.api_key, max_retries=2)

    def check_auth(self, timeout: int = 15) -> Tuple[bool, str]:
        if not self.is_configured():
            return False, "Clé API Anthropic non configurée."
        with self._auth_lock:
            cached = self._auth_cache
            if cached and cached[0] == self.api_key and time.time() - cached[1] < _AUTH_CACHE_TTL:
                return cached[2]
        result = self._check_auth_now(timeout)
        with self._auth_lock:
            self._auth_cache = (self.api_key, time.time(), result)
        return result

    def _check_auth_now(self, timeout: int) -> Tuple[bool, str]:
        anthropic = _import_sdk()
        if anthropic is None and not self._client_factory:
            return False, "Le SDK Python 'anthropic' n'est pas installé dans l'add-on."
        try:
            self._client().models.list(limit=1, timeout=timeout)
            return True, "Clé API Anthropic valide."
        except Exception as err:
            if anthropic is not None and isinstance(err, anthropic.AuthenticationError):
                return False, "Clé API Anthropic invalide."
            if anthropic is not None and isinstance(err, anthropic.PermissionDeniedError):
                return False, "Clé API Anthropic sans permission suffisante."
            if anthropic is not None and isinstance(err, anthropic.APIConnectionError):
                return False, "Impossible de joindre l'API Anthropic (réseau)."
            return False, f"Vérification de la clé impossible : {err}"

    def list_models(self) -> List[Dict[str, str]]:
        return list(CLAUDE_MODELS)

    def get_quota_status(self) -> Dict[str, Any]:
        return {
            "provider": self.provider_id,
            "display_name": self.display_name,
            "plan": "API Anthropic (facturation à l'usage)",
            "is_authenticated": self.is_configured(),
            "quota_type": "pay_as_you_go",
            "summary": "Facturé au token sur votre compte Anthropic" if self.is_configured() else "Non configuré",
            "note": "Suivi de consommation et limites : console.anthropic.com → Usage.",
        }

    # ------------------------------------------------------------------ #
    def process_stream(
        self,
        prompt: str,
        conversation_id: Optional[str] = None,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        timeout: int = 300,
        pre_prompt: Optional[str] = None,
        on_proc_started: Optional[Callable[[Any], None]] = None,
        cancel_event: Optional[Any] = None,
        history: Optional[List[Dict[str, Any]]] = None,
        images: Optional[List[Dict[str, str]]] = None,
        files: Optional[List[Dict[str, Any]]] = None,
    ) -> Iterator[Dict[str, Any]]:
        if not self.is_configured():
            yield {"type": "error", "error": "Clé API Anthropic non configurée. Renseignez-la dans Paramètres → Fournisseur IA."}
            return
        anthropic = _import_sdk()
        if anthropic is None and not self._client_factory:
            yield {"type": "error", "error": "Le SDK Python 'anthropic' n'est pas installé dans l'add-on."}
            return
        client = self._client()

        chosen_model = model if (model and model != "default" and model.startswith("claude-")) else self.default_model
        yield {"type": "status", "message": f"Connexion à Claude ({chosen_model})..."}
        yield {"type": "init", "conversation_id": conversation_id or "default"}

        def cancelled() -> bool:
            return bool(cancel_event and getattr(cancel_event, "is_set", lambda: False)())

        tools = _claude_tools(chosen_model)
        request: Dict[str, Any] = {
            "model": chosen_model,
            "max_tokens": _MAX_TOKENS,
            "system": build_system_prompt(pre_prompt, [t["name"] for t in tools]) + "\n\n" + CODE_EXECUTION_HINT,
            "tools": tools,
            # Caches the stable prefix (tools + system + earlier turns) automatically.
            "cache_control": {"type": "ephemeral"},
        }
        if effort in _EFFORTS:
            request["output_config"] = {"effort": effort}
        if conversation_id:
            with self._containers_lock:
                known = self._containers.get(conversation_id)
            if known:
                # Same sandbox as earlier in the conversation: its files are still there.
                request["container"] = known
        if chosen_model in _FALLBACK_MODELS:
            # On a safety refusal, the API re-runs the request on a fallback model.
            request["betas"] = [_FALLBACK_BETA]
            request["fallbacks"] = "default"

        uploaded: Dict[str, str] = {}
        if files:
            yield {"type": "status", "message": "Envoi des fichiers dans le bac à sable de Claude..."}
            uploaded = self._upload_files(client, files)
        messages: List[Dict[str, Any]] = history_to_messages(history)
        user_index = len(messages)
        messages.append({"role": "user", "content": claude_user_content(prompt, images, files, uploaded)})
        # Native PDF / sandbox copies can be refused (format, size): then fall back to their text, once.
        files_fallback = bool(files)
        full_text = ""
        usage_total: Dict[str, int] = {}
        step_counter = 0
        json_retries = 0
        start = time.time()

        rounds = 0
        pauses = 0
        while rounds < _MAX_TOOL_ROUNDS:
            if cancelled():
                yield {"type": "cancelled", "message": "Génération interrompue par l'utilisateur"}
                return
            try:
                with client.beta.messages.stream(messages=messages, timeout=timeout, **request) as stream:
                    for event in stream:
                        if cancelled():
                            yield {"type": "cancelled", "message": "Génération interrompue par l'utilisateur"}
                            return
                        if event.type == "text":
                            full_text += event.text
                            yield {"type": "text_delta", "delta": event.text}
                    final = stream.get_final_message()
                json_retries = 0
            except ValueError as err:
                # Tool input JSON the SDK could not parse at all: re-issue the turn (bounded).
                json_retries += 1
                logger.warning("Unparseable tool input from Claude (%s), retry %d", err, json_retries)
                if json_retries > _MAX_JSON_RETRIES:
                    yield {"type": "error", "error": "Réponse d'outil illisible renvoyée par Claude."}
                    return
                continue
            except Exception as err:
                if files_fallback and anthropic is not None and isinstance(err, anthropic.BadRequestError):
                    logger.warning("Claude refused the attached files (%s), retrying with their text only", err)
                    files_fallback = False
                    messages[user_index] = {
                        "role": "user",
                        "content": claude_user_content(prompt, images, files, None, native_pdf=False),
                    }
                    continue
                if request.get("container") and self._is_container_error(err, anthropic):
                    # Expired sandbox (30 days): start again in a new one.
                    logger.info("Code execution container %s unusable, starting a new one", request["container"])
                    request.pop("container")
                    self._remember_container(conversation_id, None)
                    continue
                yield {"type": "error", "error": self._describe_error(err, anthropic)}
                return

            container = getattr(final, "container", None)
            if getattr(container, "id", None):
                # Pass it back on the next requests (tool rounds, pause_turn, later turns).
                request["container"] = container.id
                self._remember_container(conversation_id, container.id)

            rounds += 1
            for key, value in _usage_dict(final.usage).items():
                usage_total[key] = usage_total.get(key, 0) + value

            if final.stop_reason == "refusal":
                if not full_text:
                    msg = "Claude a refusé de répondre à cette demande."
                    full_text = msg
                    yield {"type": "text_delta", "delta": msg}
                break

            web_events, step_counter = _server_tool_events(final.content, step_counter)
            for ev in web_events:
                yield ev

            if final.stop_reason == "pause_turn" and pauses < _MAX_PAUSE_TURNS:
                # Long server-side loop (web, code): send the turn back as-is, the API resumes it.
                pauses += 1
                rounds -= 1
                messages.append({"role": "assistant", "content": final.content})
                continue

            tool_uses = [b for b in final.content if getattr(b, "type", None) == "tool_use"]
            if not tool_uses:
                break
            if final.stop_reason == "max_tokens":
                yield {"type": "error", "error": "Réponse tronquée (limite de tokens atteinte) pendant un appel d'outil."}
                return

            # Pass the assistant turn back unchanged (thinking blocks included).
            messages.append({"role": "assistant", "content": final.content})
            results = []
            for block in tool_uses:
                args = block.input
                if not _valid_tool_input(block.name, args):
                    results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "is_error": True,
                        "content": json.dumps({"INVALID_JSON": json.dumps(args, ensure_ascii=False)}),
                    })
                    continue
                step_counter += 1
                yield {"type": "tool_start", "tool": block.name, "parameters": args, "step_index": step_counter}
                t0 = time.time()
                output = execute_ha_tool(block.name, args)
                output_str = json.dumps(output, ensure_ascii=False)
                yield {
                    "type": "tool_end",
                    "tool": block.name,
                    "duration": time.time() - t0,
                    "output": output_str,
                    "step_index": step_counter,
                }
                result: Dict[str, Any] = {"type": "tool_result", "tool_use_id": block.id, "content": output_str}
                if isinstance(output, dict) and output.get("error"):
                    result["is_error"] = True
                results.append(result)
            # All results of one turn go back in a single user message.
            messages.append({"role": "user", "content": results})

        yield {
            "type": "done",
            "response": full_text,
            "duration_seconds": time.time() - start,
            "usage": {**usage_total, "model": chosen_model} if usage_total else usage_total,
        }

    @staticmethod
    def _is_container_error(err: Exception, anthropic: Any) -> bool:
        if anthropic is None or not isinstance(err, anthropic.APIStatusError):
            return False
        return err.status_code in (400, 404) and "container" in str(getattr(err, "message", err)).lower()

    @staticmethod
    def _describe_error(err: Exception, anthropic: Any) -> str:
        if anthropic is not None:
            if isinstance(err, anthropic.AuthenticationError):
                return "Clé API Anthropic invalide ou révoquée."
            if isinstance(err, anthropic.RateLimitError):
                return "Limite de débit de l'API Anthropic atteinte, réessayez dans un instant."
            if isinstance(err, anthropic.NotFoundError):
                return "Modèle Claude introuvable pour cette clé."
            if isinstance(err, anthropic.APIStatusError):
                return f"Erreur de l'API Anthropic ({err.status_code}) : {err.message}"
            if isinstance(err, anthropic.APIConnectionError):
                return "Impossible de joindre l'API Anthropic (réseau)."
        logger.exception("Unexpected Claude error: %s", err)
        return f"Erreur Claude : {err}"
