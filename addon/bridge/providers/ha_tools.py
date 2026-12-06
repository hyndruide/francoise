"""Home Assistant Tools for OpenAI-compatible LLM providers.

Executes actions against Home Assistant Core REST API using SUPERVISOR_TOKEN
or custom Long-Lived Access Token.
"""

from __future__ import annotations

import json
import logging
import os
import unicodedata
import urllib.request
import urllib.error
from pathlib import Path
from typing import Any, Dict, List, Optional

from bridge.providers.ha_admin_tools import ADMIN_TOOL_DEFINITIONS, execute_admin_tool, is_admin_tool
from bridge.providers.docs_tools import DOCS_TOOL_DEFINITIONS, execute_docs_tool, is_docs_tool
from bridge.providers.ha_history_tools import HISTORY_TOOL_DEFINITIONS, execute_history_tool, is_history_tool
from bridge.providers.ha_mcp_tools import TURN_WAIT, execute_config_tool, get_config_tool_definitions, get_mode, is_config_tool
from bridge.providers.notes_tools import NOTES_TOOL_NAME, get_notes_tool_definitions, update_notes
from bridge.providers.web_tools import WEB_TOOL_NAMES, execute_web_tool

logger = logging.getLogger("chassitant.providers.ha_tools")


def get_token() -> Optional[str]:
    """Retrieve SUPERVISOR_TOKEN or custom token."""
    token = os.getenv("SUPERVISOR_TOKEN") or os.getenv("HOMEASSISTANT_TOKEN")
    if token and token.strip():
        return token.strip()

    s6_paths = [
        Path("/var/run/s6/container_environment/SUPERVISOR_TOKEN"),
        Path("/run/s6/container_environment/SUPERVISOR_TOKEN"),
        Path("/var/run/s6-rc/container_environment/SUPERVISOR_TOKEN"),
        Path("/run/s6-rc/container_environment/SUPERVISOR_TOKEN"),
    ]
    for p in s6_paths:
        if p.is_file():
            try:
                val = p.read_text(encoding="utf-8").strip()
                if val:
                    return val
            except Exception:
                pass
    return None


def get_base_url() -> str:
    """Retrieve Home Assistant Core base URL."""
    url = os.getenv("HOMEASSISTANT_URL")
    if url and url.strip():
        return url.strip().rstrip("/")

    s6_paths = [
        Path("/var/run/s6/container_environment/HOMEASSISTANT_URL"),
        Path("/run/s6/container_environment/HOMEASSISTANT_URL"),
    ]
    for p in s6_paths:
        if p.is_file():
            try:
                val = p.read_text(encoding="utf-8").strip()
                if val:
                    return val.rstrip("/")
            except Exception:
                pass

    return "http://supervisor/core"


def service_result(res: Any) -> Dict[str, Any]:
    """What a service call really confirmed: the states it changed, or a warning that none changed yet."""
    changed = res.get("changed_states", res) if isinstance(res, dict) else res
    states = [
        {"entity_id": s.get("entity_id"), "state": s.get("state")}
        for s in (changed if isinstance(changed, list) else []) if isinstance(s, dict)
    ]
    out: Dict[str, Any] = {"success": True, "changed_states": states[:20]}
    if isinstance(res, dict) and res.get("service_response") is not None:
        out["service_response"] = res["service_response"]
    if not states:
        out["note"] = (
            "Commande acceptée par Home Assistant, mais aucun changement d'état confirmé pour l'instant. "
            "Ne dis pas que c'est fait : vérifie avec ha_get_state (les appareils cloud comme Cozytouch "
            "peuvent mettre plusieurs minutes), ou annonce que la commande est envoyée et en attente."
        )
    return out


MAX_CONTEXT_CHARS = 16000
MAX_SEARCH_RESULTS = 30


