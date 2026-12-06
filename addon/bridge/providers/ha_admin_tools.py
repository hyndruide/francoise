"""Advanced Home Assistant administration tools for the API-key providers.

Offered in the "full" tool profile only (Paramètres → Profil d'outils MCP):

- Integrations (config entries): list, details (secrets masked), the options
  flow driven step by step (``Configurer`` in the UI), reload. Deletion is not
  exposed, and ``.storage`` is only ever read, never written.
- Registries: entities, devices and areas (list and update).
- Diagnostics: the services of a domain with their fields, the error log.
- Zigbee2MQTT through Home Assistant's MQTT integration (WebSocket
  ``mqtt/subscribe`` + ``mqtt.publish``): bridge info, devices, one device's
  exposes/options/reporting, and bridge requests (options, OTA, reporting).

Results are compacted and bounded so they fit in a tool result. agy and Codex
get the equivalent tools from ha-mcp in its full profile.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

from bridge.providers import ha_history_tools as hist

logger = logging.getLogger("chassitant.providers.ha_admin")

HTTP_TIMEOUT = 30
MAX_RESULT_CHARS = 20000
MAX_LIST = 50  # entries, entities, devices per answer
MAX_LOG_LINES = 300
MAX_LOG_ENTRIES = 50
Z2M_TIMEOUT = 10.0
MASK = "***"
SECRET_MARKERS = ("password", "passwd", "token", "secret", "api_key", "apikey", "private_key", "network_key",
                  "credential")
# Zigbee2MQTT requests left to its own UI: they remove, reset, restart or rewrite the bridge configuration.
Z2M_REFUSED = ("restart", "backup", "options", "touchlink/factory_reset", "install_code/add")

ADMIN_TOOL_NAMES = (
    "ha_config_list_entries", "ha_config_get_entry", "ha_config_options_flow", "ha_config_reload_entry",
    "ha_registry_list_entities", "ha_registry_update_entity", "ha_registry_list_devices",
    "ha_registry_update_device", "ha_registry_list_areas", "ha_registry_set_area",
    "ha_list_services", "ha_get_error_log", "ha_z2m_get", "ha_z2m_request",
)


def _fn(name: str, description: str, properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    params: Dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        params["required"] = required
    return {"type": "function", "function": {"name": name, "description": description, "parameters": params}}


_S = {"type": "string"}
_B = {"type": "boolean"}


def _p(kind: Dict[str, Any], description: str) -> Dict[str, Any]:
    return {**kind, "description": description}


ADMIN_TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    _fn("ha_config_list_entries",
        "Liste les intégrations configurées (config entries) : entry_id, domain, title, state, source, "
        "supports_options. Filtre par domaine ou mot-clé.",
        {"domain": _p(_S, "Domaine de l'intégration (ex. 'versatile_thermostat', 'overkiz', 'mqtt')."),
         "query": _p(_S, "Mot-clé dans le titre ou le domaine.")}),
    _fn("ha_config_get_entry",
        "Détail d'une intégration (entry_id) : état, data et options enregistrées (secrets masqués). Lecture seule : "
        "pour modifier, utilise ha_config_options_flow.",
        {"entry_id": _S}, ["entry_id"]),
    _fn("ha_config_options_flow",
        "Pilote pas à pas l'assistant « Configurer » d'une intégration (options flow). Sans flow_id : démarre avec "
        "entry_id et renvoie la première étape (champs, type, valeurs actuelles, choix possibles). Ensuite : flow_id + "
        "user_input (formulaire : seulement les champs à changer, les autres gardent leur valeur actuelle, null vide un "
        "champ ; champs d'une section dans un objet du nom de la section) ou flow_id + next_step_id (menu). "
        "abort=true annule sans rien enregistrer.",
        {"entry_id": _p(_S, "Pour démarrer un flow."),
         "flow_id": _p(_S, "Flow en cours."),
         "user_input": _p({"type": "object"}, "Valeurs de l'étape formulaire en cours."),
         "next_step_id": _p(_S, "Option choisie dans une étape menu."),
         "abort": _p(_B, "Annuler le flow.")}),
    _fn("ha_config_reload_entry", "Recharge une intégration (entry_id) pour appliquer une modification.",
        {"entry_id": _S}, ["entry_id"]),
    _fn("ha_registry_list_entities",
        "Registre des entités : entity_id, nom personnalisé et d'origine, intégration (platform), appareil, pièce, "
        "désactivée/masquée. Au moins un filtre conseillé.",
        {"domain": _p(_S, "Préfixe d'entity_id (ex. 'climate')."),
         "integration": _p(_S, "Intégration / platform (ex. 'overkiz', 'versatile_thermostat', 'mqtt')."),
         "area_id": _S, "device_id": _S,
         "query": _p(_S, "Mots-clés dans l'entity_id ou le nom.")}),
    _fn("ha_registry_update_entity",
        "Modifie une entité du registre : name (\"\" = nom d'origine), icon, area_id (\"\" = pièce de l'appareil), "
        "hidden, disabled, aliases, new_entity_id (casse les automatisations et cartes qui utilisent l'ancien : "
        "demande confirmation).",
        {"entity_id": _S, "name": _S, "icon": _p(_S, "ex. 'mdi:radiator'"), "area_id": _S,
         "hidden": _B, "disabled": _B,
         "aliases": _p({"type": "array", "items": {"type": "string"}}, "Alias pour Assist (remplace la liste)."),
         "new_entity_id": _S},
        ["entity_id"]),
    _fn("ha_registry_list_devices",
        "Registre des appareils : id, nom, fabricant, modèle, pièce, intégrations, nombre d'entités.",
        {"integration": _p(_S, "Domaine d'intégration (ex. 'overkiz', 'mqtt')."), "area_id": _S,
         "query": _p(_S, "Mots-clés dans le nom, le fabricant ou le modèle.")}),
    _fn("ha_registry_update_device",
        "Renomme un appareil (name_by_user, \"\" = nom d'origine), change sa pièce (area_id) ou le désactive.",
        {"device_id": _S, "name_by_user": _S, "area_id": _S, "disabled": _B}, ["device_id"]),
    _fn("ha_registry_list_areas", "Liste les pièces (area_id, nom, étage, alias).", {}),
    _fn("ha_registry_set_area",
        "Crée une pièce (sans area_id, name requis) ou modifie celle indiquée par area_id.",
        {"area_id": _S, "name": _S, "icon": _S, "floor_id": _S,
         "aliases": {"type": "array", "items": {"type": "string"}}}),
    _fn("ha_list_services",
        "Services disponibles. Sans domaine : les domaines et noms de services (filtrés par query). Avec domaine : "
        "chaque service avec ses champs (requis, type, choix, min/max) et sa cible.",
        {"domain": _p(_S, "ex. 'versatile_thermostat', 'climate', 'mqtt'."),
         "service": _p(_S, "Un seul service du domaine."),
         "query": _p(_S, "Mot-clé dans le nom du domaine ou du service.")}),
    _fn("ha_get_error_log",
        "Erreurs et avertissements récents de Home Assistant (regroupés, avec trace), filtrés par mot-clé "
        "(intégration, entité...). raw=true : dernières lignes du journal brut.",
        {"filter": _p(_S, "Mot-clé, ex. 'versatile_thermostat' ou 'overkiz'."),
         "lines": _p({"type": "integer"}, "Nombre d'entrées (30 par défaut) ou de lignes en raw (100 par défaut, 300 max)."),
         "raw": _B}),
    _fn("ha_z2m_get",
        "Zigbee2MQTT (via MQTT) : what='info' (version, coordinateur, configuration du bridge), 'devices' (liste), "
        "'device' (un appareil : exposes, options et leurs valeurs, reporting, bindings).",
        {"what": {"type": "string", "enum": ["info", "devices", "device"]},
         "device": _p(_S, "friendly_name ou adresse IEEE (what='device')."),
         "query": _p(_S, "Filtre de la liste (nom, modèle, fabricant)."),
         "base_topic": _p(_S, "Topic de base ('zigbee2mqtt' par défaut).")},
        ["what"]),
    _fn("ha_z2m_request",
        "Requête au bridge Zigbee2MQTT (topic <base>/bridge/request/<command>) et sa réponse. Ex. command="
        "'device/options' payload={'id': 'Salon TRV', 'options': {...}}, 'device/ota_update/check' {'id': ...}, "
        "'device/configure_reporting', 'device/rename', 'device/interview', 'permit_join'. Suppression, reset et "
        "configuration globale restent dans l'interface Z2M. Pour piloter un appareil, utilise ha_call_service.",
        {"command": _S, "payload": {"type": "object"}, "base_topic": _S,
         "timeout": _p({"type": "number"}, "Secondes (10 par défaut, 60 max).")},
        ["command"]),
]

ADMIN_TOOLS_HINT = (
    "Administration avancée (mode Complet) : tu peux lire et modifier la configuration des intégrations "
    "(ha_config_list_entries, ha_config_get_entry, ha_config_options_flow, ha_config_reload_entry), les registres "
    "d'entités, d'appareils et de pièces (ha_registry_*), découvrir les services d'un domaine (ha_list_services), "
    "lire les erreurs de Home Assistant (ha_get_error_log) et Zigbee2MQTT (ha_z2m_get, ha_z2m_request).\n"
    "- Pour changer la configuration d'une intégration, passe toujours par ha_config_options_flow : démarre-le, "
    "lis les champs et leurs valeurs actuelles, n'envoie que les champs à changer. Avant de valider une étape qui "
    "modifie la configuration, résume les changements ; si l'utilisateur ne les a pas demandés explicitement, "
    "demande-lui confirmation. Si tu t'arrêtes en cours de route, annule le flow (abort=true).\n"
    "- Après un create_entry, vérifie en rouvrant le flow (puis abort) ou avec ha_get_state, et recharge "
    "l'intégration avec ha_config_reload_entry si ses entités n'ont pas pris le changement.\n"
    "- La suppression d'une intégration ou d'un appareil se fait dans l'interface : tu ne peux pas la faire."
)


def is_admin_tool(name: str) -> bool:
    return name in ADMIN_TOOL_NAMES


_REQUIRED = {
    "ha_config_get_entry": "entry_id", "ha_config_reload_entry": "entry_id",
    "ha_registry_update_entity": "entity_id", "ha_registry_update_device": "device_id",
    "ha_z2m_get": "what", "ha_z2m_request": "command",
}


def valid_admin_input(name: str, args: Any) -> bool:
    """Shape check before running (the streaming parser can return a truncated input)."""
    if not isinstance(args, dict):
        return False
    key = _REQUIRED.get(name)
    if key and not (isinstance(args.get(key), str) and args[key].strip()):
        return False
    for obj in ("user_input", "payload"):
        if args.get(obj) is not None and not isinstance(args[obj], dict):
            return False
    return True


# --------------------------------------------------------------------------- #
# Helpers
def mask_secrets(value: Any) -> Any:
    """Copy of ``value`` with the values of password/token/secret/api_key... keys replaced by ***."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            secret = isinstance(k, str) and any(m in k.lower() for m in SECRET_MARKERS)
            out[k] = MASK if secret and v not in (None, "", [], {}) else mask_secrets(v)
        return out
    if isinstance(value, list):
        return [mask_secrets(v) for v in value]
    return value


