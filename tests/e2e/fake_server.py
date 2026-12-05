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


def reply_for(prompt: str) -> str:
    """Echo the user's prompt and include Markdown, to exercise rendering."""
    user_text = prompt.split("\n\n")[-1]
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
