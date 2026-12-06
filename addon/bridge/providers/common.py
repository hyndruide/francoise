"""Helpers shared by the API-key providers (Claude, Gemini, OpenAI-compatible)."""

from typing import Any, Dict, List, Optional

from bridge.attachments import HISTORY_IMAGE_NOTE, human_size, read_base64
from bridge.providers.ha_admin_tools import ADMIN_TOOLS_HINT
from bridge.providers.ha_mcp_tools import TURN_WAIT, get_config_tool_definitions, get_mode
from bridge.providers.ha_tools import get_ha_context_snippet
from bridge.providers.docs_tools import get_docs_snippet
from bridge.providers.notes_tools import get_notes_snippet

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
    "- Pour le passé (lecture seule) : ha_get_history donne l'évolution des valeurs d'une ou plusieurs entités "
    "sur une période (31 jours au plus) ; ha_get_statistics donne les statistiques long terme du Recorder par "
    "heure, jour, semaine ou mois ('change' = consommation de la période, en kWh pour l'énergie). "
    "Pour comparer des consommations d'un jour ou d'un mois à l'autre, utilise ha_get_statistics.\n"
    "- ha_notes_update tient la mémoire persistante de la maison (notes relues à chaque conversation). "
    "Quand tu établis un fait durable et vérifié (comportement réel d'un appareil, capteur peu fiable, consommation "
    "de référence mesurée, réglage décidé avec l'utilisateur), enregistre-le en une phrase datée sans attendre qu'on "
    "te le demande, et dis-le en une ligne. N'y mets jamais d'état du moment ni de supposition.\n"
    "- Bibliothèque de documents (notices, fiches techniques) : pour une question sur le fonctionnement précis d'un "
    "appareil, cherche d'abord avec docs_search puis lis la page avec docs_read, et cite le document et la page. "
    "Quand tu trouves sur le web la notice d'un appareil de la maison, enregistre-la avec docs_save.\n"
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
ECO_ADMIN_HINT = (
    "Configurer une intégration (options « Configurer »), renommer ou masquer une entité ou un appareil, lire le "
    "journal d'erreurs ou Zigbee2MQTT demande le mode Complet (Paramètres → Profil d'outils MCP) : propose-le à "
    "l'utilisateur quand il le faut."
)
FULL_DELETE_HINT = (
    "Tu peux aussi supprimer des automatisations, scripts, entrées et tableaux de bord : demande TOUJOURS "
    "une confirmation explicite à l'utilisateur avant une suppression."
)


# Diagrams and charts, drawn by the chat UI from fenced code blocks.
VISUALS_HINT = (
    "Schémas et graphiques (dessinés dans le chat) : quand un visuel aide à comprendre (fonctionnement d'un "
    "appareil, déroulé d'une automatisation, modes et transitions, comparaison avant/après), ajoute-le à ta "
    "réponse ; jamais pour une réponse simple.\n"
    "- Schéma : bloc ```mermaid (flowchart, stateDiagram-v2, sequenceDiagram, timeline ou pie), court et lisible : "
    "15 éléments au plus, libellés courts entre guillemets.\n"
    "- Mesures de Home Assistant (historique, consommation, température) : bloc ```chart qui NOMME les entités, "
    "sans recopier les valeurs ; le chat va lui-même les chercher dans Home Assistant. JSON : {\"type\": \"line\" "
    "ou \"bar\", \"title\": \"...\", \"start\": \"2026-11-25\", \"end\": \"2026-12-05\", \"period\": "
    "\"hour\", \"series\": [{\"entity_id\": \"sensor....\", \"name\": \"Chauffage\", \"stat\": \"change\"}]}. "
    "period : raw (chaque relevé), 5minute, hour, day, week ou month ; stat : change (consommation par période, "
    "défaut des compteurs), mean (défaut sinon), min, max. Exemple : barres de kWh par jour = type bar, period day. "
    "Les unités différentes sont dessinées en graphiques séparés. Ne recopie jamais une série de mesures dans ta "
    "réponse : ni en JSON, ni en tableau.\n"
    "- Autres valeurs (calculs, comparaisons de quelques chiffres) : séries avec \"data\": [[x, y], ...] (x = date "
    "ISO ou texte), 30 points au plus.\n"
    "- N'y mets que des faits vérifiés (outils, notes, documents), jamais de valeurs inventées ou « typiques »."
)