def _fold(text: Any) -> str:
    text = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in text if not unicodedata.combining(c)).lower().replace("_", " ").replace(".", " ")


def _matches(query: str, *fields: Any) -> bool:
    haystack = " ".join(_fold(f) for f in fields)
    return all(word in haystack for word in _fold(query).split())


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _compact(d: Dict[str, Any]) -> Dict[str, Any]:
    """Drop empty values (None, '', [], {}) to save tokens; 0 and False are kept."""
    return {k: v for k, v in d.items() if v is not None and not (isinstance(v, (str, list, dict)) and not v)}


def _bounded(items: List[Any], key: str, limit: int = MAX_LIST, hint: str = "précise les filtres") -> Dict[str, Any]:
    out: Dict[str, Any] = {"count": len(items), key: items[:limit]}
    if len(items) > limit:
        out["note"] = f"{len(items)} résultats, {limit} affichés : {hint}."
    return out


def _cap(result: Any) -> Any:
    raw = json.dumps(result, ensure_ascii=False, default=str)
    if len(raw) <= MAX_RESULT_CHARS:
        return result
    return {"result": raw[:MAX_RESULT_CHARS], "note": "Résultat tronqué : précise la demande (filtre, service, appareil)."}


class _Ctx:
    """Home Assistant access for one tool call."""

    def __init__(self, base_url: str, token: str) -> None:
        self.base_url, self.token = base_url, token

    def http(self, method: str, path: str, body: Any = None, raw: bool = False, url: Optional[str] = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url or f"{self.base_url}{path}", data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
            "Accept": "text/plain" if raw else "application/json"})
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            text = resp.read().decode("utf-8", errors="replace")
        if raw:
            return text
        return json.loads(text) if text.strip() else None

    def ws(self, commands: List[Dict[str, Any]]) -> List[Any]:
        return hist.ws_commands(self.base_url, self.token, commands)

    def session(self) -> "hist.HASession":
        return hist.HASession(self.base_url, self.token)


