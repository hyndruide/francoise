"""Bridge server with fake providers, serving the real web UI, for Playwright tests.

Usage: python3 tests/e2e/fake_server.py [port]
Nothing here needs agy, codex or Home Assistant.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from bridge.agy_client import AgyClient  # noqa: E402
from bridge.auth_manager import AuthManager  # noqa: E402
from bridge.conversation_store import ConversationStore  # noqa: E402
from bridge.server import ChassitantBridgeServer  # noqa: E402
from fakes import FakeProvider, fake_indexer, fake_mcp_manager, fake_provider_factory  # noqa: E402


VISUALS_REPLY = """Voici le fonctionnement :

```mermaid
flowchart LR
  PAC["Pompe à chaleur"] --> V{"Vanne 3 voies"}
  V -->|"priorité ECS"| B["Ballon 190 L"]
  V --> R["Radiateurs"]
```

```chart
{"type": "line", "title": "Température du ballon", "series": [
  {"name": "Ballon", "unit": "°C", "data": [["2026-12-05T13:00:00+01:00", 38.8], ["2026-12-05T14:00:00+01:00", 46.2],
   ["2026-12-05T15:00:00+01:00", 51.0], ["2026-12-05T16:00:00+01:00", 54.0]]},
  {"name": "Extérieur", "unit": "°C", "data": [["2026-12-05T13:00:00+01:00", 12.6], ["2026-12-05T16:00:00+01:00", 11.2]]}
]}
```

```chart
{"type": "bar", "title": "Consommation par jour", "series": [
  {"name": "Eau chaude", "unit": "kWh", "data": [["3 déc.", 2.58], ["4 déc.", 2.33], ["5 déc.", 2.85]]},
  {"name": "Chauffage", "unit": "kWh", "data": [["3 déc.", 11.86], ["4 déc.", 12.98], ["5 déc.", 12.02]]}
]}
```

```chart
{"series": [{"name": "x", "data": "pas une liste"}]}
```

```chart
{"type": "bar", "title": "Chauffage par jour", "period": "day", "start": "2026-12-03", "end": "2026-12-06",
 "series": [{"entity_id": "sensor.pac_chauffage", "name": "Chauffage", "stat": "change"}]}
```
"""


def fake_chart_values(spec, base_url, token):
    """/api/chart-data without Home Assistant: fixed daily values for the entity series."""
    days = ["2026-12-03T00:00:00+01:00", "2026-12-04T00:00:00+01:00", "2026-12-05T00:00:00+01:00"]
    series = [{"name": s.get("name") or s["entity_id"], "unit": "kWh", "data": [[d, v] for d, v in zip(days, [11.86, 12.98, 12.02])]}
              if s.get("entity_id") else s for s in spec["series"]]
    return {"series": series, "warnings": []}


def reply_for(prompt: str) -> str:
    """Echo the user's prompt and include Markdown, to exercise rendering."""
    user_text = prompt.split("\n\n")[-1]
    if "schéma" in user_text.lower():
        return VISUALS_REPLY
    return f"Vous avez dit : **{user_text}**\n\n```yaml\ntype: light\nentity: light.cuisine\n```"


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18300
    data_dir = Path(tempfile.mkdtemp(prefix="chassitant-e2e-"))
    os.environ["CHASSITANT_NOTES_PATH"] = str(data_dir / "HA_NOTES.md")
    os.environ["CHASSITANT_DOCS_DIR"] = str(data_dir / "docs")
    with mock.patch.object(AuthManager, "_read_addon_options", return_value={}):
        auth = AuthManager(config_dir=data_dir)
    # Keep /api/settings deterministic regardless of the host's /data/options.json.
    AuthManager._read_addon_options = staticmethod(lambda: {})  # type: ignore[assignment]

    from bridge.providers import chart_data, ha_tools
    mock.patch.object(chart_data, "resolve_chart", side_effect=fake_chart_values).start()
    mock.patch.object(ha_tools, "get_token", return_value="fake-token").start()

    provider = FakeProvider(reply_fn=reply_for)
    server = ChassitantBridgeServer(
        ("127.0.0.1", port),
        auth,
        AgyClient(),
        conv_store=ConversationStore(data_dir=data_dir),
        mcp_manager=fake_mcp_manager(),
        web_dir=ROOT / "addon" / "web",
        ha_indexer=fake_indexer(),
        provider_factory=fake_provider_factory(provider),
    )
    print(f"E2E fake bridge on http://127.0.0.1:{port}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
