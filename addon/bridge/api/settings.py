"""Settings, personalities and provider authentication routes."""

from http import HTTPStatus
from typing import Any, Dict

from bridge.httpd.router import Request, Response, Router
from bridge.providers.factory import PROVIDER_FIELDS

router = Router()


def _settings_payload(auth: Any) -> Dict[str, Any]:
    return {
        "success": True,
        "pre_prompt": auth.get_pre_prompt(),
        "personality": auth.get_personality(),
        "model": auth.get_default_model(),
        "effort": auth.get_default_effort(),
        "mcp_mode": auth.get_mcp_mode(),
        "local_first": auth.get_local_first(),
    }


@router.route("GET", "/api/settings")
def get_settings(req: Request) -> Response:
    payload = _settings_payload(req.app.auth_manager)
    payload["personalities"] = req.app.auth_manager.get_personalities()
    return HTTPStatus.OK, payload


@router.route("POST", "/api/settings")
def update_settings(req: Request) -> Response:
    auth = req.app.auth_manager
    body = req.body
    if "pre_prompt" in body:
        auth.set_pre_prompt(str(body.get("pre_prompt", "")))
    if "personality" in body:
        auth.set_personality(str(body.get("personality", "none")))
    if body.get("model"):
        auth.set_default_model(str(body["model"]))
    if body.get("effort"):
        auth.set_default_effort(str(body["effort"]))
    if "local_first" in body:
        auth.set_local_first(body.get("local_first") is True)
    if body.get("mcp_mode"):
        new_mode = str(body["mcp_mode"]).strip().lower()
        auth.set_mcp_mode(new_mode)
        req.app.mcp_manager.auto_configure_homeassistant_mcp(mode=new_mode)
        from bridge.providers.ha_mcp_tools import set_mode

        set_mode(new_mode)  # API-key providers: applied on the next turn
    return HTTPStatus.OK, _settings_payload(auth)


@router.route("GET", "/api/notes")
def get_notes(req: Request) -> Response:
    from bridge.providers.notes_tools import MAX_NOTES_CHARS, notes_path, read_notes

    text = read_notes()
    return HTTPStatus.OK, {"success": True, "notes": text, "chars": len(text),
                           "max_chars": MAX_NOTES_CHARS, "path": str(notes_path())}


@router.route("POST", "/api/notes")
def update_notes(req: Request) -> Response:
    from bridge.providers.notes_tools import save_notes

    if not isinstance(req.body.get("notes"), str):
        return HTTPStatus.BAD_REQUEST, {"success": False, "error": "notes (texte) requis"}
    result = save_notes(req.body["notes"])
    if "error" in result:
        return HTTPStatus.BAD_REQUEST, {"success": False, **result}
    return HTTPStatus.OK, result


@router.route("GET", "/api/docs")
def get_docs(req: Request) -> Response:
    from bridge.providers.docs_tools import list_docs

    return HTTPStatus.OK, {"success": True, "documents": list_docs()}


@router.route("POST", "/api/docs")
def add_doc(req: Request) -> Response:
    """Add a document from a URL ({"url"}) or an uploaded file ({"file": {"name", "data": data URL}})."""
    from bridge.attachments import AttachmentError, decode_file
    from bridge.providers import docs_tools

    body = req.body
    title, device = str(body.get("title") or ""), str(body.get("device") or "")
    try:
        if body.get("file"):
            item = decode_file(body["file"])
            result = docs_tools.save_from_file(item["name"], item["data"], item["mime"], title, device)
        elif str(body.get("url") or "").strip():
            result = docs_tools.save_from_url(str(body["url"]).strip(), title, device)
        else:
            return HTTPStatus.BAD_REQUEST, {"success": False, "error": "url ou file requis"}
    except AttachmentError as err:
        return HTTPStatus.BAD_REQUEST, {"success": False, "error": str(err)}
    except Exception as err:  # network, SSRF guard, unreadable file
        return HTTPStatus.BAD_REQUEST, {"success": False, "error": str(err)}
    if "error" in result:
        return HTTPStatus.BAD_REQUEST, {"success": False, **result}
    return HTTPStatus.OK, result


@router.route("DELETE", "/api/docs/{doc_id}")
def delete_doc(req: Request, doc_id: str) -> Response:
    from bridge.providers.docs_tools import delete_document

    if not delete_document(doc_id):
        return HTTPStatus.NOT_FOUND, {"success": False, "error": "Document introuvable"}
    return HTTPStatus.OK, {"success": True}


@router.route("POST", "/api/chart-data")
def chart_data(req: Request) -> Response:
    """Values of a ```chart block whose series name Home Assistant entities."""
    from bridge.providers.chart_data import chart_data as resolve

    status, payload = resolve(req.body.get("spec"))
    return status, {"success": status == 200, **payload}


@router.route("GET", "/api/personalities")
def list_personalities(req: Request) -> Response:
    return HTTPStatus.OK, {"success": True, "personalities": req.app.auth_manager.get_personalities()}


def _provider_auth_payload(req: Request) -> Dict[str, Any]:
    provider = req.app.provider_factory.get_active_provider()
    auth_ok, auth_msg = provider.check_auth(timeout=5)
    return {
        "success": True,
        "active_provider": provider.provider_id,
        "provider_name": provider.display_name,
        "authenticated": auth_ok,
        "agy_authenticated": auth_ok if provider.provider_id == "agy" else None,
        "message": auth_msg,
    }


# Public: only reports whether the active provider is logged in (used by the UI
# before it knows the bridge token). Exposes no secret.
@router.route("GET", "/api/auth/status", public=True)
def auth_status(req: Request) -> Response:
    return HTTPStatus.OK, _provider_auth_payload(req)


@router.route("POST", "/api/auth/check")
@router.route("POST", "/api/auth/verify")
def auth_check(req: Request) -> Response:
    payload = _provider_auth_payload(req)
    payload["valid"] = True
    return HTTPStatus.OK, payload


@router.route("POST", "/api/auth/api-key")
def save_api_key(req: Request) -> Response:
    key = str(req.body.get("api_key") or "").strip()
    if not key:
        return HTTPStatus.BAD_REQUEST, {"success": False, "error": "Clé API requise"}
    factory = req.app.provider_factory
    provider_id = factory.get_active_provider_id()
    if provider_id == "agy":
        # agy's API-key mode reads GEMINI_API_KEY.
        req.app.auth_manager.set_gemini_api_key(key)
    elif "api_key" in PROVIDER_FIELDS.get(provider_id, {}):
        factory.update_provider_config(provider_id, {"api_key": key})
    else:
        return HTTPStatus.BAD_REQUEST, {"success": False, "error": f"Le fournisseur {provider_id} n'utilise pas de clé API"}
    auth_ok, auth_msg = factory.get_active_provider().check_auth(timeout=5)
    return HTTPStatus.OK, {"success": True, "authenticated": auth_ok, "message": auth_msg}