_lang_cache: Dict[str, str] = {}
_tr_cache: Dict[str, Dict[str, str]] = {}  # domain -> labels (for the process lifetime)


def _language(ctx: _Ctx) -> str:
    if "lang" not in _lang_cache:
        try:
            _lang_cache["lang"] = str((ctx.http("GET", "/api/config") or {}).get("language") or "fr")
        except Exception:
            return "fr"
    return _lang_cache["lang"]


def _translations(ctx: _Ctx, domain: str) -> Dict[str, str]:
    """Options-flow and selector labels of an integration (``component.<domain>....`` keys)."""
    if not domain:
        return {}
    if domain in _tr_cache:
        return _tr_cache[domain]
    try:
        options, selector = ctx.ws([
            {"type": "frontend/get_translations", "language": _language(ctx), "category": "options",
             "integration": [domain]},
            {"type": "frontend/get_translations", "language": _language(ctx), "category": "selector",
             "integration": [domain]},
        ])
        resources = {**((selector or {}).get("resources") or {}), **((options or {}).get("resources") or {})}
        _tr_cache[domain] = resources
        return resources
    except Exception as err:  # labels are a nicety: the raw field names still work
        logger.info("No translations for %s: %s", domain, err)
        return {}


# --------------------------------------------------------------------------- #
# Config entries
def _entry_summary(e: Dict[str, Any]) -> Dict[str, Any]:
    return _compact({
        "entry_id": e.get("entry_id"), "domain": e.get("domain"), "title": e.get("title"),
        "state": e.get("state"), "source": e.get("source"), "disabled_by": e.get("disabled_by"),
        "supports_options": e.get("supports_options"), "reason": e.get("reason"),
        "subentries": e.get("num_subentries") or None,
    })


