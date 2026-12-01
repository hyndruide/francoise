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
from collections import deque
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("chassitant.providers.ha_mcp")

MCP_PROTOCOL_VERSION = "2025-06-18"
# ha-mcp imports a lot of Python: on a Raspberry Pi / HA Green it can take well
# over a minute to answer "initialize" (75 s measured on a user's box).
START_TIMEOUT = 300.0
LIST_TIMEOUT = 60.0
TURN_WAIT = 20.0  # how long a chat turn waits for ha-mcp still starting
CALL_TIMEOUT = 90.0
MAX_RESULT_CHARS = 20000
RETRY_AFTER = 60.0  # after a failed start, retry in the background no sooner than this

# Exposed ha-mcp tools, in a fixed order (stable prompt prefix for caching),
# with the description sent to the model.
# Tools in the default "eco" profile.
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

# Extra tools in "full" mode (UI setting "Profil d'outils MCP"): deletions,
# templates, Lovelace docs, deep search. About 2-3k more tokens per request.
FULL_EXTRA_TOOLS: Dict[str, str] = {
    "ha_config_remove_automation": "Supprime définitivement une automatisation (identifier). Demande confirmation à l'utilisateur avant.",
    "ha_config_remove_script": "Supprime définitivement un script (script_id). Demande confirmation à l'utilisateur avant.",
    "ha_config_remove_helper": "Supprime définitivement une entrée (helper_type + helper_id). Demande confirmation à l'utilisateur avant.",
    "ha_config_delete_dashboard": "Supprime définitivement un tableau de bord (url_path). Demande confirmation à l'utilisateur avant.",
    "ha_config_update_dashboard_metadata": "Change le titre, l'icône ou la visibilité dans la barre latérale d'un tableau de bord.",
    "ha_eval_template": "Évalue un template Jinja2 Home Assistant (pour tester un template avant de l'utiliser).",
    "ha_get_card_types": "Liste les types de cartes Lovelace disponibles.",
    "ha_get_card_documentation": "Documentation d'un type de carte Lovelace (card_type, ex. 'tile', 'grid').",
    "ha_get_dashboard_guide": "Guide complet de construction des tableaux de bord (vues, sections, cartes, pièges).",
    "ha_deep_search": "Recherche approfondie dans les entités, zones, automatisations et scripts (contenu compris).",
    "ha_get_logbook": "Historique des événements (journal) d'une entité ou de la maison sur une période.",
}

MODES = ("eco", "full")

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
        self.stderr_tail: "deque[str]" = deque(maxlen=15)
        self._stderr_thread: Optional[threading.Thread] = None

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
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env=self.env,
                bufsize=1,
            )
            threading.Thread(target=self._read_loop, args=(self._proc,), daemon=True).start()
            self._stderr_thread = threading.Thread(target=self._drain_stderr, args=(self._proc,), daemon=True)
            self._stderr_thread.start()
            started = time.time()
            self._request("initialize", {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "francoise", "version": "1"},
            }, START_TIMEOUT)
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            logger.info("ha-mcp ready in %.1f s", time.time() - started)

    def _drain_stderr(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            line = line.strip()
            if line and not line.startswith(("│", "╭", "╰")):  # skip the FastMCP banner box
                self.stderr_tail.append(line[:300])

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
        return list(self._request("tools/list", {}, LIST_TIMEOUT).get("tools") or [])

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
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=2)  # keep the last error lines for the log
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass


# --------------------------------------------------------------------------- #
_client: Optional[McpStdioClient] = None
_server_tools: Optional[List[Dict[str, Any]]] = None  # tools/list of the running ha-mcp
_defs_cache: Dict[str, List[Dict[str, Any]]] = {}  # mode -> definitions (stable for caching)
_mode: Optional[str] = None
_defs_lock = threading.Lock()
_last_failure = 0.0
_loader: Optional[threading.Thread] = None
_loaded = threading.Event()


def _read_mode_from_config() -> str:
    for path in ("/data/chassitant_config.json", os.path.expanduser("~/chassitant_config.json")):
        try:
            with open(path, encoding="utf-8") as f:
                mode = str(json.load(f).get("mcp_mode", "eco")).strip().lower()
            return mode if mode in MODES else "eco"
        except (OSError, ValueError, AttributeError):
            continue
    return "eco"


