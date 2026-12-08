"""Conversation routes: CRUD, send (SSE or sync), compact, cancel, stream reconnect."""

import logging
import secrets
import time
from http import HTTPStatus

from bridge.attachments import AttachmentError, default_prompt
from bridge.httpd.router import Request, Response, Router
from bridge.local_commands import LOCAL_USAGE, LocalAnswerProvider, local_reply_text, looks_like_command, try_local_command
from bridge.providers.common import conversation_history
from bridge.services.turns import inject_system_prompt, run_sync_turn

logger = logging.getLogger("chassitant.server")
router = Router()

_NOT_FOUND = (HTTPStatus.NOT_FOUND, {"success": False, "error": "Conversation introuvable"})


@router.route("GET", "/api/conversations")
def list_conversations(req: Request) -> Response:
    return HTTPStatus.OK, {"success": True, "conversations": req.app.conv_store.list_conversations()}


@router.route("POST", "/api/conversations")
def create_conversation(req: Request) -> Response:
    conv = req.app.conv_store.create_conversation(title=req.body.get("title"))
    return HTTPStatus.CREATED, {"success": True, "conversation": conv}


@router.route("GET", "/api/conversations/{conv_id}")
def get_conversation(req: Request, conv_id: str) -> Response:
    conv = req.app.conv_store.get_conversation(conv_id)
    if not conv:
        return _NOT_FOUND
    conv_copy = dict(conv)
    turn = req.app.turn_manager.get_turn(conv_id)
    if turn:
        conv_copy["active_turn"] = turn.get_snapshot()
    return HTTPStatus.OK, {"success": True, "conversation": conv_copy}


@router.route("PATCH", "/api/conversations/{conv_id}")
def rename_conversation(req: Request, conv_id: str) -> Response:
    new_title = str(req.body.get("title", "")).strip()
    if not new_title:
        return HTTPStatus.BAD_REQUEST, {"success": False, "error": "Titre requis"}
    if req.app.conv_store.rename_conversation(conv_id, new_title):
        return HTTPStatus.OK, {"success": True, "conversation": req.app.conv_store.get_conversation(conv_id)}
    return HTTPStatus.NOT_FOUND, {"success": False, "error": "Conversation non trouvée"}


@router.route("DELETE", "/api/conversations/{conv_id}")
def delete_conversation(req: Request, conv_id: str) -> Response:
    if req.app.conv_store.delete_conversation(conv_id):
        req.app.attachments.delete_conversation(conv_id)
        return HTTPStatus.OK, {"success": True, "message": "Conversation supprimée"}
    return HTTPStatus.NOT_FOUND, {"success": False, "error": "Conversation non trouvée"}


@router.route("GET", "/api/conversations/{conv_id}/images/{image_id}")
def get_image(req: Request, conv_id: str, image_id: str) -> Response:
    found = req.app.attachments.find(conv_id, image_id)
    if not found:
        return HTTPStatus.NOT_FOUND, {"success": False, "error": "Image introuvable"}
    req.handler.send_bytes(HTTPStatus.OK, found["path"].read_bytes(), found["mime"], cache_seconds=86400)
    return None


@router.route("GET", "/api/conversations/{conv_id}/files/{file_id}")
def get_file(req: Request, conv_id: str, file_id: str) -> Response:
    found = req.app.attachments.find_file(conv_id, file_id)
    if not found:
        return HTTPStatus.NOT_FOUND, {"success": False, "error": "Fichier introuvable"}
    # Always a download, never rendered: an attached HTML/SVG file must not run in the add-on's origin.
    req.handler.send_bytes(
        HTTPStatus.OK, found["path"].read_bytes(), "application/octet-stream",
        cache_seconds=86400, download_name=found["name"],
    )
    return None


@router.route("GET", "/api/conversations/{conv_id}/stream")
def reconnect_stream(req: Request, conv_id: str) -> Response:
    turn = req.app.turn_manager.get_turn(conv_id)
    if not turn:
        return HTTPStatus.NOT_FOUND, {"success": False, "error": "Aucune tâche en cours pour cette discussion"}
    req.handler.stream_turn_sse(turn)
    return None


