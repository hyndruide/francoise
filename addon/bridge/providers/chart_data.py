"""Data for the ```chart blocks that point at Home Assistant entities.

The assistant does not copy measurements into its reply: a chart block names
the entities and the period, and the web UI asks this module for the values
(``POST /api/chart-data``). Replies stay short, cost no output tokens for the
data, and the curve shows exactly what the Recorder holds.

Spec (the JSON of the block)::

    {"type": "line", "title": "...", "start": "2026-11-25", "end": "2026-12-05",
     "period": "hour",
     "series": [{"entity_id": "sensor.pac_conso", "name": "Chauffage", "stat": "change"},
                {"entity_id": "sensor.temp_ext", "name": "Extérieur"}]}

- ``period``: ``raw`` (every recorded state, from the history), or ``5minute``,
  ``hour``, ``day``, ``week``, ``month`` (long-term statistics). Default:
  ``hour`` up to 7 days, ``day`` beyond.
- ``stat``: ``change`` (consumption per period, the default for meters),
  ``mean`` (default otherwise), ``min``, ``max``, ``state``.
- A series without statistics (no ``state_class``) falls back to its history.
- ``start``/``end`` (or ``hours``): local ISO dates; default the last 24 h.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from bridge.providers import ha_history_tools as hist

logger = logging.getLogger("chassitant.providers.chart_data")

MAX_SERIES = 10
MAX_POINTS = 2000  # per series, after downsampling
MAX_RAW_DAYS = 31
MAX_STAT_DAYS = 3 * 366
STAT_PERIODS = ("5minute", "hour", "day", "week", "month")
STATS = ("change", "mean", "min", "max", "state")


def is_reference_series(series: Any) -> bool:
    return isinstance(series, dict) and isinstance(series.get("entity_id"), str) and not series.get("data")


def _range(spec: Dict[str, Any], tz: Any) -> Tuple[datetime, datetime]:
    args = {
        "start_time": spec.get("start") or spec.get("start_time"),
        "end_time": spec.get("end") or spec.get("end_time"),
        "hours": spec.get("hours"),
    }
    return hist._resolve_range(args, tz, timedelta(hours=24))


def _fetch_history(base_url: str, token: str, ids: List[str], start: datetime, end: datetime) -> Dict[str, Any]:
    query = urllib.parse.urlencode({
        "filter_entity_id": ",".join(ids),
        "end_time": end.isoformat(),
        "minimal_response": "",
    })
    url = f"{base_url}/api/history/period/{urllib.parse.quote(start.isoformat(), safe='')}?{query}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=hist.HTTP_TIMEOUT) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    out: Dict[str, Any] = {}
    for states in data or []:
        if not states:
            continue
        first = states[0]
        attrs = first.get("attributes") or {}
        points = []
        for s in states:
            value = hist._number(s.get("state"))
            if value is not None:
                points.append([s.get("last_changed") or s.get("last_updated"), value])
        out[first.get("entity_id") or ""] = {
            "name": attrs.get("friendly_name"),
            "unit": attrs.get("unit_of_measurement"),
            "points": points,
        }
    return out


def _pick_stat(requested: Any, meta: Dict[str, Any], rows: List[Dict[str, Any]]) -> str:
    stat = str(requested or "").strip().lower()
    if stat not in STATS:
        stat = "change" if meta.get("has_sum") else "mean"
    if not any(row.get(stat) is not None for row in rows):
        for other in ("mean", "state", "change"):
            if any(row.get(other) is not None for row in rows):
                return other
    return stat


def resolve_chart(spec: Dict[str, Any], base_url: str, token: str) -> Dict[str, Any]:
    """Values of the entity series of ``spec``: {"series": [...], "warnings": [...]}."""
    series_in = spec.get("series") if isinstance(spec, dict) else None
    if not isinstance(series_in, list) or not series_in:
        return {"error": "« series » doit être une liste non vide"}
    refs = [(i, s) for i, s in enumerate(series_in) if is_reference_series(s)]
    if len(refs) > MAX_SERIES:
        return {"error": f"{MAX_SERIES} entités au plus par graphique"}
    if not refs:
        return {"series": series_in, "warnings": []}

    tz = hist._home_tz(base_url, token)
    try:
        start, end = _range(spec, tz)
    except ValueError as err:
        return {"error": f"Période invalide : {err}"}
    span = end - start
    period = str(spec.get("period") or "").strip().lower()
    if period not in STAT_PERIODS and period != "raw":
        period = "hour" if span <= timedelta(days=7) else "day"
    warnings: List[str] = []
    if period != "raw" and span > timedelta(days=MAX_STAT_DAYS):
        return {"error": f"Période limitée à {MAX_STAT_DAYS} jours"}

    ids = list(dict.fromkeys(s["entity_id"].strip() for _, s in refs))
    resolved: Dict[str, Dict[str, Any]] = {}  # entity_id -> {name, unit, rows|points}
    need_history = ids if period == "raw" else []

    if period != "raw":
        stats, metadata = hist.ws_commands(base_url, token, [
            {"type": "recorder/statistics_during_period", "start_time": start.isoformat(),
             "end_time": end.isoformat(), "statistic_ids": ids, "period": period, "types": list(STATS)},
            {"type": "recorder/get_statistics_metadata", "statistic_ids": ids},
        ])
        meta_by_id = {m.get("statistic_id"): m for m in metadata or [] if isinstance(m, dict)}
        for eid in ids:
            meta = meta_by_id.get(eid) or {}
            rows = (stats or {}).get(eid) or []
            if not rows:
                need_history.append(eid)
                continue
            resolved[eid] = {
                "name": meta.get("name"),
                "unit": meta.get("statistics_unit_of_measurement") or meta.get("display_unit_of_measurement"),
                "meta": meta,
                "rows": rows,
            }

    if need_history:
        if span > timedelta(days=MAX_RAW_DAYS):
            warnings.append(f"Pas de statistiques pour {', '.join(need_history)} et l'historique brut est "
                            f"limité à {MAX_RAW_DAYS} jours.")
        else:
            history = _fetch_history(base_url, token, need_history, start, end)
            for eid in need_history:
                if eid in history and history[eid]["points"]:
                    resolved[eid] = history[eid]

    out_series: List[Any] = []
    for i, s in enumerate(series_in):
        if not is_reference_series(s):
            out_series.append(s)
            continue
        eid = s["entity_id"].strip()
        found = resolved.get(eid)
        if not found:
            warnings.append(f"Aucune donnée pour {eid} sur la période.")
            continue
        if "rows" in found:
            stat = _pick_stat(s.get("stat"), found["meta"], found["rows"])
            points = [[hist._local(r.get("start"), tz), hist._round(v)]
                      for r in found["rows"] if (v := hist._number(r.get(stat))) is not None]
        else:
            points = [[hist._local(t, tz), hist._round(v)] for t, v in found["points"]]
        out_series.append({
            "name": str(s.get("name") or found.get("name") or eid),
            "unit": str(s.get("unit") or found.get("unit") or ""),
            "data": hist._downsample(points, MAX_POINTS),
        })
    return {"series": out_series, "warnings": warnings, "period": period,
            "start": hist._local(start.isoformat(), tz), "end": hist._local(end.isoformat(), tz)}


def chart_data(spec: Any) -> Tuple[int, Dict[str, Any]]:
    """Entry point of the API route: (HTTP status, payload)."""
    from bridge.providers.ha_tools import get_base_url, get_token

    if not isinstance(spec, dict):
        return 400, {"error": "spec JSON attendue"}
    token = get_token()
    if not token and any(is_reference_series(s) for s in spec.get("series") or []):
        return 503, {"error": "Home Assistant non joignable (pas de jeton)"}
    try:
        result = resolve_chart(spec, get_base_url(), token or "")
    except urllib.error.HTTPError as err:
        logger.error("chart data: HTTP %s", err.code)
        return 502, {"error": f"Erreur Home Assistant ({err.code})"}
    except Exception as err:
        logger.error("chart data failed: %s", err)
        return 502, {"error": str(err)}
    return (400 if "error" in result else 200), result
