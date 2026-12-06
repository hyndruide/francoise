"""Read-only history and long-term statistics tools for the API-key providers.

- ha_get_history: REST ``GET /api/history/period/<start>`` (state changes and
  numeric values of a few entities over a period).
- ha_get_statistics: WebSocket ``recorder/statistics_during_period`` (hourly,
  daily, weekly or monthly Recorder statistics: kWh consumed, mean/min/max).

Results are compacted (downsampled, local times, no attributes) so a week of a
temperature sensor fits in a tool result. The WebSocket client is a minimal
stdlib one: the bridge has no WebSocket dependency.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import socket
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("chassitant.providers.ha_history")

HTTP_TIMEOUT = 30
WS_TIMEOUT = 30
MAX_ENTITIES = 10
MAX_HISTORY_POINTS = 150  # per entity, after downsampling
MAX_HISTORY_DAYS = 31
MAX_STAT_ROWS = 400  # per statistic
PERIODS = ("5minute", "hour", "day", "week", "month")
DEFAULT_SPAN = {"5minute": timedelta(hours=6), "hour": timedelta(hours=48), "day": timedelta(days=7),
                "week": timedelta(weeks=8), "month": timedelta(days=365)}
STAT_TYPES = ("change", "mean", "min", "max", "sum", "state")

HISTORY_TOOL_NAMES = ("ha_get_history", "ha_get_statistics")

HISTORY_TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "ha_get_history",
            "description": (
                "Lecture seule. Évolution des états et valeurs d'une ou plusieurs entités sur une période "
                "(ex. température ECS ou extérieure, puissance, compteur kWh sur les derniers jours). Renvoie les "
                "points (heure locale, valeur), sous-échantillonnés si nombreux, et min/max/moyenne pour les valeurs "
                "numériques. Pour comparer des consommations jour par jour ou mois par mois, préfère ha_get_statistics."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "entity_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "entity_id exacts (10 au plus), ex. ['sensor.temperature_ecs'].",
                    },
                    "start_time": {
                        "type": "string",
                        "description": "Début ISO 8601 (ex. '2026-12-01T00:00:00', heure locale de la maison). Par défaut : fin - hours.",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "Fin ISO 8601. Par défaut : maintenant.",
                    },
                    "hours": {
                        "type": "number",
                        "description": "Durée en heures quand start_time est absent (24 par défaut, 744 au plus).",
                    },
                },
                "required": ["entity_ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ha_get_statistics",
            "description": (
                "Lecture seule. Statistiques à long terme du Recorder (celles de l'onglet Énergie) : par période "
                "(hour, day, week, month), 'change' = consommation/variation sur la période (kWh, m³), et "
                "mean/min/max pour les capteurs de mesure. Idéal pour comparer un jour ou un mois à l'autre. "
                "statistic_ids = entity_id des capteurs (ou id externe comme 'sensor.compteur_energie')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "statistic_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Identifiants de statistiques (10 au plus), en général l'entity_id du capteur.",
                    },
                    "period": {
                        "type": "string",
                        "enum": list(PERIODS),
                        "description": "Granularité : hour, day (par défaut), week, month (ou 5minute).",
                    },
                    "start_time": {
                        "type": "string",
                        "description": "Début ISO 8601 (heure locale de la maison). Par défaut : 48 h (hour), 7 jours (day), 8 semaines (week), 12 mois (month) avant la fin.",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "Fin ISO 8601. Par défaut : maintenant.",
                    },
                    "types": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(STAT_TYPES)},
                        "description": "Valeurs voulues (par défaut change, mean, min, max).",
                    },
                },
                "required": ["statistic_ids"],
            },
        },
    },
]


def is_history_tool(name: str) -> bool:
    return name in HISTORY_TOOL_NAMES


def valid_history_input(name: str, args: Dict[str, Any]) -> bool:
    key = "entity_ids" if name == "ha_get_history" else "statistic_ids"
    ids = args.get(key)
    return isinstance(ids, (list, str)) and bool(ids)


# --------------------------------------------------------------------------- #
# Time helpers
_tz_cache: Dict[str, Any] = {}


def _home_tz(base_url: str, token: str) -> Any:
    """Home Assistant's time zone (from /api/config), cached; UTC if unknown."""
    if "tz" in _tz_cache:
        return _tz_cache["tz"]
    tz: Any = timezone.utc
    try:
        from zoneinfo import ZoneInfo

        req = urllib.request.Request(f"{base_url}/api/config", headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            name = json.loads(resp.read().decode("utf-8")).get("time_zone")
        if name:
            tz = ZoneInfo(name)
            _tz_cache["tz"] = tz
    except Exception as err:  # keep UTC, retry next call
        logger.warning("Home Assistant time zone unavailable: %s", err)
    return tz


def _parse_time(value: Any, tz: Any) -> Optional[datetime]:
    """ISO 8601 string -> aware datetime (naive = home local time). None if absent."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    text = str(value).strip().replace(" ", "T", 1)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if len(text) == 10:  # date only
        text += "T00:00:00"
    dt = datetime.fromisoformat(text)
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt


def _resolve_range(args: Dict[str, Any], tz: Any, default_span: timedelta) -> Tuple[datetime, datetime]:
    end = _parse_time(args.get("end_time"), tz) or datetime.now(timezone.utc)
    span = default_span
    hours = args.get("hours")
    if isinstance(hours, (int, float)) and hours > 0:
        span = timedelta(hours=float(hours))
    start = _parse_time(args.get("start_time"), tz) or end - span
    if start >= end:
        raise ValueError("start_time doit précéder end_time")
    return start, end


def _local(value: Any, tz: Any) -> Any:
    """HA timestamp (ISO string or epoch seconds/ms) -> local ISO string without microseconds."""
    try:
        if isinstance(value, (int, float)):
            seconds = value / 1000 if value > 1e11 else value
            dt = datetime.fromtimestamp(seconds, timezone.utc)
        else:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.astimezone(tz).replace(microsecond=0).isoformat()
    except (ValueError, TypeError, OSError):
        return value


def _ids(value: Any) -> List[str]:
    if isinstance(value, str):
        value = value.split(",")
    return [str(v).strip() for v in (value or []) if str(v).strip()]


def _number(value: Any) -> Optional[float]:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n == n and n not in (float("inf"), float("-inf")) else None


def _round(value: float) -> float:
    return round(value, 3)


def _downsample(points: List[Any], limit: int) -> List[Any]:
    if len(points) <= limit:
        return points
    step = (len(points) - 1) / (limit - 1)
    return [points[round(i * step)] for i in range(limit)]


# --------------------------------------------------------------------------- #
# ha_get_history (REST)
def get_history(base_url: str, token: str, args: Dict[str, Any]) -> Dict[str, Any]:
    entity_ids = _ids(args.get("entity_ids") or args.get("entity_id"))
    if not entity_ids:
        return {"error": "entity_ids requis"}
    if len(entity_ids) > MAX_ENTITIES:
        return {"error": f"{MAX_ENTITIES} entités au plus par appel."}
    tz = _home_tz(base_url, token)
    start, end = _resolve_range(args, tz, timedelta(hours=24))
    if end - start > timedelta(days=MAX_HISTORY_DAYS):
        return {"error": f"Période limitée à {MAX_HISTORY_DAYS} jours : utilise ha_get_statistics pour une période plus longue."}

    query = urllib.parse.urlencode({
        "filter_entity_id": ",".join(entity_ids),
        "end_time": end.isoformat(),
        "minimal_response": "",
    })
    url = f"{base_url}/api/history/period/{urllib.parse.quote(start.isoformat(), safe='')}?{query}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    out: Dict[str, Any] = {"start": _local(start.isoformat(), tz), "end": _local(end.isoformat(), tz), "entities": []}
    seen = set()
    for series in data or []:
        if not series:
            continue
        first = series[0]
        eid = first.get("entity_id") or ""
        seen.add(eid)
        attrs = first.get("attributes") or {}
        points = [[_local(s.get("last_changed") or s.get("last_updated"), tz), s.get("state")] for s in series]
        entry: Dict[str, Any] = {"entity_id": eid}
        if attrs.get("friendly_name"):
            entry["name"] = attrs["friendly_name"]
        if attrs.get("unit_of_measurement"):
            entry["unit"] = attrs["unit_of_measurement"]
        values = [n for n in (_number(p[1]) for p in points) if n is not None]
        if values:
            entry["numeric"] = {"min": _round(min(values)), "max": _round(max(values)),
                                "mean": _round(sum(values) / len(values)),
                                "first": _round(values[0]), "last": _round(values[-1])}
            if len(values) < len(points):
                # Keep only numeric points (drop unavailable/unknown) for a cleaner curve.
                entry["non_numeric_states"] = len(points) - len(values)
                points = [[p[0], _number(p[1])] for p in points if _number(p[1]) is not None]
            else:
                points = [[p[0], _number(p[1])] for p in points]
        entry["count"] = len(points)
        entry["points"] = _downsample(points, MAX_HISTORY_POINTS)
        if len(points) > MAX_HISTORY_POINTS:
            entry["note"] = f"{len(points)} points, {MAX_HISTORY_POINTS} gardés à intervalles réguliers."
        out["entities"].append(entry)
    missing = [e for e in entity_ids if e not in seen]
    if missing:
        out["missing"] = missing
        out["note"] = "Pas d'historique pour certaines entités (entity_id inexact ou non enregistré par le Recorder)."
    return out


# --------------------------------------------------------------------------- #
# Minimal WebSocket client (RFC 6455, client side, text frames only)
def _websocket_url(base_url: str) -> str:
    from bridge.ha_mcp_launcher import websocket_url

    return websocket_url(base_url)


class _WebSocket:
    def __init__(self, url: str, timeout: float = WS_TIMEOUT) -> None:
        parsed = urllib.parse.urlparse(url)
        secure = parsed.scheme == "wss"
        port = parsed.port or (443 if secure else 80)
        sock = socket.create_connection((parsed.hostname, port), timeout=timeout)
        if secure:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=parsed.hostname)
        self.sock = sock
        self._buf = b""
        key = base64.b64encode(os.urandom(16)).decode()
        host = parsed.netloc
        path = parsed.path or "/"
        request = (
            f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(request.encode())
        while b"\r\n\r\n" not in self._buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket : connexion fermée pendant la négociation")
            self._buf += chunk
        head, self._buf = self._buf.split(b"\r\n\r\n", 1)
        status = head.split(b"\r\n", 1)[0].decode(errors="replace")
        if " 101 " not in status + " ":
            raise ConnectionError(f"WebSocket refusé : {status}")

    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("WebSocket : connexion fermée")
            self._buf += chunk
        data, self._buf = self._buf[:n], self._buf[n:]
        return data

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack("!H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack("!Q", n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def send_json(self, msg: Dict[str, Any]) -> None:
        self._send_frame(0x1, json.dumps(msg).encode())

    def recv_json(self) -> Dict[str, Any]:
        message = b""
        while True:
            b1, b2 = self._read(2)
            opcode, fin = b1 & 0x0F, b1 & 0x80
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read(8))[0]
            mask = self._read(4) if b2 & 0x80 else b""
            payload = self._read(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise ConnectionError("WebSocket fermé par Home Assistant")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode in (0x0, 0x1, 0x2):
                message += payload
                if fin:
                    return json.loads(message.decode("utf-8"))

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class HASession:
    """An authenticated Home Assistant WebSocket session: commands, and events of subscriptions."""

    def __init__(self, base_url: str, token: str, timeout: float = WS_TIMEOUT) -> None:
        self.ws = _WebSocket(_websocket_url(base_url), timeout)
        self._next_id = 0
        self._events: Dict[int, List[Dict[str, Any]]] = {}
        try:
            if self.ws.recv_json().get("type") != "auth_required":
                raise ConnectionError("WebSocket : réponse inattendue de Home Assistant")
            self.ws.send_json({"type": "auth", "access_token": token})
            auth = self.ws.recv_json()
            if auth.get("type") != "auth_ok":
                raise PermissionError(auth.get("message") or "WebSocket : authentification refusée")
        except BaseException:
            self.ws.close()
            raise

    def __enter__(self) -> "HASession":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _stash(self, msg: Dict[str, Any]) -> None:
        if msg.get("type") == "event" and isinstance(msg.get("id"), int):
            self._events.setdefault(msg["id"], []).append(msg.get("event"))

    def command(self, command: Dict[str, Any]) -> Any:
        """Send one command and return its result (raises on failure). Returns its id in ``last_id``."""
        self._next_id += 1
        cmd_id = self.last_id = self._next_id
        self.ws.send_json({"id": cmd_id, **command})
        while True:
            msg = self.ws.recv_json()
            if msg.get("id") == cmd_id and msg.get("type") == "result":
                break
            self._stash(msg)
        if not msg.get("success"):
            err = msg.get("error") or {}
            raise RuntimeError(f"{command['type']} : {err.get('message') or err}")
        return msg.get("result")

    def next_event(self, sub_id: int, timeout: float) -> Optional[Dict[str, Any]]:
        """Next event of the subscription ``sub_id``, or None after ``timeout`` seconds."""
        deadline = time.monotonic() + timeout
        while True:
            queued = self._events.get(sub_id)
            if queued:
                return queued.pop(0)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self.ws.sock.settimeout(remaining)
            try:
                msg = self.ws.recv_json()
            except socket.timeout:
                return None
            self._stash(msg)

    def close(self) -> None:
        self.ws.close()


def ws_commands(base_url: str, token: str, commands: List[Dict[str, Any]]) -> List[Any]:
    """Authenticate on the HA WebSocket API, run the commands in order, return their results."""
    with HASession(base_url, token) as session:
        return [session.command(command) for command in commands]


# --------------------------------------------------------------------------- #
# ha_get_statistics (WebSocket)
def get_statistics(base_url: str, token: str, args: Dict[str, Any]) -> Dict[str, Any]:
    statistic_ids = _ids(args.get("statistic_ids") or args.get("statistic_id"))
    if not statistic_ids:
        return {"error": "statistic_ids requis"}
    if len(statistic_ids) > MAX_ENTITIES:
        return {"error": f"{MAX_ENTITIES} statistiques au plus par appel."}
    period = str(args.get("period") or "day").strip().lower()
    if period not in PERIODS:
        return {"error": f"period doit valoir {', '.join(PERIODS)}"}
    types = [t for t in _ids(args.get("types")) if t in STAT_TYPES] or ["change", "mean", "min", "max"]
    tz = _home_tz(base_url, token)
    start, end = _resolve_range(args, tz, DEFAULT_SPAN[period])

    stats, metadata = ws_commands(base_url, token, [
        {"type": "recorder/statistics_during_period", "start_time": start.isoformat(), "end_time": end.isoformat(),
         "statistic_ids": statistic_ids, "period": period, "types": types},
        {"type": "recorder/get_statistics_metadata", "statistic_ids": statistic_ids},
    ])
    meta_by_id = {m.get("statistic_id"): m for m in metadata or [] if isinstance(m, dict)}

    out: Dict[str, Any] = {"period": period, "start": _local(start.isoformat(), tz),
                           "end": _local(end.isoformat(), tz), "statistics": []}
    for sid in statistic_ids:
        meta = meta_by_id.get(sid) or {}
        rows = []
        for row in (stats or {}).get(sid) or []:
            item: Dict[str, Any] = {"start": _local(row.get("start"), tz)}
            for t in types:
                n = _number(row.get(t))
                if n is not None:
                    item[t] = _round(n)
            rows.append(item)
        entry: Dict[str, Any] = {"statistic_id": sid}
        if meta.get("name"):
            entry["name"] = meta["name"]
        unit = meta.get("statistics_unit_of_measurement") or meta.get("display_unit_of_measurement")
        if unit:
            entry["unit"] = unit
        if not meta and not rows:
            entry["note"] = "Statistique inconnue : le capteur n'a pas de state_class (pas de statistiques long terme) ou l'id est inexact."
        changes = [r["change"] for r in rows if "change" in r]
        if changes:
            entry["total_change"] = _round(sum(changes))
        if len(rows) > MAX_STAT_ROWS:
            entry["note"] = f"{len(rows)} lignes, seules les {MAX_STAT_ROWS} dernières sont gardées : élargis la période (day/month)."
            rows = rows[-MAX_STAT_ROWS:]
        entry["rows"] = rows
        out["statistics"].append(entry)
    return out


# --------------------------------------------------------------------------- #
def execute_history_tool(name: str, arguments: Dict[str, Any], base_url: str, token: str) -> Dict[str, Any]:
    args = {k: v for k, v in (arguments or {}).items() if v is not None}
    try:
        if name == "ha_get_history":
            return get_history(base_url, token, args)
        if name == "ha_get_statistics":
            return get_statistics(base_url, token, args)
        return {"error": f"Outil inconnu : {name}"}
    except urllib.error.HTTPError as err:
        try:
            body = err.read().decode("utf-8")[:500]
        except Exception:
            body = str(err)
        logger.error("HTTP error executing %s: %s", name, body)
        return {"error": f"Erreur Home Assistant ({err.code}): {body}"}
    except ValueError as err:
        return {"error": f"Paramètre invalide : {err}"}
    except Exception as err:
        logger.error("%s failed: %s", name, err)
        return {"error": str(err)}
