"""Level 0 of model routing: simple commands handled by Home Assistant itself, no LLM.

Like Assist's "Prefer handling commands locally": a short message is first sent
to Home Assistant's built-in conversation agent (sentence templates, no AI).
When it recognises the sentence and acts or answers ("allume la cuisine",
"quelle est la température du salon"), that is the reply: zero token, instant.
Anything it does not understand goes to the configured AI as before.

Only entities exposed to Assist can be controlled this way.
"""

from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
import urllib.error
import urllib.request
from typing import Any, Dict, Iterator, Optional

from bridge.providers.ha_tools import get_base_url, get_token

logger = logging.getLogger("chassitant.local")

# The built-in agent, named explicitly: Home Assistant's default agent may be
# Françoise herself (custom component), which would loop.
LOCAL_AGENT_ID = "conversation.home_assistant"
LOCAL_TOOL_NAME = "ha_local_command"
MAX_COMMAND_CHARS = 150
MAX_COMMAND_WORDS = 20
TIMEOUT = 8

# Requests the built-in agent can never handle: skip the round trip.
_NOT_A_COMMAND = re.compile(
    r"\b(pourquoi|comment|explique|expliquer|analyse|analyser|compare|comparer|historique|"
    r"dashboard|tableau de bord|notice|documentation|cree|creer|configure|configurer|conseil|recommande)\b"
)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def looks_like_command(text: str) -> bool:
    """Short one-line message that Home Assistant's sentence matcher might handle."""
    text = (text or "").strip()
    if not text or text.startswith("/") or "\n" in text or len(text) > MAX_COMMAND_CHARS:
        return False
    if len(text.split()) > MAX_COMMAND_WORDS:
        return False
    return not _NOT_A_COMMAND.search(_fold(text))


def try_local_command(text: str, token: Optional[str] = None, base_url: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Send ``text`` to Home Assistant's built-in agent.

    Returns {"speech", "response_type", "failed", "duration"} when it handled
    the request (action done or question answered), None otherwise (not
    understood, error, Home Assistant unreachable): the AI then takes over.
    """
    token = token or get_token()
    if not token:
        return None
    url = f"{(base_url or get_base_url()).rstrip('/')}/api/conversation/process"
    body = json.dumps({"text": text.strip(), "agent_id": LOCAL_AGENT_ID}).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    start = time.time()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as err:
        if isinstance(err, urllib.error.HTTPError):
            err.close()
        logger.debug("Local command skipped (%s)", err)
        return None
    response = data.get("response") if isinstance(data, dict) else None
    if not isinstance(response, dict):
        return None
    rtype = response.get("response_type")
    speech = str(((response.get("speech") or {}).get("plain") or {}).get("speech") or "").strip()
    if rtype not in ("action_done", "query_answer") or not speech:
        logger.debug("Local command not handled (%s): %s", rtype, (response.get("data") or {}).get("code"))
        return None
    failed = [t.get("name") or t.get("id") for t in (response.get("data") or {}).get("failed") or [] if isinstance(t, dict)]
    logger.info("Handled by Home Assistant without AI (%s): '%s'", rtype, text[:60])
    return {"speech": speech, "response_type": rtype, "failed": failed, "duration": time.time() - start}


def local_reply_text(result: Dict[str, Any]) -> str:
    text = result["speech"]
    if result.get("failed"):
        text += "\n\n⚠️ Sans réponse : " + ", ".join(str(n) for n in result["failed"] if n) + "."
    return text


LOCAL_USAGE = {"local": True}


class LocalAnswerProvider:
    """Stands in for the AI provider for one turn already answered by Home Assistant."""

    provider_id = "home_assistant"
    display_name = "Home Assistant (local)"
    supports_history = False

    def __init__(self, prompt: str, result: Dict[str, Any]) -> None:
        self._prompt = prompt
        self._result = result

    def process_stream(self, **_: Any) -> Iterator[Dict[str, Any]]:
        text = local_reply_text(self._result)
        yield {"type": "tool_start", "tool": LOCAL_TOOL_NAME, "parameters": {"text": self._prompt}, "step_index": 1}
        yield {"type": "tool_end", "tool": LOCAL_TOOL_NAME, "duration": self._result.get("duration", 0),
               "output": json.dumps({"response_type": self._result["response_type"], "speech": self._result["speech"]},
                                    ensure_ascii=False),
               "step_index": 1}
        yield {"type": "text_delta", "delta": text}
        yield {"type": "done", "response": text, "duration_seconds": self._result.get("duration", 0),
               "usage": dict(LOCAL_USAGE)}