def _fold(text: str) -> str:
    """Lowercase, strip accents and turn '_' / '.' into spaces for matching."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return text.replace("_", " ").replace(".", " ")


def entity_matches(query: str, entity_id: str, name: str) -> bool:
    """Every word of the query appears in the entity id or name (accents ignored)."""
    haystack = _fold(entity_id) + " " + _fold(name)
    return all(word in haystack for word in _fold(query).split())


def get_ha_context_snippet() -> str:
    """Read HA_CONTEXT.md if present to provide pre-indexed knowledge."""
    candidates = [
        Path("/data/HA_CONTEXT.md"),
        Path("/app/HA_CONTEXT.md"),
        Path(__file__).resolve().parent.parent.parent / "HA_CONTEXT.md",
    ]
    for c in candidates:
        if c.is_file():
            try:
                content = c.read_text(encoding="utf-8").strip()
                if content:
                    # ~4k tokens max: the generated inventory is usually well below.
                    return content[:MAX_CONTEXT_CHARS]
            except Exception:
                pass
    return ""


# Standard OpenAI Tool definitions for Home Assistant
HA_TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "ha_get_state",
            "description": "Obtient l'état et les attributs d'une entité Home Assistant précise (ex: 'climate.salon', 'cover.volet_chambre', 'sensor.temperature').",
            "parameters": {
                "type": "object",
                "properties": {
                    "entity_id": {
                        "type": "string",
                        "description": "L'identifiant exact de l'entité (ex: 'light.salon', 'cover.salon').",
                    }
                },
                "required": ["entity_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ha_call_service",
            "description": "Exécute une action ou un service sur des appareils Home Assistant (ex: allumer une lumière, ouvrir un volet, régler un thermostat).",
            "parameters": {
                "type": "object",
                "properties": {
                    "domain": {
                        "type": "string",
                        "description": "Le domaine du service (ex: 'light', 'cover', 'climate', 'switch').",
                    },
                    "service": {
                        "type": "string",
                        "description": "L'action à exécuter (ex: 'turn_on', 'turn_off', 'open_cover', 'close_cover', 'set_temperature').",
                    },
                    "service_data": {
                        "type": "object",
                        "description": "Paramètres de l'action (ex: {'entity_id': 'light.salon'} ou {'entity_id': 'climate.salon', 'temperature': 21}).",
                    },
                },
                "required": ["domain", "service"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ha_search",
            "description": (
                "Recherche des entités Home Assistant par domaine et/ou mots-clés (accents ignorés, tous les mots doivent "
                "correspondre). À n'utiliser QUE pour une entité absente de l'inventaire du prompt système."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "domain": {
                        "type": "string",
                        "description": "Filtrer par domaine (ex: 'cover', 'light', 'climate', 'sensor').",
                    },
                    "query": {
                        "type": "string",
                        "description": "Un ou deux mots-clés courts (ex: 'salon', 'bibliotheque temperature').",
                    },
                },
            },
        },
    },
]


def get_tool_definitions() -> List[Dict[str, Any]]:
    """Home Assistant tools: read/control ones, history/statistics + ha-mcp configuration tools when available,
    and the administration tools (integrations, registries, logs, Zigbee2MQTT) in the full profile."""
    admin = ADMIN_TOOL_DEFINITIONS if get_mode() == "full" else []
    return (HA_TOOL_DEFINITIONS + HISTORY_TOOL_DEFINITIONS + get_notes_tool_definitions() + DOCS_TOOL_DEFINITIONS
            + get_config_tool_definitions(wait=TURN_WAIT) + admin)


def execute_ha_tool(tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Execute a Home Assistant tool call against Core REST API (web tools are delegated)."""
    if tool_name in WEB_TOOL_NAMES:
        return execute_web_tool(tool_name, arguments)
    if is_config_tool(tool_name):
        return execute_config_tool(tool_name, arguments)
    if tool_name == NOTES_TOOL_NAME:
        return update_notes(arguments or {})
    if is_docs_tool(tool_name):
        return execute_docs_tool(tool_name, arguments)
    token = get_token()
    base_url = get_base_url()

    if not token:
        return {"error": "Jeton Home Assistant non disponible (SUPERVISOR_TOKEN requis)."}
    if is_history_tool(tool_name):
        return execute_history_tool(tool_name, arguments, base_url, token)
    if is_admin_tool(tool_name):
        return execute_admin_tool(tool_name, arguments, base_url, token)

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    try:
        if tool_name == "ha_get_state":
            entity_id = arguments.get("entity_id", "").strip()
            if not entity_id:
                return {"error": "entity_id requis"}
            url = f"{base_url}/api/states/{entity_id}"
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return {
                    "entity_id": data.get("entity_id"),
                    "state": data.get("state"),
                    "attributes": data.get("attributes", {}),
                    "last_changed": data.get("last_changed"),
                }

        elif tool_name == "ha_call_service":
            domain = arguments.get("domain", "").strip()
            service = arguments.get("service", "").strip()
            data = arguments.get("service_data", {})
            if not domain or not service:
                return {"error": "domain et service sont requis"}

            url = f"{base_url}/api/services/{domain}/{service}"
            body = json.dumps(data).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            return service_result(res)

        elif tool_name == "ha_search":
            domain_filter = (arguments.get("domain") or "").strip().lower()
            query_filter = (arguments.get("query") or "").strip()

            url = f"{base_url}/api/states"
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as resp:
                states = json.loads(resp.read().decode("utf-8"))

            matched = []
            for st in states:
                eid = st.get("entity_id", "")
                name = st.get("attributes", {}).get("friendly_name", "")
                dom = eid.split(".")[0] if "." in eid else ""

                if domain_filter and dom != domain_filter:
                    continue
                if query_filter and not entity_matches(query_filter, eid, name):
                    continue

                matched.append({
                    "entity_id": eid,
                    "name": name,
                    "state": st.get("state"),
                })
            total = len(matched)
            result: Dict[str, Any] = {"count": total, "entities": matched[:MAX_SEARCH_RESULTS]}
            if total > MAX_SEARCH_RESULTS:
                result["note"] = f"{total} résultats, {MAX_SEARCH_RESULTS} affichés : précise la recherche."
            elif total == 0:
                result["note"] = "Aucun résultat : essaie un seul mot-clé ou seulement le domaine."
            return result

        else:
            return {"error": f"Outil inconnu : {tool_name}"}

    except urllib.error.HTTPError as http_err:
        try:
            err_body = http_err.read().decode("utf-8")
        except Exception:
            err_body = str(http_err)
        logger.error("HTTP error executing %s: %s", tool_name, err_body)
        return {"error": f"Erreur Home Assistant ({http_err.code}): {err_body}"}
    except Exception as ex:
        logger.error("Exception executing %s: %s", tool_name, ex)
        return {"error": str(ex)}