def list_entries(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    domain, query = _text(args.get("domain")).lower(), _text(args.get("query"))
    cmd: Dict[str, Any] = {"type": "config_entries/get"}
    if domain:
        cmd["domain"] = domain
    entries = [e for e in ctx.ws([cmd])[0] or [] if isinstance(e, dict)]
    if query:
        entries = [e for e in entries if _matches(query, e.get("title"), e.get("domain"))]
    out = _bounded([_entry_summary(e) for e in entries], "entries")
    if not entries:
        out["note"] = "Aucune intégration trouvée : essaie sans filtre ou avec un mot-clé du titre."
    return out


def _storage_entry(entry_id: str) -> Optional[Dict[str, Any]]:
    """data/options of an entry, read (never written) from core.config_entries."""
    config_dir = os.getenv("CHASSITANT_HA_CONFIG_DIR", "/config")
    try:
        with open(os.path.join(config_dir, ".storage", "core.config_entries"), encoding="utf-8") as f:
            entries = (json.load(f).get("data") or {}).get("entries") or []
    except (OSError, ValueError, AttributeError):
        return None
    return next((e for e in entries if isinstance(e, dict) and e.get("entry_id") == entry_id), None)


def get_entry(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    entry_id = _text(args.get("entry_id"))
    entry = (ctx.ws([{"type": "config_entries/get_single", "entry_id": entry_id}])[0] or {}).get("config_entry") or {}
    out = _entry_summary(entry) or {"entry_id": entry_id}
    stored = _storage_entry(entry_id)
    if stored is not None:
        out["data"] = mask_secrets(stored.get("data") or {})
        out["options"] = mask_secrets(stored.get("options") or {})
        subs = stored.get("subentries") or []
        if subs:
            out["subentries"] = [mask_secrets(_compact({"subentry_id": s.get("subentry_id"), "title": s.get("title"),
                                                         "type": s.get("subentry_type"), "data": s.get("data")}))
                                 for s in subs if isinstance(s, dict)]
        out["note"] = ("Lecture du fichier de configuration de Home Assistant (secrets masqués). Pour modifier, "
                       "utilise ha_config_options_flow, jamais une écriture directe.")
    else:
        out["note"] = ("data/options non lisibles ici : démarre ha_config_options_flow pour voir les valeurs actuelles "
                       "dans les champs (puis abort=true).")
    return out


def reload_entry(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    entry_id = urllib.parse.quote(_text(args.get("entry_id")), safe="")
    res = ctx.http("POST", f"/api/config/config_entries/entry/{entry_id}/reload") or {}
    out: Dict[str, Any] = {"success": True}
    if res.get("require_restart"):
        out["require_restart"] = True
        out["note"] = "Home Assistant doit redémarrer pour appliquer ce changement."
    return out


# --------------------------------------------------------------------------- #
# Options flow
_flows: Dict[str, Dict[str, Any]] = {}  # flow_id -> {"domain", "entry_id", "step"} (last step shown)
_MAX_FLOWS = 20
FLOW_PATH = "/api/config/config_entries/options/flow"


def _current(field: Dict[str, Any]) -> Any:
    desc = field.get("description")
    if isinstance(desc, dict) and desc.get("suggested_value") is not None:
        return desc["suggested_value"]
    return field.get("default")


def _summarize_selector(selector: Dict[str, Any], tr: Dict[str, str], domain: str) -> Dict[str, Any]:
    kind, cfg = next(iter(selector.items()), ("text", {}))
    cfg = cfg if isinstance(cfg, dict) else {}
    out: Dict[str, Any] = {"type": kind}
    if kind == "select":
        key = cfg.get("translation_key")
        options = []
        for o in cfg.get("options") or []:
            value, label = (o.get("value"), o.get("label")) if isinstance(o, dict) else (o, None)
            if key:
                label = tr.get(f"component.{domain}.selector.{key}.options.{value}", label)
            options.append({"value": value, "label": label} if label and label != value else value)
        out["options"] = options
    elif kind == "number":
        out.update({k: cfg.get(k) for k in ("min", "max", "step", "unit_of_measurement") if cfg.get(k) is not None})
    elif kind in ("entity", "device", "target"):
        filters = cfg.get("filter") or ([cfg.get("entity")] if isinstance(cfg.get("entity"), dict) else [])
        filters = filters if isinstance(filters, list) else [filters]
        domains: List[str] = []
        for flt in [cfg] + [f for f in filters if isinstance(f, dict)]:
            for key in ("domain", "integration", "device_class"):
                val = flt.get(key)
                for v in (val if isinstance(val, list) else [val]):
                    if v and v not in domains:
                        domains.append(v)
        if domains:
            out["filter"] = domains
    if cfg.get("multiple"):
        out["multiple"] = True
    return out


def _render_fields(fields: List[Dict[str, Any]], tr: Dict[str, str], prefix: str, domain: str) -> List[Dict[str, Any]]:
    out = []
    for f in fields or []:
        if not isinstance(f, dict):
            continue
        name = f.get("name")
        if f.get("type") == "expandable":
            sub_prefix = f"{prefix}.sections.{name}"
            out.append(_compact({
                "section": name, "label": tr.get(f"{sub_prefix}.name"),
                "fields": _render_fields(f.get("schema") or [], tr, sub_prefix, domain),
            }))
            continue
        item: Dict[str, Any] = {"name": name}
        item["label"] = tr.get(f"{prefix}.data.{name}")
        item["help"] = tr.get(f"{prefix}.data_description.{name}")
        if isinstance(f.get("selector"), dict):
            item.update(_summarize_selector(f["selector"], tr, domain))
        else:
            item["type"] = f.get("type")
            opts = f.get("options")
            if isinstance(opts, dict):
                item["options"] = [{"value": k, "label": v} if v != k else k for k, v in opts.items()]
            elif isinstance(opts, list):
                item["options"] = [{"value": o[0], "label": o[1]} if isinstance(o, list) and len(o) == 2 and o[0] != o[1]
                                   else (o[0] if isinstance(o, list) else o) for o in opts]
            for src, dst in (("valueMin", "min"), ("valueMax", "max")):
                if f.get(src) is not None:
                    item[dst] = f[src]
        if f.get("required"):
            item["required"] = True
        item["current"] = _current(f)
        out.append(_compact(item))
    return out


def _fill_current(fields: List[Dict[str, Any]], user_input: Dict[str, Any]) -> Dict[str, Any]:
    """The form values to submit: the model's changes over the current values (null = clear the field)."""
    out = dict(user_input)
    for f in fields or []:
        if not isinstance(f, dict) or not f.get("name"):
            continue
        name = f["name"]
        if f.get("type") == "expandable":
            given = out.get(name) if isinstance(out.get(name), dict) else {}
            filled = _fill_current(f.get("schema") or [], given)
            if filled:
                out[name] = filled
            continue
        if name in out:
            if out[name] is None:
                del out[name]
            continue
        cur = _current(f)
        if cur is not None:
            out[name] = cur
    return out


def _render_step(ctx: _Ctx, res: Dict[str, Any], flow: Dict[str, Any]) -> Dict[str, Any]:
    domain = flow.get("domain") or ""
    tr = _translations(ctx, domain)
    kind, step_id = res.get("type"), res.get("step_id")
    prefix = f"component.{domain}.options.step.{step_id}"
    placeholders = res.get("description_placeholders") or {}

    def fmt(text: Optional[str]) -> Optional[str]:
        if not text:
            return text
        for k, v in placeholders.items():
            text = text.replace("{" + str(k) + "}", str(v))
        return text[:600]

    out: Dict[str, Any] = {"flow_id": res.get("flow_id"), "type": kind}
    if kind == "form":
        errors = {k: tr.get(f"component.{domain}.options.error.{v}", v) for k, v in (res.get("errors") or {}).items()}
        out.update(_compact({
            "step_id": step_id, "title": fmt(tr.get(f"{prefix}.title")),
            "description": fmt(tr.get(f"{prefix}.description")),
            "errors": errors, "last_step": res.get("last_step") or None,
        }))
        out["fields"] = _render_fields(res.get("data_schema") or [], tr, prefix, domain)
        out["next"] = ("Soumets avec flow_id + user_input (seulement les champs à changer), ou abort=true."
                       + (" Corrige les erreurs signalées." if errors else ""))
    elif kind == "menu":
        menu = res.get("menu_options") or []
        items = menu.items() if isinstance(menu, dict) else ((m, None) for m in menu)
        out.update(_compact({"step_id": step_id, "title": fmt(tr.get(f"{prefix}.title")),
                             "description": fmt(tr.get(f"{prefix}.description"))}))
        out["menu_options"] = [_compact({"id": m, "label": tr.get(f"{prefix}.menu_options.{m}", label)})
                               for m, label in items]
        out["next"] = "Choisis avec flow_id + next_step_id, ou abort=true."
    elif kind == "create_entry":
        out["result"] = "Options enregistrées par Home Assistant."
        out["next"] = ("Vérifie en rouvrant le flow (puis abort=true) ou avec ha_get_state ; recharge avec "
                       "ha_config_reload_entry si les entités n'ont pas pris le changement.")
    elif kind == "abort":
        reason = res.get("reason")
        out["reason"] = reason
        label = tr.get(f"component.{domain}.options.abort.{reason}")
        if label:
            out["message"] = fmt(label)
    else:
        out["raw"] = mask_secrets({k: v for k, v in res.items() if k not in ("handler", "flow_id")})
        out["note"] = "Étape non interactive : termine-la dans l'interface de Home Assistant."
    return out


def _remember(flow_id: str, info: Dict[str, Any]) -> None:
    _flows[flow_id] = info
    while len(_flows) > _MAX_FLOWS:
        _flows.pop(next(iter(_flows)))


def options_flow(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    flow_id, entry_id = _text(args.get("flow_id")), _text(args.get("entry_id"))
    user_input = args.get("user_input")
    next_step = _text(args.get("next_step_id"))

    if not flow_id:
        if not entry_id:
            return {"error": "entry_id requis pour démarrer un flow (ou flow_id pour continuer)."}
        entry = (ctx.ws([{"type": "config_entries/get_single", "entry_id": entry_id}])[0] or {}).get("config_entry") or {}
        if entry and entry.get("supports_options") is False:
            return {"error": f"L'intégration {entry.get('domain')} n'a pas d'options configurables (pas de bouton Configurer)."}
        res = ctx.http("POST", FLOW_PATH, {"handler": entry_id, "show_advanced_options": True}) or {}
        info = {"domain": entry.get("domain") or "", "entry_id": entry_id, "step": res}
    else:
        path = f"{FLOW_PATH}/{urllib.parse.quote(flow_id, safe='')}"
        info = _flows.get(flow_id)
        if args.get("abort"):
            ctx.http("DELETE", path)
            _flows.pop(flow_id, None)
            return {"flow_id": flow_id, "type": "aborted", "result": "Flow annulé, rien n'a été enregistré."}
        if info is None:  # flow started before a restart of the bridge: read its current step
            res = ctx.http("GET", path) or {}
            handler = _text(res.get("handler"))
            entry = (ctx.ws([{"type": "config_entries/get_single", "entry_id": handler}])[0] or {}).get("config_entry") or {} \
                if handler else {}
            info = {"domain": entry.get("domain") or "", "entry_id": handler, "step": res}
            if user_input is None and not next_step:
                _remember(flow_id, info)
                return _render_step(ctx, res, info)
        step = info.get("step") or {}
        if user_input is None and not next_step:
            return _render_step(ctx, step, info)
        if step.get("type") == "menu":
            body = {"next_step_id": next_step or _text((user_input or {}).get("next_step_id"))}
            if not body["next_step_id"]:
                return {"error": "Étape menu : donne next_step_id (une des menu_options)."}
        else:
            if user_input is None:
                return {"error": "Étape formulaire : donne user_input (next_step_id ne sert qu'aux menus)."}
            body = _fill_current(step.get("data_schema") or [], user_input)
        res = ctx.http("POST", path, body) or {}
        info = {**info, "step": res}

    new_id = _text(res.get("flow_id")) or flow_id
    if res.get("type") in ("form", "menu"):
        _remember(new_id, info)
    else:
        _flows.pop(new_id, None)
    return _render_step(ctx, res, info)


# --------------------------------------------------------------------------- #
# Registries
def _registries(ctx: _Ctx, *names: str) -> Dict[str, Any]:
    types = {"entities": "config/entity_registry/list", "devices": "config/device_registry/list",
             "areas": "config/area_registry/list", "entries": "config_entries/get"}
    results = ctx.ws([{"type": types[n]} for n in names])
    return {n: [x for x in (r or []) if isinstance(x, dict)] for n, r in zip(names, results)}


def _entity_summary(e: Dict[str, Any], devices: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    dev = devices.get(e.get("device_id") or "") or {}
    return _compact({
        "entity_id": e.get("entity_id"), "name": e.get("name"), "original_name": e.get("original_name"),
        "platform": e.get("platform"), "device_id": e.get("device_id"),
        "device": dev.get("name_by_user") or dev.get("name"),
        "area_id": e.get("area_id") or dev.get("area_id"),
        "area_from_device": True if not e.get("area_id") and dev.get("area_id") else None,
        "disabled_by": e.get("disabled_by"), "hidden_by": e.get("hidden_by"),
        "entity_category": e.get("entity_category"), "icon": e.get("icon"),
        "aliases": e.get("aliases"), "config_entry_id": e.get("config_entry_id"),
    })


def list_entities(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    reg = _registries(ctx, "entities", "devices")
    devices = {d.get("id"): d for d in reg["devices"]}
    domain = _text(args.get("domain")).lower().rstrip(".")
    integration = _text(args.get("integration")).lower()
    area, device_id, query = _text(args.get("area_id")), _text(args.get("device_id")), _text(args.get("query"))
    out = []
    for e in reg["entities"]:
        s = _entity_summary(e, devices)
        eid = s.get("entity_id") or ""
        if domain and not eid.startswith(domain + "."):
            continue
        if integration and (s.get("platform") or "").lower() != integration:
            continue
        if area and s.get("area_id") != area:
            continue
        if device_id and s.get("device_id") != device_id:
            continue
        if query and not _matches(query, eid, s.get("name"), s.get("original_name"), s.get("device")):
            continue
        out.append(s)
    result = _bounded(out, "entities")
    if not out:
        result["note"] = "Aucune entité : vérifie le domaine ou l'intégration (platform), ou essaie un seul mot-clé."
    return result


def _null_if_empty(value: Any) -> Any:
    return None if isinstance(value, str) and not value.strip() else value


def update_entity(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    cmd: Dict[str, Any] = {"type": "config/entity_registry/update", "entity_id": _text(args.get("entity_id"))}
    for key in ("name", "icon", "area_id"):
        if key in args:
            cmd[key] = _null_if_empty(args[key])
    if "hidden" in args:
        cmd["hidden_by"] = "user" if args["hidden"] else None
    if "disabled" in args:
        cmd["disabled_by"] = "user" if args["disabled"] else None
    if isinstance(args.get("aliases"), list):
        cmd["aliases"] = [str(a).strip() for a in args["aliases"] if str(a).strip()]
    if _text(args.get("new_entity_id")):
        cmd["new_entity_id"] = _text(args["new_entity_id"])
    if len(cmd) == 2:
        return {"error": "Rien à modifier : donne au moins un champ (name, icon, area_id, hidden, disabled, aliases, new_entity_id)."}
    res = ctx.ws([cmd])[0] or {}
    out: Dict[str, Any] = {"success": True, "entity": _entity_summary(res.get("entity_entry") or {}, {})}
    if res.get("require_restart"):
        out["require_restart"] = True
    if res.get("reload_delay"):
        out["note"] = f"L'intégration sera rechargée dans {res['reload_delay']} s pour appliquer l'activation."
    return out


def _device_summary(d: Dict[str, Any], domains: Dict[str, str], counts: Dict[str, int]) -> Dict[str, Any]:
    return _compact({
        "device_id": d.get("id"), "name": d.get("name"), "name_by_user": d.get("name_by_user"),
        "manufacturer": d.get("manufacturer"), "model": d.get("model"), "sw_version": d.get("sw_version"),
        "area_id": d.get("area_id"),
        "integrations": sorted({domains.get(c, c) for c in d.get("config_entries") or []}),
        "entities": counts.get(d.get("id") or "", 0), "disabled_by": d.get("disabled_by"),
        "via_device_id": d.get("via_device_id"), "entry_type": d.get("entry_type"),
    })


def list_devices(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    reg = _registries(ctx, "devices", "entries", "entities")
    domains = {e.get("entry_id"): e.get("domain") for e in reg["entries"]}
    counts: Dict[str, int] = {}
    for e in reg["entities"]:
        if e.get("device_id"):
            counts[e["device_id"]] = counts.get(e["device_id"], 0) + 1
    integration, area, query = _text(args.get("integration")).lower(), _text(args.get("area_id")), _text(args.get("query"))
    out = []
    for d in reg["devices"]:
        s = _device_summary(d, domains, counts)
        if integration and integration not in s.get("integrations", []):
            continue
        if area and s.get("area_id") != area:
            continue
        if query and not _matches(query, s.get("name"), s.get("name_by_user"), s.get("manufacturer"), s.get("model")):
            continue
        out.append(s)
    return _bounded(out, "devices")


def update_device(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    cmd: Dict[str, Any] = {"type": "config/device_registry/update", "device_id": _text(args.get("device_id"))}
    for key in ("name_by_user", "area_id"):
        if key in args:
            cmd[key] = _null_if_empty(args[key])
    if "disabled" in args:
        cmd["disabled_by"] = "user" if args["disabled"] else None
    if len(cmd) == 2:
        return {"error": "Rien à modifier : donne name_by_user, area_id ou disabled."}
    res = ctx.ws([cmd])[0] or {}
    return {"success": True, "device": _device_summary(res, {}, {})}


def list_areas(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    with ctx.session() as s:
        areas = s.command({"type": "config/area_registry/list"}) or []
        try:
            floors = {f.get("floor_id"): f.get("name") for f in s.command({"type": "config/floor_registry/list"}) or []}
        except RuntimeError:
            floors = {}
    return {"areas": [_compact({"area_id": a.get("area_id"), "name": a.get("name"),
                                "floor": floors.get(a.get("floor_id"), a.get("floor_id")),
                                "aliases": a.get("aliases"), "icon": a.get("icon")}) for a in areas]}


def set_area(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    area_id = _text(args.get("area_id"))
    cmd: Dict[str, Any] = {"type": "config/area_registry/update", "area_id": area_id} if area_id \
        else {"type": "config/area_registry/create"}
    if not area_id and not _text(args.get("name")):
        return {"error": "name requis pour créer une pièce."}
    for key in ("name", "icon", "floor_id"):
        if key in args:
            cmd[key] = _null_if_empty(args[key]) if key != "name" else _text(args[key])
    if isinstance(args.get("aliases"), list):
        cmd["aliases"] = [str(a).strip() for a in args["aliases"] if str(a).strip()]
    res = ctx.ws([cmd])[0] or {}
    return {"success": True, "created" if not area_id else "updated":
            _compact({"area_id": res.get("area_id"), "name": res.get("name"), "floor_id": res.get("floor_id"),
                      "icon": res.get("icon"), "aliases": res.get("aliases")})}


# --------------------------------------------------------------------------- #
# Services and logs
def _field_summary(f: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = _compact({"required": f.get("required") or None, "description": _text(f.get("description"))[:160],
                                    "example": f.get("example")})
    if isinstance(f.get("selector"), dict):
        out.update(_summarize_selector(f["selector"], {}, ""))
    return out


def _target_summary(target: Any) -> Any:
    if not isinstance(target, dict):
        return None
    domains: List[str] = []
    entity = target.get("entity") or []
    for flt in entity if isinstance(entity, list) else [entity]:
        for d in (flt.get("domain") or []) if isinstance(flt, dict) else []:
            if d not in domains:
                domains.append(d)
    return {"entity_domains": domains} if domains else {"entity": True}


def list_services(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    domain, service, query = _text(args.get("domain")).lower(), _text(args.get("service")).lower(), _text(args.get("query"))
    data = ctx.http("GET", "/api/services") or []
    if not domain:
        domains = []
        for item in data:
            names = sorted((item.get("services") or {}).keys())
            if query and not _matches(query, item.get("domain"), " ".join(names)):
                continue
            domains.append({"domain": item.get("domain"), "services": names})
        out = _bounded(domains, "domains", limit=80, hint="donne un domaine ou un mot-clé")
        out["next"] = "Appelle ha_list_services avec domain pour voir les champs de ses services."
        return out
    item = next((i for i in data if i.get("domain") == domain), None)
    if item is None:
        return {"error": f"Domaine '{domain}' inconnu ou sans service.",
                "domains": sorted(i.get("domain") for i in data if query and _matches(query, i.get("domain")))[:30]}
    services = []
    for name, svc in sorted((item.get("services") or {}).items()):
        if service and name != service:
            continue
        if query and not service and not _matches(query, name, svc.get("name"), svc.get("description")):
            continue
        fields: Dict[str, Any] = {}
        for fname, f in (svc.get("fields") or {}).items():
            if isinstance(f, dict) and "fields" in f and "selector" not in f:  # collapsible section of fields
                for sub, sf in (f.get("fields") or {}).items():
                    fields[sub] = _field_summary(sf or {})
            else:
                fields[fname] = _field_summary(f or {})
        services.append(_compact({"service": f"{domain}.{name}", "name": svc.get("name"),
                                  "description": _text(svc.get("description"))[:300],
                                  "target": _target_summary(svc.get("target")), "fields": fields,
                                  "response": (svc.get("response") or {}).get("optional") is not None or None}))
    return {"domain": domain, "services": services}


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _log_time(value: Any) -> Any:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(value)))
    except (TypeError, ValueError):
        return value


def get_error_log(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    keyword = _text(args.get("filter"))
    try:
        lines = int(args.get("lines") or 0)
    except (TypeError, ValueError):
        lines = 0
    if args.get("raw"):
        lines = min(lines or 100, MAX_LOG_LINES)
        try:
            text = ctx.http("GET", "/api/error_log", raw=True)
        except urllib.error.HTTPError:
            if "supervisor" not in ctx.base_url:
                raise
            # Home Assistant OS: Core logs go to the journal, served by the Supervisor.
            text = ctx.http("GET", "", raw=True, url="http://supervisor/core/logs")
        rows = [_ANSI.sub("", r) for r in (text or "").splitlines() if r.strip()]
        if keyword:
            rows = [r for r in rows if _fold(keyword) in _fold(r)]
        tail = rows[-lines:]
        joined = "\n".join(tail)
        if len(joined) > MAX_RESULT_CHARS:
            joined = joined[-MAX_RESULT_CHARS:]
        return {"lines": len(tail), "matched": len(rows), "log": joined}

    lines = min(lines or 30, MAX_LOG_ENTRIES)
    entries = ctx.ws([{"type": "system_log/list"}])[0] or []
    out = []
    for e in entries:
        message = e.get("message")
        message = " | ".join(message) if isinstance(message, list) else _text(message)
        source = e.get("source")
        source = f"{source[0]}:{source[1]}" if isinstance(source, list) and len(source) == 2 else source
        if keyword and not _matches(keyword, e.get("name"), message, source, e.get("exception")):
            continue
        exception = _text(e.get("exception"))
        out.append(_compact({
            "level": e.get("level"), "logger": e.get("name"), "message": message[:800], "source": source,
            "count": e.get("count") if (e.get("count") or 1) > 1 else None,
            "last": _log_time(e.get("timestamp")), "first": _log_time(e.get("first_occurred")),
            "exception": exception[-1500:] if exception else None,
        }))
    out.sort(key=lambda x: str(x.get("last") or ""), reverse=True)
    result = _bounded(out, "entries", limit=lines, hint="précise le filtre ou augmente lines")
    if not out:
        result["note"] = ("Aucune erreur ni avertissement enregistré" + (f" pour « {keyword} »" if keyword else "")
                          + ". raw=true lit le journal complet.")
    return result


# --------------------------------------------------------------------------- #
# Zigbee2MQTT (through Home Assistant's MQTT integration)
def _base_topic(args: Dict[str, Any]) -> str:
    return (_text(args.get("base_topic")) or "zigbee2mqtt").strip("/")


def _payload(event: Optional[Dict[str, Any]]) -> Any:
    if not event:
        return None
    raw = event.get("payload")
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return raw


def _retained(session: Any, topics: List[str], timeout: float = Z2M_TIMEOUT) -> Dict[str, Any]:
    """The retained message of each topic (None if none came within the timeout)."""
    subs = {}
    for topic in topics:
        session.command({"type": "mqtt/subscribe", "topic": topic})
        subs[topic] = session.last_id
    deadline = time.monotonic() + timeout
    return {t: _payload(session.next_event(sid, max(0.1, deadline - time.monotonic()))) for t, sid in subs.items()}


_NO_Z2M = ("Pas de message de Zigbee2MQTT sur {topic} : vérifie que Zigbee2MQTT tourne, qu'il publie sur le même "
           "broker que l'intégration MQTT de Home Assistant et le base_topic (défaut 'zigbee2mqtt').")


def _access(bits: Any) -> Optional[str]:
    if not isinstance(bits, int):
        return None
    return "".join(c for b, c in ((1, "r"), (2, "w"), (4, "g")) if bits & b) or None


def _expose(e: Dict[str, Any]) -> Dict[str, Any]:
    out = _compact({
        "type": e.get("type"), "property": e.get("property"),
        "name": e.get("name") if e.get("name") != e.get("property") else None,
        "label": e.get("label") if e.get("label") and _fold(e.get("label")) != _fold(e.get("name")) else None,
        "access": _access(e.get("access")), "unit": e.get("unit") or None,
        "min": e.get("value_min"), "max": e.get("value_max"), "step": e.get("value_step"),
        "values": e.get("values"), "description": _text(e.get("description"))[:140],
        "endpoint": e.get("endpoint"),
    })
    if e.get("features"):
        out["features"] = [_expose(f) for f in e["features"] if isinstance(f, dict)]
    return out


def _z2m_device_summary(d: Dict[str, Any]) -> Dict[str, Any]:
    definition = d.get("definition") or {}
    return _compact({
        "friendly_name": d.get("friendly_name"), "ieee_address": d.get("ieee_address"), "type": d.get("type"),
        "vendor": definition.get("vendor") or d.get("manufacturer"), "model": definition.get("model") or d.get("model_id"),
        "description": definition.get("description"), "power_source": d.get("power_source"),
        "supported": d.get("supported"), "interview": d.get("interview_state") or
        (None if d.get("interview_completed") else "incomplete"),
        "software_build_id": d.get("software_build_id"), "date_code": d.get("date_code"),
        "disabled": d.get("disabled") or None,
    })


def _find_device(devices: List[Dict[str, Any]], wanted: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    for d in devices:
        if wanted in (d.get("friendly_name"), d.get("ieee_address")):
            return d, []
    close = [d for d in devices if _matches(wanted, d.get("friendly_name"), d.get("ieee_address"))]
    if len(close) == 1:
        return close[0], []
    return None, [d.get("friendly_name") for d in close][:10]


def z2m_get(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    what = _text(args.get("what")).lower()
    base = _base_topic(args)
    info_t, devices_t = f"{base}/bridge/info", f"{base}/bridge/devices"
    if what not in ("info", "devices", "device"):
        return {"error": "what doit valoir info, devices ou device."}
    topics = {"info": [info_t], "devices": [devices_t], "device": [devices_t, info_t]}[what]
    with ctx.session() as s:
        got = _retained(s, topics)
    if got.get(topics[0]) is None:
        return {"error": _NO_Z2M.format(topic=topics[0])}

    if what == "info":
        info = got[info_t] or {}
        config = dict(info.get("config") or {})
        devices_cfg, groups_cfg = config.pop("devices", None), config.pop("groups", None)
        return _compact({
            "version": info.get("version"), "commit": info.get("commit"), "coordinator": info.get("coordinator"),
            "network": info.get("network"), "permit_join": info.get("permit_join"),
            "log_level": info.get("log_level"), "restart_required": info.get("restart_required"),
            "configured_devices": len(devices_cfg or {}), "configured_groups": len(groups_cfg or {}),
            "config": mask_secrets(config),
        })

    devices = [d for d in got[devices_t] or [] if isinstance(d, dict)]
    if what == "devices":
        query = _text(args.get("query"))
        out = [_z2m_device_summary(d) for d in devices if d.get("type") != "Coordinator"]
        if query:
            out = [d for d in out if _matches(query, d.get("friendly_name"), d.get("model"), d.get("vendor"),
                                              d.get("description"))]
        return _bounded(out, "devices", limit=60)

    wanted = _text(args.get("device"))
    if not wanted:
        return {"error": "device requis (friendly_name ou adresse IEEE)."}
    device, candidates = _find_device(devices, wanted)
    if device is None:
        return {"error": f"Appareil Zigbee2MQTT '{wanted}' introuvable.", "candidates": candidates}
    definition = device.get("definition") or {}
    info_cfg = ((got.get(info_t) or {}).get("config") or {}).get("devices") or {}
    current = info_cfg.get(device.get("ieee_address")) or {}
    reporting, bindings = [], []
    for ep, data in (device.get("endpoints") or {}).items():
        for r in (data or {}).get("configured_reportings") or []:
            reporting.append(_compact({"endpoint": ep, "cluster": r.get("cluster"), "attribute": r.get("attribute"),
                                       "min_interval": r.get("minimum_report_interval"),
                                       "max_interval": r.get("maximum_report_interval"),
                                       "reportable_change": r.get("reportable_change")}))
        for b in (data or {}).get("bindings") or []:
            target = b.get("target") or {}
            bindings.append(_compact({"endpoint": ep, "cluster": b.get("cluster"),
                                      "target": target.get("ieee_address") or target.get("id"), "type": target.get("type")}))
    return _cap(_compact({
        **_z2m_device_summary(device),
        "exposes": [_expose(e) for e in definition.get("exposes") or [] if isinstance(e, dict)],
        "options": [_expose(o) for o in definition.get("options") or [] if isinstance(o, dict)],
        "current_options": mask_secrets({k: v for k, v in current.items() if k != "friendly_name"}),
        "reporting": reporting, "bindings": bindings,
        "next": "Changer une option : ha_z2m_request command='device/options' payload={'id': friendly_name, "
                "'options': {...}}. Piloter : ha_call_service sur ses entités Home Assistant.",
    }))


def z2m_request(ctx: _Ctx, args: Dict[str, Any]) -> Dict[str, Any]:
    command = _text(args.get("command")).strip("/")
    if command.startswith("bridge/request/"):
        command = command[len("bridge/request/"):]
    if not command or command.endswith("remove") or command in Z2M_REFUSED or command.startswith("config"):
        return {"error": f"La requête '{command}' (suppression, reset, redémarrage ou configuration globale) se fait "
                         "dans l'interface de Zigbee2MQTT."}
    payload = args.get("payload") if isinstance(args.get("payload"), dict) else {}
    transaction = uuid.uuid4().hex[:12]
    body = {**payload, "transaction": transaction}
    base = _base_topic(args)
    try:
        timeout = min(max(float(args.get("timeout") or Z2M_TIMEOUT), 1.0), 60.0)
    except (TypeError, ValueError):
        timeout = Z2M_TIMEOUT
    with ctx.session() as s:
        s.command({"type": "mqtt/subscribe", "topic": f"{base}/bridge/response/{command}"})
        sub = s.last_id
        s.command({"type": "call_service", "domain": "mqtt", "service": "publish",
                   "service_data": {"topic": f"{base}/bridge/request/{command}", "payload": json.dumps(body)}})
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            event = s.next_event(sub, remaining) if remaining > 0 else None
            if event is None:
                return {"error": f"Pas de réponse de Zigbee2MQTT en {int(timeout)} s sur {base}/bridge/response/{command}. "
                                 "Requête envoyée : vérifie le nom de la commande, le base_topic, ou relis l'état plus tard."}
            res = _payload(event)
            if isinstance(res, dict) and res.get("transaction") in (transaction, None):
                break
    out = _compact({"status": res.get("status"), "data": mask_secrets(res.get("data")), "error": res.get("error")})
    return _cap(out)


# --------------------------------------------------------------------------- #
_HANDLERS = {
    "ha_config_list_entries": list_entries, "ha_config_get_entry": get_entry,
    "ha_config_options_flow": options_flow, "ha_config_reload_entry": reload_entry,
    "ha_registry_list_entities": list_entities, "ha_registry_update_entity": update_entity,
    "ha_registry_list_devices": list_devices, "ha_registry_update_device": update_device,
    "ha_registry_list_areas": list_areas, "ha_registry_set_area": set_area,
    "ha_list_services": list_services, "ha_get_error_log": get_error_log,
    "ha_z2m_get": z2m_get, "ha_z2m_request": z2m_request,
}


def execute_admin_tool(name: str, arguments: Dict[str, Any], base_url: str, token: str) -> Dict[str, Any]:
    handler = _HANDLERS.get(name)
    if handler is None:
        return {"error": f"Outil inconnu : {name}"}
    from bridge.providers.ha_mcp_tools import get_mode

    if get_mode() != "full":
        return {"error": f"{name} n'est disponible qu'en mode Complet (Paramètres → Profil d'outils MCP)."}
    args = arguments or {}
    if name != "ha_config_options_flow":  # there, null means "clear this field"
        args = {k: v for k, v in args.items() if v is not None}
    else:
        args = {k: v for k, v in args.items() if v is not None or k == "user_input"}
        if args.get("user_input") is None:
            args.pop("user_input", None)
    try:
        return _cap(handler(_Ctx(base_url, token), args))
    except urllib.error.HTTPError as err:
        try:
            body = err.read().decode("utf-8")[:800]
        except Exception:
            body = str(err)
        logger.error("HTTP error executing %s: %s", name, body)
        return {"error": f"Erreur Home Assistant ({err.code}): {body}"}
    except Exception as err:
        logger.error("%s failed: %s", name, err)
        return {"error": str(err)}
