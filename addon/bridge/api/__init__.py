"""API route modules. ``build_router()`` assembles them into one router."""

from bridge.httpd.router import Router


def build_router() -> Router:
    from bridge.api import conversations, providers, settings, system

    router = Router()
    for module in (conversations, providers, settings, system):
        router.include(module.router)
    return router
