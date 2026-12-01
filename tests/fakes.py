"""Test doubles shared by the API contract tests and the end-to-end UI tests."""

from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from unittest import mock


class FakeProvider:
    """Minimal stand-in for a BaseProvider that answers instantly."""

    provider_id = "fake"
    display_name = "Fake Provider"

    def __init__(self, reply: str = "Bonjour depuis le faux provider", reply_fn: Optional[Callable[[str], str]] = None) -> None:
        self.reply = reply
        self.reply_fn = reply_fn
        self.calls: List[Dict[str, Any]] = []

    def check_auth(self, timeout: int = 15) -> Tuple[bool, str]:
        return True, "Authentification active (fake)."

    def list_models(self) -> List[Dict[str, str]]:
        return [{"id": "fake-model", "name": "Fake Model"}]

    def get_quota_status(self) -> Dict[str, Any]:
        return {"provider": self.provider_id, "display_name": self.display_name, "summary": "Illimité (fake)"}

    def process_stream(self, prompt: str, **kwargs: Any) -> Iterator[Dict[str, Any]]:
        self.calls.append({"prompt": prompt, **kwargs})
        reply = self.reply_fn(prompt) if self.reply_fn else self.reply
        half = len(reply) // 2
        yield {"type": "text_delta", "delta": reply[:half]}
        yield {"type": "text_delta", "delta": reply[half:]}
        yield {"type": "done", "response": reply, "usage": {"total_tokens": 42}}


FAKE_INVENTORY: Dict[str, Any] = {
    "weather": [{"entity_id": "weather.home", "name": "Météo Maison", "state": "sunny"}],
    "climates": [{"entity_id": "climate.salon", "name": "Salon", "state": "heat"}],
    "temperatures": [],
    "energy_heating": [],
    "covers": [{"entity_id": "cover.salon", "name": "Volet Salon", "state": "open"}],
    "lights": [
        {"entity_id": "light.cuisine", "name": "Cuisine", "state": "on"},
        {"entity_id": "light.bureau", "name": "Bureau", "state": "off"},
    ],
    "switches": [],
    "scanned_at": "2026-12-01T08:00:00",
}


def fake_indexer() -> mock.Mock:
    indexer = mock.Mock()
    indexer.load_cached_inventory.return_value = None  # force run_indexing()
    counts = {k: len(v) for k, v in FAKE_INVENTORY.items() if isinstance(v, list)}
    indexer.run_indexing.return_value = {
        "success": True,
        "data": FAKE_INVENTORY,
        "counts": counts,
        "scanned_at": FAKE_INVENTORY["scanned_at"],
    }
    return indexer


def fake_mcp_manager() -> mock.Mock:
    mcp = mock.Mock()
    mcp.list_mcp_servers.return_value = [{"name": "homeassistant"}]
    mcp.auto_configure_homeassistant_mcp.return_value = (True, "MCP configuré")
    return mcp


def fake_provider_factory(provider: FakeProvider) -> mock.Mock:
    factory = mock.Mock()
    factory.get_active_provider.return_value = provider
    factory.get_active_provider_id.return_value = provider.provider_id
    factory.list_providers.return_value = [
        {"id": provider.provider_id, "name": provider.display_name, "models": provider.list_models(), "config": {}}
    ]
    factory.get_all_quotas.return_value = {}
    factory.set_active_provider.return_value = True
    return factory