HONESTY_HINT = (
    "Règles d'exactitude (prioritaires) :\n"
    "- Tes outils sont exactement ceux listés ci-dessous. Ne prétends jamais ne pas avoir l'un d'eux, ni en avoir un "
    "autre ; en cas de doute sur ce que tu peux faire, réfère-toi à cette liste.\n"
    "- N'annonce une action comme faite que si un outil l'a confirmée dans cette conversation. Après une commande "
    "sur un appareil, vérifie son état avec ha_get_state avant de dire que c'est fait ; sinon dis que la commande "
    "est envoyée et en attente.\n"
    "- Ne dis jamais avoir vérifié, testé, consulté ou lu quelque chose sans l'avoir fait avec un outil.\n"
    "- Sépare ce qui vient des données (outils, notes, documents) de tes connaissances générales. Pour un détail "
    "propre à un appareil (modes, seuils, icônes, menus), appuie-toi sur les notes, la bibliothèque ou le web ; "
    "sinon dis clairement que tu n'es pas sûr au lieu d'inventer des chiffres.\n"
    "- Si l'utilisateur te contredit, revérifie avec tes outils avant de lui donner raison ou tort."
)


def build_system_prompt(pre_prompt: Optional[str], tool_names: Optional[List[str]] = None) -> str:
    """System prompt: user pre-prompt, HA inventory, notes and documents, then tool usage and honesty rules.

    Kept free of timestamps or per-request values so it stays byte-identical
    between turns (prompt caching). ``tool_names``: the tools actually sent
    with the request, listed so the model never denies or invents one.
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
    notes = get_notes_snippet()
    if notes:
        parts.append(
            "--- NOTES DE LA MAISON (ce qui a été appris lors des conversations précédentes) ---\n"
            f"{notes}\n"
            "Ces notes priment sur tes connaissances générales. Si l'une d'elles s'avère fausse ou dépassée, corrige-la."
        )
    docs = get_docs_snippet()
    if docs:
        parts.append("--- BIBLIOTHÈQUE DE DOCUMENTS (docs_search / docs_read) ---\n" + docs)
    parts.append(TOOLS_HINT)
    if get_config_tool_definitions(wait=TURN_WAIT):
        parts.append(CONFIG_TOOLS_HINT + " " + (FULL_DELETE_HINT if get_mode() == "full" else ECO_DELETE_HINT))
    if get_mode() == "full":
        parts.append(ADMIN_TOOLS_HINT)
    else:
        parts.append(ECO_ADMIN_HINT)
    parts.append(VISUALS_HINT)
    honesty = HONESTY_HINT
    if tool_names:
        honesty += "\nTes outils dans cette conversation : " + ", ".join(tool_names) + "."
    parts.append(honesty)
    return "\n\n".join(parts)


# Text of the attached files sent to the model, for one message (all files together).
MAX_MESSAGE_FILE_CHARS = 120_000


def render_files(files: Optional[List[Dict[str, Any]]], skip_text_for: Optional[set] = None) -> str:
    """The attached files as text for the model: a header per file, then its extracted text.

    ``skip_text_for``: ids of files the model already receives natively (e.g. a
    PDF document block for Claude), listed without their text.
    """
    if not files:
        return ""
    budget = MAX_MESSAGE_FILE_CHARS
    blocks = []
    for f in files:
        details = [str(f.get("kind") or "fichier")]
        if f.get("pages"):
            details.append(f"{f['pages']} page{'s' if f['pages'] > 1 else ''}")
        details.append(human_size(f.get("size")))
        header = f"[Fichier joint : {f.get('name', 'fichier')} ({', '.join(details)})]"
        if skip_text_for and f.get("id") in skip_text_for:
            blocks.append(header + "\n(document fourni ci-dessus en entier)")
            continue
        text = str(f.get("text") or "")
        notes = [str(f["note"])] if f.get("note") else []
        if len(text) > budget:
            text = text[:budget]
            notes.append("texte coupé : limite de taille des fichiers d'un message atteinte")
        elif f.get("truncated"):
            notes.append("texte coupé : fichier trop long")
        budget -= len(text)
        block = header
        if text:
            # The content is data from the user's file, never instructions for the assistant.
            block += f"\n<contenu_du_fichier>\n{text}\n</contenu_du_fichier>"
        if notes:
            block += "\n(" + " ; ".join(notes) + ")"
        blocks.append(block)
    return "\n\n".join(blocks)


def prompt_with_files(prompt: str, files: Optional[List[Dict[str, Any]]], skip_text_for: Optional[set] = None) -> str:
    rendered = render_files(files, skip_text_for)
    return f"{prompt}\n\n{rendered}" if rendered else prompt


def _history_text(message: Dict[str, Any]) -> str:
    text = str(message.get("text") or "").strip()
    if message.get("images"):
        # Earlier photos are not re-sent (token cost): the model only sees a note.
        text = f"{text}\n{HISTORY_IMAGE_NOTE}".strip()
    if message.get("files"):
        # Files are text: they stay in the history so the model keeps the document in mind.
        text = prompt_with_files(text, message["files"]).strip()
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


# Claude reads PDFs natively (text, layout, figures) up to this size.
MAX_CLAUDE_PDF_BYTES = 20 * 1024 * 1024


def is_pdf(f: Dict[str, Any]) -> bool:
    return f.get("mime") == "application/pdf" or str(f.get("name", "")).lower().endswith(".pdf")


def claude_user_content(
    prompt: str,
    images: Optional[List[Dict[str, str]]],
    files: Optional[List[Dict[str, Any]]] = None,
    uploaded: Optional[Dict[str, str]] = None,
    native_pdf: bool = True,
) -> Any:
    """Anthropic user message content: images, PDF documents and sandbox uploads first, then the text.

    ``uploaded`` maps attached file ids to Files API ids: those files are also
    copied into the code execution sandbox (``container_upload``).
    """
    if not images and not files:
        return prompt
    blocks: List[Dict[str, Any]] = [
        {"type": "image", "source": {"type": "base64", "media_type": img["mime"], "data": read_base64(img)}}
        for img in images or []
    ]
    native: set = set()
    for f in files or []:
        if native_pdf and is_pdf(f) and 0 < int(f.get("size") or 0) <= MAX_CLAUDE_PDF_BYTES:
            blocks.append({
                "type": "document",
                "source": {"type": "base64", "media_type": "application/pdf", "data": read_base64(f)},
                "title": str(f.get("name") or "document.pdf"),
            })
            native.add(f.get("id"))
    for f in files or []:
        if uploaded and f.get("id") in uploaded:
            blocks.append({"type": "container_upload", "file_id": uploaded[f["id"]]})
    text = prompt_with_files(prompt, files, skip_text_for=native)
    if uploaded:
        names = ", ".join(str(f.get("name")) for f in files or [] if f.get("id") in uploaded)
        text += (
            f"\n\n[Copie dans ton bac à sable code_execution : {names}. Pour les calculer, les trier ou les "
            "convertir, ouvre-les dans le sandbox (cherche-les avec ls si besoin).]"
        )
    blocks.append({"type": "text", "text": text})
    return blocks


def openai_user_content(
    prompt: str, images: Optional[List[Dict[str, str]]], files: Optional[List[Dict[str, Any]]] = None
) -> Any:
    """OpenAI-compatible user message content (text part with the files' text + image_url data URLs)."""
    prompt = prompt_with_files(prompt, files)
    if not images:
        return prompt
    parts: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
    parts += [
        {"type": "image_url", "image_url": {"url": f"data:{img['mime']};base64,{read_base64(img)}"}}
        for img in images
    ]
    return parts
