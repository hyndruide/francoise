"""Helpers shared by the API-key providers (Claude, Gemini, OpenAI-compatible)."""

from typing import Any, Dict, List, Optional

from bridge.attachments import HISTORY_IMAGE_NOTE, read_base64
from bridge.providers.ha_mcp_tools import TURN_WAIT, get_config_tool_definitions, get_mode
from bridge.providers.ha_tools import get_ha_context_snippet

# Older turns beyond this are dropped from what is sent to the model; the
# conversation "compact" action summarizes long threads anyway.
MAX_HISTORY_MESSAGES = 20

TOOLS_HINT = (
    "Outils de base pour piloter Home Assistant : ha_get_state, ha_call_service, ha_search (la liste complète de tes outils est celle fournie avec la requête).\n"
    "Règles :\n"
    "- Si l'entité figure dans l'inventaire ci-dessus, utilise DIRECTEMENT son entity_id avec ha_get_state "
    "ou ha_call_service. N'appelle JAMAIS ha_search pour une entité de l'inventaire.\n"
    "- Les valeurs de l'inventaire datent de son dernier rafraîchissement : appelle ha_get_state seulement si "
    "l'état actuel compte (vérification, ou juste après une action).\n"
    "- Quand il te faut plusieurs entités, appelle tous les outils dans le même tour, en parallèle.\n"
    "- ha_search ne sert qu'aux entités absentes de l'inventaire : une seule recherche avec un domaine et un mot-clé court. "
    "Sans résultat, réponds avec ce que tu sais au lieu de multiplier les recherches.\n"
    "- Tu as aussi accès à Internet : web_search pour chercher une information (actualités, prix, horaires, "
    "documentation, tout ce qui est récent ou hors de la maison), puis web_fetch pour lire une page trouvée. "
    "web_fetch lit aussi les PDF (notices, manuels) : suis les liens [texte](url) et la liste « documents » "
    "qu'il renvoie, et utilise next_offset pour lire la suite d'un long document. "
    "N'utilise jamais Internet pour l'état de la maison. Cite tes sources (liens) quand tu t'appuies sur le web."
)


# Only for Claude, which has Anthropic's code execution sandbox.
CODE_EXECUTION_HINT = (
    "Tu disposes aussi d'un bac à sable Python (code_execution), isolé : il n'a accès ni à la maison, "
    "ni à Home Assistant, ni à Internet. Utilise-le pour tout calcul qui n'est pas immédiat (sommes, moyennes, "
    "coûts et tarifs, consommations, conversions d'unités, dates et durées, statistiques) plutôt que de "
    "calculer de tête. Récupère d'abord les données nécessaires avec tes outils Home Assistant ou web, puis "
    "écris-les dans le script. Donne le résultat en clair à l'utilisateur, sans lui montrer le code sauf s'il "
    "le demande. Les fichiers créés restent disponibles pour la suite de la conversation."
)


CONFIG_TOOLS_HINT = (
    "Tu peux aussi CONFIGURER Home Assistant toi-même, sans demander à l'utilisateur de le faire : "
    "créer ou modifier des automatisations (ha_config_set_automation), des scripts (ha_config_set_script), "
    "des entrées/helpers (ha_config_set_helper) et des tableaux de bord ou pages (ha_config_set_dashboard). "
    "Quand on te demande de créer quelque chose, fais-le réellement avec ces outils puis confirme ce qui a été créé. "
    "Ne prétends jamais que tu n'as pas les droits d'écriture. Pour modifier un élément existant, lis-le d'abord "
    "(ha_config_get_automation, ha_config_get_script, ha_config_get_dashboard) et renvoie la configuration complète."
)
ECO_DELETE_HINT = (
    "Supprimer un élément n'est pas possible avec tes outils actuels : indique à l'utilisateur de le faire dans "
    "l'interface, ou d'activer le mode Complet (Paramètres → Profil d'outils MCP)."
)
FULL_DELETE_HINT = (
    "Tu peux aussi supprimer des automatisations, scripts, entrées et tableaux de bord : demande TOUJOURS "
    "une confirmation explicite à l'utilisateur avant une suppression."
)


