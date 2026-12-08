"""Estimated cost of one answer, from the token usage the provider returned.

Prices in US dollars per million tokens (the providers bill in dollars). They
are public list prices and change over time: the cost shown is an estimate.
A model missing from the table gets no cost (tokens only), never a guess.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

# model id prefix -> (input, output, cache read) in $ per million tokens.
# Cache read None: 10 % of the input price. Longest matching prefix wins.
_ANTHROPIC: Dict[str, Tuple[float, float, Optional[float]]] = {
    "claude-fable-5-2": (8.0, 40.0, 0.20),
    "claude-mythos-5-2": (8.0, 40.0, 0.20),
    "claude-fable-5-1": (10.0, 50.0, None),
    "claude-mythos-5-1": (10.0, 50.0, None),
    "claude-fable-5": (10.0, 50.0, None),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-opus-5": (5.0, 25.0, None),
    "claude-opus-4-8": (5.0, 25.0, None),
    "claude-opus-4-7": (5.0, 25.0, None),
    "claude-opus-4-6": (5.0, 25.0, None),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-sonnet-5": (2.0, 10.0, None),
    "claude-sonnet-4-6": (3.0, 15.0, None),
    "claude-haiku-5-5": (0.10, 0.50, None),
    "claude-haiku-4-5": (1.0, 5.0, None),
}
_GEMINI: Dict[str, Tuple[float, float, Optional[float]]] = {
    "gemini-2.5-pro": (1.25, 10.0, None),
    "gemini-2.5-flash-lite": (0.10, 0.40, None),
    "gemini-2.5-flash": (0.30, 2.50, None),
    "gemini-2.0-flash-lite": (0.075, 0.30, None),
    "gemini-2.0-flash": (0.10, 0.40, None),
}
CACHE_WRITE_FACTOR = 1.25  # Anthropic: writing the 5-minute cache costs 1.25x the input price


def _price(provider_id: str, model: str) -> Optional[Tuple[float, float, float]]:
    table = _ANTHROPIC if provider_id == "anthropic" else _GEMINI if provider_id == "gemini" else {}
    model = (model or "").lower().removeprefix("models/")
    matches = [k for k in table if model.startswith(k)]
    if not matches:
        return None
    inp, out, cache_read = table[max(matches, key=len)]
    return inp, out, inp * 0.1 if cache_read is None else cache_read


def estimate_cost(provider_id: str, model: Optional[str], usage: Dict[str, Any]) -> Optional[float]:
    """Cost in $ of the usage, or None when unknown.

    ``usage``: input_tokens (cached ones included), output_tokens,
    cache_read_input_tokens, cache_creation_input_tokens, and optionally
    ``cost`` when the provider computed it (OpenRouter).
    """
    if usage.get("cost") is not None:
        try:
            return float(usage["cost"])
        except (TypeError, ValueError):
            pass
    if provider_id == "ollama":
        return 0.0
    price = _price(provider_id, model or "")
    if price is None:
        return None
    inp, out, cache_read = price
    total_in = int(usage.get("input_tokens") or 0)
    read = int(usage.get("cache_read_input_tokens") or 0)
    write = int(usage.get("cache_creation_input_tokens") or 0)
    uncached = max(0, total_in - read - write)
    cost = (uncached * inp + read * cache_read + write * inp * CACHE_WRITE_FACTOR
            + int(usage.get("output_tokens") or 0) * out)
    return cost / 1_000_000
