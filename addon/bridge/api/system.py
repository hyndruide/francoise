"""System routes: status/health, RTK stats, MCP, HA inventory, Assist /api/process."""

import json
import logging
import shutil
import subprocess
import threading
import time
from http import HTTPStatus
from pathlib import Path
from typing import Any, Dict, Optional

from bridge.httpd.router import Request, Response, Router
from bridge.services.turns import inject_system_prompt, run_sync_turn
from bridge.version import VERSION

logger = logging.getLogger("chassitant.server")
router = Router()

# Cache for RTK status to avoid subprocess latency on resource-constrained systems
_RTK_CACHE_TTL = 30.0
_rtk_cache: Dict[str, Any] = {"payload": None, "time": 0.0}
_rtk_lock = threading.Lock()


@router.route("GET", "/api/status")
@router.route("GET", "/api/health")
def status(req: Request) -> Response:
    app = req.app
    provider = app.provider_factory.get_active_provider()
    auth_ok, auth_msg = provider.check_auth(timeout=5)
    is_agy = provider.provider_id == "agy"
    return HTTPStatus.OK, {
        "success": True,
        "version": VERSION,
        "active_provider": provider.provider_id,
        "provider_name": provider.display_name,
        "provider_authenticated": auth_ok,
        "provider_status_message": auth_msg,
        "agy_binary": app.agy_client.binary_path,
        "agy_installed": app.agy_client.is_installed(),
        "agy_authenticated": auth_ok if is_agy else app.agy_client.is_installed(),
        "agy_status_message": auth_msg if is_agy else "Inactif",
        "mcp_servers": app.mcp_manager.list_mcp_servers(),
        "models_count": len(provider.list_models()),
    }


def _find_rtk() -> Optional[str]:
    rtk_bin = shutil.which("rtk")
    if rtk_bin:
        return rtk_bin
    for cand in (Path("/usr/local/bin/rtk"), Path("/usr/bin/rtk"), Path.home() / ".local" / "bin" / "rtk"):
        if cand.is_file():
            return str(cand)
    return None


@router.route("GET", "/api/rtk/status")
def rtk_status(req: Request) -> Response:
    rtk_bin = _find_rtk()
    if not rtk_bin:
        return HTTPStatus.OK, {
            "success": True,
            "installed": False,
            "message": "Le binaire 'rtk' n'est pas installé sur ce système.",
        }

    now = time.time()
    with _rtk_lock:
        cached = _rtk_cache["payload"]
        if cached and now - _rtk_cache["time"] < _RTK_CACHE_TTL:
            return HTTPStatus.OK, cached

    try:
        res = subprocess.run([rtk_bin, "gain", "--format", "json"], capture_output=True, text=True, timeout=8, check=False)
        gain_data = json.loads(res.stdout) if res.stdout.strip() else {}
        payload = {
            "success": True,
            "installed": True,
            "binary_path": rtk_bin,
            "summary": gain_data.get("summary", {}),
        }
        with _rtk_lock:
            _rtk_cache["payload"] = payload
            _rtk_cache["time"] = now
        return HTTPStatus.OK, payload
    except Exception as ex:
        logger.warning("Error querying rtk gain: %s", ex)
        with _rtk_lock:
            if _rtk_cache["payload"]:
                return HTTPStatus.OK, _rtk_cache["payload"]
        return HTTPStatus.OK, {
            "success": True,
            "installed": True,
            "binary_path": rtk_bin,
            "summary": {"total_commands": 0, "total_saved": 0, "avg_savings_pct": 0.0},
            "error": str(ex),
        }


@router.route("GET", "/api/mcp/list")
def mcp_list(req: Request) -> Response:
    return HTTPStatus.OK, {"success": True, "servers": req.app.mcp_manager.list_mcp_servers()}


@router.route("POST", "/api/mcp/setup")
def mcp_setup(req: Request) -> Response:
    mcp = req.app.mcp_manager
    success, msg = mcp.auto_configure_homeassistant_mcp(custom_token=req.body.get("token"), custom_url=req.body.get("url"))
    return HTTPStatus.OK, {"success": success, "message": msg, "servers": mcp.list_mcp_servers()}


_INVENTORY_CATEGORIES = ("weather", "climates", "temperatures", "energy_heating", "covers", "lights", "switches")


@router.route("GET", "/api/inventory")
def get_inventory(req: Request) -> Response:
    inventory_path = Path("/data/ha_inventory.json")
    if not inventory_path.is_file():
        inventory_path = Path(__file__).resolve().parent.parent.parent / "ha_inventory.json"
    if inventory_path.is_file():
        try:
            data = json.loads(inventory_path.read_text(encoding="utf-8"))
            return HTTPStatus.OK, {
                "success": True,
                "inventory": data,
                "counts": {k: len(data.get(k, [])) for k in _INVENTORY_CATEGORIES},
                "scanned_at": data.get("scanned_at"),
            }
        except Exception as ex:
            logger.debug("Error reading inventory file: %s", ex)

    res = req.app.ha_indexer.run_indexing()
    return HTTPStatus.OK, {
        "success": True,
        "inventory": res.get("data"),
        "counts": res.get("counts"),
        "scanned_at": res.get("scanned_at"),
    }


@router.route("POST", "/api/inventory/scan")
def scan_inventory(req: Request) -> Response:
    logger.info("Triggered on-demand Home Assistant knowledge re-indexing...")
    res = req.app.ha_indexer.run_indexing()
    return HTTPStatus.OK, {
        "success": res.get("success", True),
        "counts": res.get("counts"),
        "scanned_at": res.get("scanned_at"),
        "inventory": res.get("data"),
    }


@router.route("POST", "/api/process")
@router.route("POST", "/api/chat")
def process(req: Request) -> Response:
    """Backward-compatible endpoint used by the Home Assistant Assist integration."""
    app = req.app
    prompt = req.body.get("prompt", "")
    if not prompt:
        return HTTPStatus.BAD_REQUEST, {"success": False, "error": "Prompt requis"}

    conv_id = req.body.get("conversation_id")
    pre_prompt = req.body.get("system_prompt") or app.auth_manager.get_pre_prompt()
    effective_prompt = prompt if conv_id else inject_system_prompt(prompt, pre_prompt, "Consignes système")

    result = run_sync_turn(
        app.provider_factory.get_active_provider(),
        app.agy_client,
        effective_prompt,
        conv_id,
        req.body.get("model"),
        req.body.get("effort") or app.auth_manager.get_default_effort(),
        int(req.body.get("timeout", 300)),
        app.auth_manager.get_skip_permissions(),
    )
    return (HTTPStatus.OK if result.get("success") else HTTPStatus.INTERNAL_SERVER_ERROR), result
