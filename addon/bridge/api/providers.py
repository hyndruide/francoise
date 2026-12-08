"""AI provider routes: list, select, configure, quotas, models."""

from http import HTTPStatus

from bridge.httpd.router import Request, Response, Router

router = Router()


@router.route("GET", "/api/providers")
def list_providers(req: Request) -> Response:
    factory = req.app.provider_factory
    return HTTPStatus.OK, {
        "success": True,
        "active_provider": factory.get_active_provider_id(),
        "providers": factory.list_providers(),
    }


@router.route("GET", "/api/providers/quota")
def provider_quota(req: Request) -> Response:
    factory = req.app.provider_factory
    active = factory.get_active_provider()
    return HTTPStatus.OK, {
        "success": True,
        "active_provider": factory.get_active_provider_id(),
        "quota": active.get_quota_status() if active else {},
        "all_quotas": factory.get_all_quotas(),
    }


@router.route("POST", "/api/providers/select")
def select_provider(req: Request) -> Response:
    factory = req.app.provider_factory
    ok = factory.set_active_provider(str(req.body.get("provider", "agy")).strip())
    return HTTPStatus.OK, {
        "success": ok,
        "active_provider": factory.get_active_provider_id(),
        "models": factory.get_active_provider().list_models(),
    }


@router.route("POST", "/api/providers/config")
def configure_provider(req: Request) -> Response:
    factory = req.app.provider_factory
    pid = str(req.body.get("provider", "")).strip()
    cfg = req.body.get("config", {})
    if pid and isinstance(cfg, dict):
        factory.update_provider_config(pid, cfg)
    return HTTPStatus.OK, {
        "success": True,
        "active_provider": factory.get_active_provider_id(),
        "providers": factory.list_providers(),
    }


@router.route("GET", "/api/models")
def list_models(req: Request) -> Response:
    factory = req.app.provider_factory
    return HTTPStatus.OK, {
        "success": True,
        "provider": factory.get_active_provider_id(),
        "models": factory.get_active_provider().list_models(),
    }