def build_system_prompt(pre_prompt: Optional[str]) -> str:
    """System prompt: user pre-prompt, then the pre-indexed HA inventory, then tool usage.

    Kept free of timestamps or per-request values so it stays byte-identical
    between turns (prompt caching).
    """
    parts: List[str] = []
    if pre_prompt and pre_prompt.strip():
        parts.append(pre_prompt.strip())
    ctx = get_ha_context_snippet()
    if ctx:
        parts.append(
            f"--- INVENTAIRE & CAPTEURS HOME ASSISTANT ACTUELS ---\n{ctx}\n"
            "Utilise directement ces entités pour répondre ou piloter la maison."
        )
    parts.append(TOOLS_HINT)
    if get_config_tool_definitions(wait=TURN_WAIT):
        parts.append(CONFIG_TOOLS_HINT + " " + (FULL_DELETE_HINT if get_mode() == "full" else ECO_DELETE_HINT))
    return "\n\n".join(parts)


def _history_text(message: Dict[str, Any]) -> str:
    text = str(message.get("text") or "").strip()
    if message.get("images"):
        # Earlier photos are not re-sent (token cost): the model only sees a note.
        text = f"{text}\n{HISTORY_IMAGE_NOTE}".strip()
    return text


def history_to_messages(history: Optional[List[Dict[str, Any]]]) -> List[Dict[str, str]]:
    """Convert stored conversation messages into alternating user/assistant turns.

    - keeps only the last MAX_HISTORY_MESSAGES non-empty messages (earlier
      photos become a "[photo jointe]" note),
    - drops leading assistant messages (a conversation must start with the user),
    - merges consecutive messages of the same role.
    """
    cleaned = [
        {"role": m.get("role"), "content": _history_text(m)}
        for m in (history or [])
        if m.get("role") in ("user", "assistant") and _history_text(m)
    ][-MAX_HISTORY_MESSAGES:]

    while cleaned and cleaned[0]["role"] != "user":
        cleaned.pop(0)

    merged: List[Dict[str, str]] = []
    for msg in cleaned:
        if merged and merged[-1]["role"] == msg["role"]:
            merged[-1]["content"] += "\n\n" + msg["content"]
        else:
            merged.append(dict(msg))
    # The current prompt is appended by the caller as a user turn.
    if merged and merged[-1]["role"] == "user":
        merged.append({"role": "assistant", "content": "(pas de réponse)"})
    return merged


def conversation_history(conv: Optional[Dict[str, Any]], current_prompt: str) -> List[Dict[str, Any]]:
    """Stored messages before the current prompt (which the send route already saved)."""
    messages = list((conv or {}).get("messages", []))
    last_text = str(messages[-1].get("text", "")).strip() if messages else ""
    # An empty text is a photo sent without a message (the provider gets a default prompt).
    if messages and messages[-1].get("role") == "user" and last_text in (current_prompt.strip(), ""):
        messages = messages[:-1]
    return messages


def claude_user_content(prompt: str, images: Optional[List[Dict[str, str]]]) -> Any:
    """Anthropic user message content: the images first, then the text."""
    if not images:
        return prompt
    blocks: List[Dict[str, Any]] = [
        {"type": "image", "source": {"type": "base64", "media_type": img["mime"], "data": read_base64(img)}}
        for img in images
    ]
    blocks.append({"type": "text", "text": prompt})
    return blocks


def openai_user_content(prompt: str, images: Optional[List[Dict[str, str]]]) -> Any:
    """OpenAI-compatible user message content (text part + image_url data URLs)."""
    if not images:
        return prompt
    parts: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
    parts += [
        {"type": "image_url", "image_url": {"url": f"data:{img['mime']};base64,{read_base64(img)}"}}
        for img in images
    ]
    return parts
