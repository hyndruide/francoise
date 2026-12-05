"""Persistent house notes (HA_NOTES.md) the assistant keeps across conversations.

HA_CONTEXT.md is regenerated from the Home Assistant inventory, so nothing
learned in a conversation (how a device really behaves, measured
consumptions, the user's choices) survives in it. These notes live in their
own file, never touched by the indexer, and are put in the system prompt of
every turn. The assistant edits them with the ``ha_notes_update`` tool; agy
and Codex read and edit the same file (see AGENTS.md).
"""

from __future__ import annotations

import logging
import os
import re
import threading
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("chassitant.providers.notes")

MAX_NOTES_CHARS = 6000  # ~1,500 tokens in every request
MAX_NOTE_CHARS = 600
HEADER = "# Notes de la maison (mémoire persistante de l'assistant)\n"

NOTES_TOOL_NAME = "ha_notes_update"
_lock = threading.Lock()

NOTES_TOOL_DEFINITION: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": NOTES_TOOL_NAME,
        "description": (
            "Mémoire persistante de la maison (HA_NOTES.md), relue à chaque conversation. Enregistre ce qui a été "
            "vérifié et restera utile : comportement réel d'un appareil, capteur peu fiable, consommation de "
            "référence mesurée, réglage choisi par l'utilisateur et pourquoi. Pas d'états du moment ni de suppositions. "
            "action 'add' : ajoute une note courte (topic = section, ex. 'PAC Alfea'). 'replace' : remplace "
            "old_text par text (corriger ou condenser). 'delete' : supprime la ligne contenant old_text."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "replace", "delete"]},
                "text": {"type": "string", "description": "La note (une ou deux phrases), ou le nouveau texte pour replace."},
                "topic": {"type": "string", "description": "Section pour add (ex. 'PAC Alfea', 'Volets'). Par défaut : 'Divers'."},
                "old_text": {"type": "string", "description": "Extrait exact et unique du texte à remplacer ou supprimer."},
            },
            "required": ["action"],
        },
    },
}


def notes_path() -> Path:
    custom = os.getenv("CHASSITANT_NOTES_PATH")
    if custom:
        return Path(custom)
    if Path("/data").is_dir():
        return Path("/data/HA_NOTES.md")
    return Path(__file__).resolve().parent.parent.parent / "HA_NOTES.md"


def read_notes() -> str:
    try:
        return notes_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def get_notes_snippet() -> str:
    """Notes for the system prompt ('' when there are none)."""
    text = read_notes()
    if text.strip() == HEADER.strip():
        return ""
    return text[:MAX_NOTES_CHARS]


def _write(text: str) -> None:
    path = notes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(text.rstrip() + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _add(text: str, note: str, topic: str) -> str:
    if not text:
        text = HEADER
    heading = f"## {topic}"
    line = f"- [{date.today().isoformat()}] {note}"
    lines = text.splitlines()
    try:
        start = lines.index(heading)
    except ValueError:
        return text.rstrip() + f"\n\n{heading}\n{line}"
    end = start + 1
    while end < len(lines) and not lines[end].startswith("## "):
        end += 1
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    lines.insert(end, line)
    return "\n".join(lines)


def _clean(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def update_notes(arguments: Dict[str, Any]) -> Dict[str, Any]:
    action = str(arguments.get("action") or "").strip().lower()
    note = str(arguments.get("text") or "").strip()
    old = str(arguments.get("old_text") or "").strip()
    with _lock:
        text = read_notes()
        if action == "add":
            note = _clean(note, MAX_NOTE_CHARS)
            if not note:
                return {"error": "text requis pour add"}
            if note in text:
                return {"success": True, "note": "Déjà enregistré."}
            topic = _clean(arguments.get("topic"), 60).lstrip("#").strip() or "Divers"
            new = _add(text, note, topic)
        elif action in ("replace", "delete"):
            if not old:
                return {"error": "old_text requis"}
            count = text.count(old)
            if count != 1:
                return {"error": f"old_text trouvé {count} fois : donne un extrait exact et unique."}
            if action == "replace":
                if not note:
                    return {"error": "text requis pour replace"}
                new = text.replace(old, note)
            else:
                lines = text.splitlines()
                new = "\n".join(line for line in lines if old not in line)
        else:
            return {"error": "action doit valoir add, replace ou delete"}
        if len(new) > MAX_NOTES_CHARS:
            return {"error": f"Notes pleines ({len(new)}/{MAX_NOTES_CHARS} caractères) : condense ou supprime "
                             "des notes anciennes avec replace/delete avant d'en ajouter."}
        try:
            _write(new)
        except OSError as err:
            logger.error("Could not write %s: %s", notes_path(), err)
            return {"error": f"Écriture impossible : {err}"}
    logger.info("House notes updated (%s, %d chars)", action, len(new))
    return {"success": True, "chars": len(new), "max_chars": MAX_NOTES_CHARS}


def save_notes(text: str) -> Dict[str, Any]:
    """Replace the whole notes file (edited by hand in the settings panel)."""
    text = str(text or "").replace("\r\n", "\n").strip()
    if len(text) > MAX_NOTES_CHARS:
        return {"error": f"Notes trop longues ({len(text)}/{MAX_NOTES_CHARS} caractères)."}
    with _lock:
        try:
            if text:
                _write(text)
            else:
                notes_path().unlink(missing_ok=True)
        except OSError as err:
            logger.error("Could not write %s: %s", notes_path(), err)
            return {"error": f"Écriture impossible : {err}"}
    return {"success": True, "notes": text, "chars": len(text), "max_chars": MAX_NOTES_CHARS}


def get_notes_tool_definitions() -> List[Dict[str, Any]]:
    return [NOTES_TOOL_DEFINITION]


def valid_notes_input(args: Optional[Dict[str, Any]]) -> bool:
    return isinstance(args, dict) and isinstance(args.get("action"), str)