@router.route("POST", "/api/conversations/{conv_id}/send")
def send_message(req: Request, conv_id: str) -> Response:
    app = req.app
    prompt = str(req.body.get("prompt", "")).strip()
    raw_images = req.body.get("images")
    raw_files = req.body.get("files")
    if not prompt and not raw_images and not raw_files:
        return HTTPStatus.BAD_REQUEST, {"success": False, "error": "Le prompt ne peut pas être vide"}
    try:
        image_refs = app.attachments.save_images(conv_id, raw_images)
        file_refs = app.attachments.save_files(conv_id, raw_files)
    except AttachmentError as err:
        return HTTPStatus.BAD_REQUEST, {"success": False, "error": str(err)}

    app.conv_store.add_message(
        conv_id=conv_id, role="user", text=prompt, images=image_refs or None, files=file_refs or None
    )
    images = app.attachments.resolve(conv_id, image_refs)
    files = app.attachments.resolve_files(conv_id, file_refs)
    # A photo or file sent without text still needs a prompt for the model.
    provider_prompt = prompt or default_prompt(image_refs, file_refs)

    model = req.body.get("model")
    effort = req.body.get("effort") or app.auth_manager.get_default_effort()
    timeout = int(req.body.get("timeout", 300))
    pre_prompt = req.body.get("pre_prompt")
    if pre_prompt is None:
        pre_prompt = app.auth_manager.get_pre_prompt()
    provider = app.provider_factory.get_active_provider()
    skip_permissions = app.auth_manager.get_skip_permissions()

    # Level 0: a simple command Home Assistant understands on its own is done
    # without any AI (zero token); anything else goes to the provider as before.
    local = None
    if prompt and not images and not files and app.auth_manager.get_local_first() and looks_like_command(prompt):
        local = try_local_command(prompt)

    if req.body.get("stream", True):
        # Start or subscribe to a background turn (it keeps running if the client leaves).
        turn = app.turn_manager.start_turn(
            conv_id=conv_id,
            prompt=provider_prompt,
            agy_client=app.agy_client,
            conv_store=app.conv_store,
            model=model,
            effort=effort,
            timeout=timeout,
            pre_prompt=pre_prompt,
            provider=LocalAnswerProvider(prompt, local) if local else provider,
            skip_permissions=skip_permissions,
            images=images,
            files=files,
            attachments=app.attachments,
        )
        req.handler.stream_turn_sse(turn)
        return None

    if local:
        from bridge.turn_manager import normalize_token_usage

        usage = normalize_token_usage(dict(LOCAL_USAGE), provider_id="home_assistant", model=None)
        assistant_msg = app.conv_store.add_message(
            conv_id=conv_id, role="assistant", text=local_reply_text(local), tokens=0,
            duration=local.get("duration"), usage=usage,
        )
        return HTTPStatus.OK, {
            "success": True,
            "message": assistant_msg,
            "conversation": app.conv_store.get_conversation(conv_id),
            "status": "completed",
            "duration_seconds": local.get("duration"),
            "usage": usage,
        }

    # Synchronous mode. API providers get the history + the pre-prompt as system
    # prompt; CLI providers get the pre-prompt inline on the first turn only.
    conv = app.conv_store.get_conversation(conv_id)
    session_id = conv.get("agy_conversation_id") if conv else None
    sync_prompt = provider_prompt
    history = None
    if getattr(provider, "supports_history", False):
        history = app.attachments.with_file_texts(conv_id, conversation_history(conv, provider_prompt))
    elif session_id is None or len((conv or {}).get("messages", [])) <= 1:
        sync_prompt = inject_system_prompt(provider_prompt, pre_prompt, "Consignes système / Pré-prompt de l'utilisateur")

    logger.info(
        "Executing sync turn for conversation %s with provider %s (session_id=%s): '%s...'",
        conv_id, provider.provider_id, session_id, provider_prompt[:40],
    )
    result = run_sync_turn(
        provider, app.agy_client, sync_prompt, session_id, model, effort, timeout,
        skip_permissions, provider_pre_prompt=pre_prompt, history=history, images=images, files=files,
    )

    if result.get("conversation_id"):
        app.conv_store.set_agy_conversation_id(conv_id, result["conversation_id"])

    response_text = str(result.get("response", "")).strip()
    if not response_text:
        if result.get("success"):
            response_text = "Action exécutée."
        else:
            response_text = "Erreur : " + str(result.get("error", "Aucune réponse reçue de l'agent."))

    usage = result.get("usage") or {}
    assistant_msg = app.conv_store.add_message(
        conv_id=conv_id,
        role="assistant",
        text=response_text,
        tokens=usage.get("total_tokens"),
        duration=result.get("duration_seconds"),
    )
    return HTTPStatus.OK, {
        "success": result.get("success", False),
        "message": assistant_msg,
        "conversation": app.conv_store.get_conversation(conv_id),
        "status": result.get("status"),
        "duration_seconds": result.get("duration_seconds"),
        "usage": usage,
    }


@router.route("POST", "/api/conversations/{conv_id}/compact")
def compact_conversation(req: Request, conv_id: str) -> Response:
    app = req.app
    conv = app.conv_store.get_conversation(conv_id)
    if not conv:
        return _NOT_FOUND

    provider = app.provider_factory.get_active_provider()
    session_id = conv.get("agy_conversation_id")

    if provider.provider_id == "agy" and session_id:
        logger.info("Triggering agy context compaction for conversation %s (session_id=%s)", conv_id, session_id)
        result = app.agy_client.compact_conversation(conversation_id=session_id, timeout=90)
        return HTTPStatus.OK, {
            "success": result.get("success", False),
            "status": result.get("status"),
            "response": result.get("response", "Conversation compactée avec succès."),
            "tokens": result.get("usage", {}).get("total_tokens"),
        }

    # Stateless providers / non-agy sessions: prune the stored history directly.
    messages = conv.get("messages", [])
    if len(messages) <= 2:
        return HTTPStatus.OK, {
            "success": True,
            "status": "ALREADY_COMPACT",
            "response": "La discussion est déjà concise (2 messages ou moins).",
        }

    older_count = len(messages) - 2
    summary_msg = {
        "id": secrets.token_hex(8),
        "role": "assistant",
        "text": f"🧹 [Synthèse de l'historique : {older_count} messages archivés pour alléger le contexte]",
        "timestamp": time.time(),
        "tokens": 0,
    }
    conv["messages"] = [summary_msg] + messages[-2:]
    app.conv_store.save()
    logger.info("Compacted conversation %s (%d messages pruned for provider %s)", conv_id, older_count, provider.provider_id)
    return HTTPStatus.OK, {
        "success": True,
        "status": "SUCCESS",
        "response": f"Mémoire de la discussion optimisée ({older_count} messages archivés).",
    }


@router.route("POST", "/api/conversations/{conv_id}/cancel")
def cancel_turn(req: Request, conv_id: str) -> Response:
    logger.info("Received turn cancel request for conversation %s", conv_id)
    cancelled = req.app.turn_manager.cancel_turn(conv_id)
    return HTTPStatus.OK, {"success": True, "cancelled": cancelled, "conv_id": conv_id}
