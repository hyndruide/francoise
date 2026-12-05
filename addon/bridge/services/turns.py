"""Synchronous (non-streaming) turn execution, shared by the conversation API
and the Assist ``/api/process`` endpoint."""

import logging
import time
from typing import Any, Dict, List, Optional

from bridge.attachments import image_dirs, mention_files, mention_prompt

logger = logging.getLogger("chassitant.server")


def run_sync_turn(
    provider: Any,
    agy_client: Any,
    prompt: str,
    conversation_id: Optional[str],
    model: Optional[str],
    effort: Optional[str],
    timeout: int,
    skip_permissions: bool,
    provider_pre_prompt: Optional[str] = None,
    history: Optional[List[Dict[str, Any]]] = None,
    images: Optional[List[Dict[str, str]]] = None,
    files: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run one turn to completion and return a normalized result.

    Keys: success, status, response, and when available conversation_id,
    duration_seconds, usage, error. ``prompt`` must already contain any
    injected system instructions; ``provider_pre_prompt`` is forwarded as-is to
    non-agy providers that handle it natively. ``history`` is only sent to
    providers with ``supports_history``. ``images`` ([{"path", "mime"}]) are
    the pictures attached to the prompt, ``files`` the other attached files.
    """
    if provider.provider_id == "agy":
        agy_kwargs: Dict[str, Any] = {}
        if images:
            prompt = mention_prompt(prompt, images, mention_prefix="@")
        if files:
            prompt = mention_files(prompt, files, mention_prefix="@")
        if images or files:
            agy_kwargs["add_dirs"] = image_dirs((images or []) + (files or []))
        return agy_client.process(
            prompt=prompt,
            conversation_id=conversation_id,
            model=model,
            effort=effort,
            dangerously_skip_permissions=skip_permissions,
            timeout=timeout,
            **agy_kwargs,
        )

    full_resp = ""
    last_usage: Optional[Dict[str, Any]] = None
    t_start = time.time()
    kwargs: Dict[str, Any] = {}
    if provider_pre_prompt is not None:
        kwargs["pre_prompt"] = provider_pre_prompt
    if history is not None and getattr(provider, "supports_history", False):
        kwargs["history"] = history
    if images:
        kwargs["images"] = images
    if files:
        kwargs["files"] = files
    try:
        for ev in provider.process_stream(
            prompt=prompt,
            conversation_id=conversation_id,
            model=model,
            effort=effort,
            timeout=timeout,
            **kwargs,
        ):
            etype = ev.get("type")
            if etype == "text_delta":
                full_resp += ev.get("delta", "")
            elif etype == "done":
                if not full_resp and ev.get("response"):
                    full_resp = ev.get("response", "")
                if ev.get("usage"):
                    last_usage = ev.get("usage")
    except Exception as ex:
        logger.error("Sync execution failed on %s: %s", provider.provider_id, ex)
        return {
            "success": False,
            "status": "ERROR",
            "error": str(ex),
            "response": f"Erreur du fournisseur {provider.display_name}: {ex}",
        }

    return {
        "success": True,
        "status": "SUCCESS",
        "response": full_resp,
        "duration_seconds": round(time.time() - t_start, 2),
        "usage": last_usage or {},
    }


def inject_system_prompt(prompt: str, pre_prompt: Optional[str], label: str) -> str:
    """Prefix the user prompt with system instructions when provided."""
    if pre_prompt and pre_prompt.strip():
        return f"[{label} : {pre_prompt.strip()}]\n\n{prompt}"
    return prompt
