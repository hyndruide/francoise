"""Declarative routing with authentication on by default.

Routes are declared with a decorator::

    router = Router()

    @router.route("POST", "/api/conversations/{conv_id}/send")
    def send(req: Request, conv_id: str) -> Response: ...

    @router.route("GET", "/api/auth/status", public=True)
    def auth_status(req: Request) -> Response: ...

Every route requires authorization unless it is explicitly declared ``public``,
so forgetting the check on a new route is not possible.
"""

import re
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Pattern, Tuple, Union

if TYPE_CHECKING:  # pragma: no cover
    from bridge.httpd.handler import ChassitantRequestHandler

# A handler returns (status, json_payload), or None when it already wrote the
# response itself (e.g. a Server-Sent Events stream).
Response = Optional[Tuple[Union[int, HTTPStatus], Dict[str, Any]]]
HandlerFunc = Callable[..., Response]

_PARAM_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def _compile(template: str) -> Pattern[str]:
    """Turn "/api/conversations/{conv_id}" into an anchored regex."""
    parts: List[str] = []
    pos = 0
    for m in _PARAM_RE.finditer(template):
        parts.append(re.escape(template[pos:m.start()]))
        parts.append(f"(?P<{m.group(1)}>[^/]+)")
        pos = m.end()
    parts.append(re.escape(template[pos:]))
    return re.compile("^" + "".join(parts) + "$")


@dataclass
class Route:
    method: str
    template: str
    handler: HandlerFunc
    public: bool = False
    pattern: Pattern[str] = field(init=False)

    def __post_init__(self) -> None:
        self.method = self.method.upper()
        self.pattern = _compile(self.template)


class Request:
    """What a route handler gets: the parsed request plus the server services."""

    def __init__(self, handler: "ChassitantRequestHandler", path: str, body: Dict[str, Any]) -> None:
        self.handler = handler
        self.path = path
        self.body = body
        self.app = handler.server  # ChassitantBridgeServer: auth_manager, conv_store, ...

    def send_json(self, status: Union[int, HTTPStatus], data: Dict[str, Any]) -> None:
        self.handler.send_json(status, data)


class Router:
    def __init__(self) -> None:
        self.routes: List[Route] = []

    def route(self, method: str, template: str, public: bool = False) -> Callable[[HandlerFunc], HandlerFunc]:
        def decorator(func: HandlerFunc) -> HandlerFunc:
            self.routes.append(Route(method, template, func, public))
            return func

        return decorator

    def include(self, other: "Router") -> None:
        self.routes.extend(other.routes)

    def match(self, method: str, path: str) -> Tuple[Optional[Route], Dict[str, str], List[str]]:
        """Return (route, path_params, allowed_methods_for_path)."""
        allowed: List[str] = []
        for route in self.routes:
            m = route.pattern.match(path)
            if not m:
                continue
            if route.method == method.upper():
                return route, m.groupdict(), allowed
            allowed.append(route.method)
        return None, {}, allowed
