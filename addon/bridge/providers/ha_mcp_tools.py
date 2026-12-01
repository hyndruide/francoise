"""Home Assistant configuration tools for the API-key providers, served by ha-mcp.

agy and Codex talk to ha-mcp directly. The API-key providers (Claude, Gemini,
Groq, OpenRouter, Ollama, custom) only had read/control tools; this module
starts ha-mcp once (MCP over stdio) and exposes a curated set of its write
tools: automations, scripts, helpers and dashboards. Deletions are left out.

Tool schemas come from the running ha-mcp (so they follow its version), are
simplified for picky backends (Gemini, Groq), and get short French
descriptions that do not point to tools the model does not have.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("chassitant.providers.ha_mcp")

MCP_PROTOCOL_VERSION = "2025-06-18"
START_TIMEOUT = 60.0
CALL_TIMEOUT = 90.0
MAX_RESULT_CHARS = 20000
RETRY_AFTER = 300.0  # after a failed start, don't make every turn wait on ha-mcp

# Exposed ha-mcp tools, in a fixed order (stable prompt prefix for caching),
# with the description sent to the model.
CONFIG_TOOLS: Dict[str, str] = {
    "ha_config_get_automation": "Lit la configuration complète d'une automatisation existante (identifier = entity_id ou id).",
    "ha_config_set_automation": (
        "Crée une automatisation (sans identifier) ou remplace celle indiquée par identifier. "
        "config = objet avec alias, trigger (liste), condition (liste, optionnel), action (liste), mode. "
        "Clés au singulier obligatoires. Exemple : {\"alias\": \"Volets au coucher du soleil\", "
        "\"trigger\": [{\"platform\": \"sun\", \"event\": \"sunset\"}], "
        "\"action\": [{\"service\": \"cover.close_cover\", \"target\": {\"entity_id\": \"cover.salon\"}}]}."
    ),
    "ha_config_get_script": "Lit la configuration complète d'un script existant (script_id sans le préfixe 'script.').",
    "ha_config_set_script": (
        "Crée ou remplace un script. script_id en snake_case sans 'script.', config = objet avec alias, "
        "sequence (liste d'actions), et optionnellement description, icon, mode, fields."
    ),
    "ha_config_list_helpers": "Liste les entrées (helpers) d'un type : input_boolean, input_number, input_select, input_text, input_datetime, input_button.",
    "ha_config_set_helper": (
        "Crée une entrée (helper) ou modifie celle indiquée par helper_id : interrupteur virtuel (input_boolean), "
        "nombre/curseur (input_number), liste (input_select avec options), texte, date/heure, bouton."
    ),
    "ha_config_list_dashboards": "Liste les tableaux de bord (dashboards) Lovelace existants.",
    "ha_config_get_dashboard": "Lit la configuration d'un tableau de bord (vues et cartes). Sans url_path : le tableau de bord par défaut.",
    "ha_config_set_dashboard": (
        "Crée un tableau de bord ou remplace sa configuration (url_path avec un tiret, ex. 'maison-volets'). "
        "Pour modifier un tableau existant, lis-le d'abord avec ha_config_get_dashboard puis renvoie la configuration "
        "complète modifiée. config = {\"views\": [{\"title\": ..., \"path\": ..., \"cards\": [...]}]}."
    ),
}

_DROP_KEYS = {"default", "title", "additionalProperties", "examples", "$schema"}


def simplify_schema(schema: Any) -> Any:
    """Flatten anyOf/nullable unions and drop keys some OpenAI-compatible backends reject."""
    if isinstance(schema, list):
        return [simplify_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    schema = dict(schema)
    union = schema.pop("anyOf", None) or schema.pop("oneOf", None)
    if union:
        options = [o for o in union if isinstance(o, dict) and o.get("type") != "null"]
        # Prefer structured types: an object/array the model can write directly
        # beats the "or a JSON string" alternative.
        rank = {"object": 0, "array": 1}
        options.sort(key=lambda o: rank.get(o.get("type"), 2))
        if options:
            chosen = dict(options[0])
            if "description" in schema:
                chosen["description"] = schema["description"]
            schema = {**{k: v for k, v in schema.items() if k != "description"}, **chosen}
    if isinstance(schema.get("type"), list):
        types = [t for t in schema["type"] if t != "null"]
        schema["type"] = types[0] if types else "string"
    if schema.get("type") == "array" and "items" not in schema:
        schema["items"] = {"type": "string"}
    out = {k: simplify_schema(v) for k, v in schema.items() if k not in _DROP_KEYS}
    if "description" in out and isinstance(out["description"], str):
        out["description"] = out["description"][:300]
    return out


class McpStdioClient:
    """Minimal synchronous MCP client over a long-lived stdio subprocess."""

    def __init__(self, command: List[str], env: Dict[str, str]) -> None:
        self.command = command
        self.env = env
        self._proc: Optional[subprocess.Popen] = None
        self._pending: Dict[int, "queue.Queue[Dict[str, Any]]"] = {}
        self._next_id = 0
        self._lock = threading.Lock()  # protects ids, pending and stdin writes
        self._start_lock = threading.Lock()

    # ------------------------------------------------------------------ #
    def _alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _ensure_started(self) -> None:
        with self._start_lock:
            if self._alive():
                return
            logger.info("Starting %s for the API-key providers", self.command[0])
            self._proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                env=self.env,
                bufsize=1,
            )
            threading.Thread(target=self._read_loop, args=(self._proc,), daemon=True).start()
            self._request("initialize", {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "francoise", "version": "1"},
            }, START_TIMEOUT)
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _read_loop(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if "method" in msg and "id" in msg:
                # Server -> client request (roots, sampling...): not supported.
                self._send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "Not supported"}})
                continue
            waiter = self._pending.get(msg.get("id"))  # type: ignore[arg-type]
            if waiter is not None:
                waiter.put(msg)
        # Process ended: wake every waiter.
        for waiter in list(self._pending.values()):
            waiter.put({"error": {"message": "ha-mcp s'est arrêté"}})

    def _send(self, msg: Dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise RuntimeError("ha-mcp non démarré")
        with self._lock:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

    def _request(self, method: str, params: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        with self._lock:
            self._next_id += 1
            req_id = self._next_id
            waiter: "queue.Queue[Dict[str, Any]]" = queue.Queue()
            self._pending[req_id] = waiter
        try:
            self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            try:
                msg = waiter.get(timeout=timeout)
            except queue.Empty:
                raise TimeoutError(f"ha-mcp n'a pas répondu à {method} en {int(timeout)} s")
        finally:
            self._pending.pop(req_id, None)
        if "error" in msg:
            raise RuntimeError(msg["error"].get("message") or str(msg["error"]))
        return msg.get("result") or {}

    # ------------------------------------------------------------------ #
    def list_tools(self) -> List[Dict[str, Any]]:
        self._ensure_started()
        return list(self._request("tools/list", {}, START_TIMEOUT).get("tools") or [])

    def call_tool(self, name: str, arguments: Dict[str, Any], timeout: float = CALL_TIMEOUT) -> Dict[str, Any]:
        self._ensure_started()
        return self._request("tools/call", {"name": name, "arguments": arguments}, timeout)

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        for stream in (proc.stdin, proc.stdout):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass


# --------------------------------------------------------------------------- #
_client: Optional[McpStdioClient] = None
_definitions: Optional[List[Dict[str, Any]]] = None
_defs_lock = threading.Lock()
_last_failure = 0.0


def _ha_mcp_command() -> Optional[List[str]]:
    binary = shutil.which("ha-mcp") or ("/usr/local/bin/ha-mcp" if os.path.isfile("/usr/local/bin/ha-mcp") else None)
    return [binary] if binary else None


def _get_client() -> Optional[McpStdioClient]:
    global _client
    if _client is not None:
        return _client
    command = _ha_mcp_command()
    if not command:
        return None
    from bridge.providers.ha_tools import get_base_url, get_token

    token = get_token()
    if not token:
        return None
    env = dict(os.environ)
    env.update({
        "HOMEASSISTANT_URL": get_base_url(),
        "HOMEASSISTANT_TOKEN": token,
        "ENABLE_MANDATORY_BPS": "false",
        "ENABLE_STRICT_MANDATORY_BPS": "false",
    })
    _client = McpStdioClient(command, env)
    return _client


def build_definitions(server_tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """OpenAI-style function definitions for the curated tools ha-mcp actually serves."""
    by_name = {t.get("name"): t for t in server_tools}
    defs = []
    for name, description in CONFIG_TOOLS.items():
        tool = by_name.get(name)
        if not tool:
            continue
        params = simplify_schema(tool.get("inputSchema") or {"type": "object", "properties": {}})
        params["type"] = "object"
        params.setdefault("properties", {})
        defs.append({"type": "function", "function": {"name": name, "description": description, "parameters": params}})
    return defs


def get_config_tool_definitions() -> List[Dict[str, Any]]:
    """Curated ha-mcp tools, or [] when ha-mcp or the HA token is unavailable (cached once found)."""
    global _definitions, _last_failure
    if _definitions is not None:
        return _definitions
    if time.time() - _last_failure < RETRY_AFTER:
        return []
    with _defs_lock:
        if _definitions is not None:
            return _definitions
        client = _get_client()
        if client is None:
            return []
        try:
            defs = build_definitions(client.list_tools())
        except Exception as err:
            logger.warning("ha-mcp tools unavailable: %s", err)
            _last_failure = time.time()
            client.close()
            return []
        logger.info("ha-mcp configuration tools enabled: %s", ", ".join(d["function"]["name"] for d in defs))
        _definitions = defs
        return defs


def is_config_tool(name: str) -> bool:
    return name in CONFIG_TOOLS


def _parse_result(result: Dict[str, Any]) -> Any:
    if result.get("structuredContent") is not None:
        data: Any = result["structuredContent"]
    else:
        texts = [c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text"]
        joined = "\n".join(texts)
        try:
            data = json.loads(joined)
        except ValueError:
            data = {"result": joined}
    if result.get("isError"):
        return {"error": data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)[:MAX_RESULT_CHARS]}
    raw = json.dumps(data, ensure_ascii=False)
    if len(raw) > MAX_RESULT_CHARS:
        return {"result": raw[:MAX_RESULT_CHARS], "note": "Résultat tronqué."}
    return data if isinstance(data, dict) else {"result": data}


def execute_config_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    client = _get_client()
    if client is None:
        return {"error": "ha-mcp indisponible (binaire ou jeton Home Assistant manquant)."}
    # Drop explicit nulls: the model sometimes fills every optional field with null.
    args = {k: v for k, v in (arguments or {}).items() if v is not None}
    try:
        return _parse_result(client.call_tool(name, args))
    except Exception as err:
        logger.error("ha-mcp %s failed: %s", name, err)
        return {"error": str(err)}


def warm_up() -> None:
    """Start ha-mcp in the background so the first chat turn does not wait for it."""
    threading.Thread(target=get_config_tool_definitions, daemon=True, name="ha-mcp-warmup").start()