def get_mode() -> str:
    """Tool profile from the UI setting ("eco" by default)."""
    global _mode
    if _mode is None:
        _mode = _read_mode_from_config()
    return _mode


def set_mode(mode: str) -> None:
    """Apply a new tool profile right away (next chat turn), no restart needed."""
    global _mode
    _mode = "full" if str(mode).strip().lower() == "full" else "eco"
    logger.info("ha-mcp tool profile for the API-key providers: %s", _mode)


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
        # The tool selection is done here per profile, not by the agy eco list
        # (which would hide the helper tools).
        "DISABLED_TOOLS": "ha_get_overview,ha_get_automation_traces,ha_get_camera_image",
        # FastMCP: skip the PyPI update check and the banner at startup.
        "FASTMCP_CHECK_FOR_UPDATES": "off",
        "FASTMCP_SHOW_CLI_BANNER": "false",
    })
    _client = McpStdioClient(command, env)
    return _client


def tools_for_mode(mode: str) -> Dict[str, str]:
    return {**CONFIG_TOOLS, **FULL_EXTRA_TOOLS} if mode == "full" else dict(CONFIG_TOOLS)


def build_definitions(server_tools: List[Dict[str, Any]], mode: str = "eco") -> List[Dict[str, Any]]:
    """OpenAI-style function definitions for the curated tools ha-mcp actually serves."""
    by_name = {t.get("name"): t for t in server_tools}
    defs = []
    for name, description in tools_for_mode(mode).items():
        tool = by_name.get(name)
        if not tool:
            continue
        params = simplify_schema(tool.get("inputSchema") or {"type": "object", "properties": {}})
        params["type"] = "object"
        params.setdefault("properties", {})
        defs.append({"type": "function", "function": {"name": name, "description": description, "parameters": params}})
    return defs


def _load_definitions() -> None:
    """Start ha-mcp and read its tools (runs in a background thread)."""
    global _server_tools, _last_failure
    try:
        client = _get_client()
        if client is None:
            return
        try:
            server_tools = client.list_tools()
        except Exception as err:
            client.close()
            tail = " | ".join(client.stderr_tail) or "aucune sortie d'erreur"
            logger.warning("ha-mcp tools unavailable: %s (ha-mcp: %s)", err, tail)
            _last_failure = time.time()
            return
        _server_tools = server_tools
        defs = get_config_tool_definitions()
        logger.info("ha-mcp configuration tools enabled (%s): %s", get_mode(), ", ".join(d["function"]["name"] for d in defs))
    finally:
        _loaded.set()


def _start_loading() -> threading.Event:
    """Start a background load unless one is running or failed recently; return its event."""
    global _loaded, _loader
    with _defs_lock:
        running = _loader is not None and _loader.is_alive()
        if not running and _server_tools is None and time.time() - _last_failure >= RETRY_AFTER:
            _loaded = threading.Event()
            _loader = threading.Thread(target=_load_definitions, daemon=True, name="ha-mcp-loader")
            _loader.start()
        return _loaded


def get_config_tool_definitions(wait: float = 0.0) -> List[Dict[str, Any]]:
    """Curated ha-mcp tools, or [] while ha-mcp is starting or unavailable.

    Never blocks longer than ``wait`` seconds: a slow ha-mcp start must not hold
    up a chat turn. Once loaded, the list is cached for the process lifetime.
    """
    if _server_tools is None:
        event = _start_loading()
        if wait > 0:
            event.wait(wait)
        if _server_tools is None:
            return []
    mode = get_mode()
    if mode not in _defs_cache:
        _defs_cache[mode] = build_definitions(_server_tools, mode)
    return _defs_cache[mode]


def is_config_tool(name: str) -> bool:
    """A curated ha-mcp tool of either profile (routing). Profile checks happen at execution."""
    return name in CONFIG_TOOLS or name in FULL_EXTRA_TOOLS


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
    if name not in tools_for_mode(get_mode()):
        return {"error": f"{name} n'est disponible qu'en mode Complet (Paramètres → Profil d'outils MCP)."}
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
    _start_loading()
