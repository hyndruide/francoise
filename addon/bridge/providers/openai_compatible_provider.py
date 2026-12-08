"""Universal OpenAI-compatible streaming provider: Groq, OpenRouter, Ollama, Gemini and any custom endpoint."""

from __future__ import annotations

import json
import logging
import time
import urllib.request
import uuid
import urllib.error
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from bridge.providers.base import BaseProvider
from bridge.providers.common import build_system_prompt, history_to_messages, openai_user_content
from bridge.providers.ha_tools import execute_ha_tool, get_tool_definitions
from bridge.providers.web_tools import WEB_TOOL_DEFINITIONS

logger = logging.getLogger("chassitant.providers.openai_compatible")


DEFAULT_MODELS: Dict[str, List[Dict[str, str]]] = {
    "groq": [
        {"id": "llama-3.3-70b-versatile", "name": "Llama 3.3 70B Versatile (Recommandé, Gratuit & Ultra-rapide)"},
        {"id": "llama-3.1-8b-instant", "name": "Llama 3.1 8B Instant (Instantané)"},
        {"id": "mixtral-8x7b-32768", "name": "Mixtral 8x7B (32k context)"},
        {"id": "gemma2-9b-it", "name": "Gemma 2 9B (Google)"},
    ],
    "openrouter": [
        {"id": "deepseek/deepseek-r1:free", "name": "DeepSeek R1 (Raisonnement, 100% Gratuit :free)"},
        {"id": "meta-llama/llama-3.3-70b-instruct:free", "name": "Llama 3.3 70B (Gratuit :free)"},
        {"id": "mistralai/mistral-small-24b-instruct-2501:free", "name": "Mistral Small 24B (Gratuit :free)"},
        {"id": "google/gemini-2.0-flash-exp:free", "name": "Gemini 2.0 Flash Exp (Gratuit :free)"},
        {"id": "anthropic/claude-3.7-sonnet", "name": "Claude 3.7 Sonnet (Anthropic)"},
        {"id": "openai/gpt-4o", "name": "GPT-4o (OpenAI)"},
    ],
    # Fallback only: the live list is fetched from the API with the user's key.
    "gemini": [
        {"id": "gemini-2.5-flash", "name": "Gemini 2.5 Flash"},
        {"id": "gemini-2.5-pro", "name": "Gemini 2.5 Pro"},
    ],
    "ollama": [
        {"id": "llama3.2", "name": "Llama 3.2 (3B - Local rapide)"},
        {"id": "qwen2.5", "name": "Qwen 2.5 (Local domotique)"},
        {"id": "mistral", "name": "Mistral 7B (Local)"},
    ],
}


_MODELS_CACHE_TTL = 600.0

FINAL_ANSWER_NUDGE = (
    "Réponds maintenant à la question avec les informations déjà récupérées, "
    "sans appeler d'autre outil. Si une information manque, dis-le."
)

# Gemini models that cannot serve chat/completions (generateContent): Live API
# (WebSocket bidiGenerateContent only), audio, TTS, image generation, embeddings.
_GEMINI_NON_CHAT_MARKERS = ("live", "native-audio", "tts", "image", "embedding")


def is_gemini_chat_model(model_id: str) -> bool:
    mid = (model_id or "").lower()
    return mid.startswith("gemini") and not any(m in mid for m in _GEMINI_NON_CHAT_MARKERS)


def add_usage(total: Dict[str, Any], usage: Dict[str, Any]) -> None:
    """Adds one request's OpenAI-format usage to the turn's total (Anthropic-style keys)."""
    if not usage:
        return
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    reasoning = int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
    total["input_tokens"] = total.get("input_tokens", 0) + prompt
    total["output_tokens"] = total.get("output_tokens", 0) + completion
    total["total_tokens"] = total.get("total_tokens", 0) + int(usage.get("total_tokens") or prompt + completion)
    total["cache_read_input_tokens"] = total.get("cache_read_input_tokens", 0) + cached
    total["thinking_tokens"] = total.get("thinking_tokens", 0) + reasoning
    total["requests"] = total.get("requests", 0) + 1
    if usage.get("cost") is not None:
        try:
            total["cost"] = total.get("cost", 0.0) + float(usage["cost"])
        except (TypeError, ValueError):
            pass


class OpenAICompatibleProvider(BaseProvider):
    """Handles communication with any OpenAI-compatible API endpoint."""

    supports_history = True

    def __init__(
        self,
        provider_id: str,
        display_name: str,
        description: str,
        base_url: str,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        live_models: bool = False,
        key_required: bool = True,
    ) -> None:
        self._provider_id = provider_id
        self._display_name = display_name
        self._description = description
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or ""
        self.default_model = default_model or (DEFAULT_MODELS.get(provider_id, [{}])[0].get("id", "default"))
        self.live_models = live_models  # fetch GET {base_url}/models instead of the curated list
        self.key_required = key_required
        self._models_cache: Optional[Tuple[float, List[Dict[str, str]]]] = None

    @property
    def provider_id(self) -> str:
        return self._provider_id

    @property
    def display_name(self) -> str:
        return self._display_name

    @property
    def description(self) -> str:
        return self._description

    def is_configured(self) -> bool:
        if not self.base_url:
            return False
        if not self.key_required:
            return True
        return bool(self.api_key and self.api_key.strip())

    def check_auth(self, timeout: int = 15) -> Tuple[bool, str]:
        if not self.is_configured():
            if self._provider_id == "ollama":
                return False, "URL Ollama non configurée (ex: http://localhost:11434/v1)."
            if not self.base_url:
                return False, f"URL de l'API non configurée pour {self.display_name}."
            return False, f"Clé API non configurée pour {self.display_name}."

        url = f"{self.base_url}/models"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status in (200, 201):
                    return True, f"Connexion réussie à {self.display_name} !"
                return False, f"Statut inattendu ({resp.status})"
        except urllib.error.HTTPError as http_err:
            return False, f"Erreur d'authentification ({http_err.code}): {http_err.reason}"
        except Exception as ex:
            return False, f"Erreur de connexion : {ex}"

    def list_models(self) -> List[Dict[str, str]]:
        fallback = DEFAULT_MODELS.get(self._provider_id) or [
            {"id": self.default_model or "default", "name": f"{self.default_model or 'Modèle par défaut'}"}
        ]
        if not (self.live_models and self.is_configured()):
            return fallback
        cached = self._models_cache
        if cached and time.time() - cached[0] < _MODELS_CACHE_TTL:
            return cached[1]
        models = self._fetch_models() or fallback
        self._models_cache = (time.time(), models)
        return models

    def _fetch_models(self) -> List[Dict[str, str]]:
        """GET {base_url}/models (OpenAI format). Gemini ids come as 'models/<id>'."""
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            req = urllib.request.Request(f"{self.base_url}/models", headers=headers)
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as ex:
            logger.debug("Could not list models for %s: %s", self._provider_id, ex)
            return []
        models = []
        for item in data.get("data", []) if isinstance(data, dict) else []:
            mid = str(item.get("id", "")).strip()
            if mid.startswith("models/"):
                mid = mid[len("models/"):]
            if not mid:
                continue
            if self._provider_id == "gemini" and not is_gemini_chat_model(mid):
                continue  # skip live / audio / tts / image / embedding models
            models.append({"id": mid, "name": item.get("display_name") or mid})
        models.sort(key=lambda m: m["id"])
        return models

    @staticmethod
    def _accumulate_tool_call(
        tc: Dict[str, Any],
        calls: Dict[int, Dict[str, Any]],
        open_by_index: Dict[int, Dict[str, Any]],
    ) -> None:
        """Merge one streamed tool_call delta.

        OpenAI streams a call as several deltas sharing an index (id and name on
        the first one only). Gemini sends each call whole, often all with
        index 0 (or none): a new id or a second name means a new call.
        """
        idx = tc.get("index", 0)
        fn = tc.get("function") or {}
        tc_id = tc.get("id")
        current = open_by_index.get(idx)
        is_new = (
            current is None
            or (tc_id and tc_id != current["id"])
            or (fn.get("name") and current["name"])
        )
        if is_new:
            current = {"id": tc_id or f"call_{uuid.uuid4().hex[:12]}", "name": "", "arguments": ""}
            calls[len(calls)] = current
            open_by_index[idx] = current
        if fn.get("name"):
            current["name"] += fn["name"]
        if fn.get("arguments"):
            current["arguments"] += fn["arguments"]
        if tc.get("extra_content"):
            current["extra_content"] = tc["extra_content"]

    def get_quota_status(self) -> Dict[str, Any]:
        """Fetch quota and credit balance for OpenAI-compatible providers."""
        pid = self._provider_id
        if pid == "openrouter":
            if self.api_key:
                try:
                    req = urllib.request.Request(
                        "https://openrouter.ai/api/v1/auth/key",
                        headers={"Authorization": f"Bearer {self.api_key}"},
                    )
                    with urllib.request.urlopen(req, timeout=4) as resp:
                        data = json.loads(resp.read().decode("utf-8")).get("data", {})
                        limit = data.get("limit")
                        usage = data.get("usage", 0)
                        balance = (limit - usage) if limit is not None else None
                        return {
                            "provider": pid,
                            "display_name": self.display_name,
                            "plan": "OpenRouter API (Multi-modèles Claude, OpenAI, etc.)",
                            "is_authenticated": True,
                            "credits_remaining": round(balance, 2) if balance is not None else "Illimité",
                            "usage": round(usage, 2),
                            "summary": f"Crédits OpenRouter : ${round(balance, 2) if balance is not None else 'N/A'} restants",
                            "note": "Donne accès à Claude 3.5 Sonnet, GPT-4o, DeepSeek R1 selon votre solde.",
                        }
                except Exception:
                    pass
            return {
                "provider": pid,
                "display_name": self.display_name,
                "plan": "OpenRouter API",
                "is_authenticated": bool(self.api_key),
                "summary": "Clé API OpenRouter configurée" if self.api_key else "Non configuré",
            }
        elif pid == "groq":
            return {
                "provider": pid,
                "display_name": self.display_name,
                "plan": "Groq Cloud (Llama 3.3 70B ultra-rapide)",
                "is_authenticated": bool(self.api_key),
                "summary": "30 req/min • 6 000 tokens/min • Gratuit",
                "note": "Plafond gratuit de 14 400 requêtes / jour réinitialisé quotidiennement.",
            }
        elif pid == "gemini":
            return {
                "provider": pid,
                "display_name": self.display_name,
                "plan": "API Gemini (Google AI Studio)",
                "is_authenticated": bool(self.api_key),
                "quota_type": "pay_as_you_go",
                "summary": "Palier gratuit limité, puis facturé au token" if self.api_key else "Non configuré",
                "note": "Limites et consommation : aistudio.google.com → Usage.",
            }
        elif pid == "custom":
            return {
                "provider": pid,
                "display_name": self.display_name,
                "plan": f"Endpoint personnalisé ({self.base_url or 'non configuré'})",
                "is_authenticated": self.is_configured(),
                "summary": f"Modèle : {self.default_model}" if self.is_configured() else "Non configuré",
            }
        elif pid == "ollama":
            return {
                "provider": pid,
                "display_name": self.display_name,
                "plan": "Ollama Local",
                "is_authenticated": True,
                "summary": "Local sur votre machine • 100% Gratuit & Illimité",
                "note": "Aucun quota ni plafond : tourne localement sans dépendance externe.",
            }
        return {
            "provider": pid,
            "display_name": self.display_name,
            "plan": "API standard",
            "is_authenticated": bool(self.api_key),
            "summary": "Prêt",
        }

    def process_stream(
        self,
        prompt: str,
        conversation_id: Optional[str] = None,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        timeout: int = 300,
        pre_prompt: Optional[str] = None,
        on_proc_started: Optional[Callable[[Any], None]] = None,
        cancel_event: Optional[Any] = None,
        history: Optional[List[Dict[str, Any]]] = None,
        images: Optional[List[Dict[str, str]]] = None,
        files: Optional[List[Dict[str, Any]]] = None,
    ) -> Iterator[Dict[str, Any]]:
        if not self.is_configured():
            yield {
                "type": "error",
                "error": f"Le fournisseur '{self.display_name}' n'est pas configuré. Veuillez renseigner sa clé API ou son URL dans les Paramètres.",
            }
            return

        chosen_model = model if (model and model != "default" and not model.startswith("claude-")) else self.default_model
        if self._provider_id == "gemini" and not is_gemini_chat_model(chosen_model):
            fallback = self.default_model if is_gemini_chat_model(self.default_model) else "gemini-2.5-flash"
            logger.warning("Gemini model %s does not support chat completions, using %s", chosen_model, fallback)
            chosen_model = fallback

        yield {"type": "status", "message": f"Connexion à {self.display_name} ({chosen_model})..."}
        yield {"type": "init", "conversation_id": conversation_id or "default"}

        ha_tools_defs = get_tool_definitions()
        tool_names = [d["function"]["name"] for d in ha_tools_defs + WEB_TOOL_DEFINITIONS]
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": build_system_prompt(pre_prompt, tool_names)},
            *history_to_messages(history),
            {"role": "user", "content": openai_user_content(prompt, images, files)},
        ]

        accumulated_full_text = ""
        step_counter = 0
        usage_total: Dict[str, Any] = {}
        start_time = time.time()
        max_tool_rounds = 10  # safety limit for tool calls loop
        final_round = False  # last request: tools disabled, the model must answer

        for round_idx in range(max_tool_rounds + 1):
            if round_idx == max_tool_rounds and not final_round:
                final_round = True
                messages.append({"role": "user", "content": FINAL_ANSWER_NUDGE})
            if cancel_event and getattr(cancel_event, "is_set", lambda: False)():
                yield {"type": "cancelled", "message": "Génération interrompue par l'utilisateur"}
                return

            req_body: Dict[str, Any] = {
                "model": chosen_model,
                "messages": messages,
                "stream": True,
                "stream_options": {"include_usage": True},
                "tools": ha_tools_defs + WEB_TOOL_DEFINITIONS,
                "tool_choice": "none" if final_round else "auto",
            }
            if self._provider_id == "openrouter":
                req_body["usage"] = {"include": True}  # OpenRouter returns the request's cost in usage.cost

            headers = {
                "Content-Type": "application/json",
                "User-Agent": "Francoise-HomeAssistant/1.7.1",
            }
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            if self._provider_id == "openrouter":
                headers["HTTP-Referer"] = "https://github.com/hyndruide/francoise"
                headers["X-Title"] = "Francoise Home Assistant"

            req = urllib.request.Request(
                f"{self.base_url}/chat/completions",
                data=json.dumps(req_body).encode("utf-8"),
                headers=headers,
                method="POST",
            )

            tool_calls_accumulator: Dict[int, Dict[str, Any]] = {}
            open_by_index: Dict[int, Dict[str, Any]] = {}
            turn_text_delta = ""
            round_usage: Dict[str, Any] = {}

            try:
                with urllib.request.urlopen(req, timeout=timeout) as response:
                    for raw_line in response:
                        if cancel_event and getattr(cancel_event, "is_set", lambda: False)():
                            yield {"type": "cancelled", "message": "Génération interrompue"}
                            return

                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line or not line.startswith("data:"):
                            continue

                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break

                        try:
                            chunk = json.loads(data_str)
                        except Exception:
                            continue

                        if chunk.get("usage"):
                            round_usage = chunk["usage"]  # the last one of the stream is the request's total

                        choices = chunk.get("choices", [])
                        if not choices:
                            continue

                        delta = choices[0].get("delta", {})

                        # Stream textual response
                        content = delta.get("content")
                        if content:
                            turn_text_delta += content
                            accumulated_full_text += content
                            yield {"type": "text_delta", "delta": content}

                        # Accumulate tool calls if any
                        for tc in delta.get("tool_calls") or []:
                            self._accumulate_tool_call(tc, tool_calls_accumulator, open_by_index)

            except urllib.error.HTTPError as http_err:
                err_text = ""
                try:
                    err_text = http_err.read().decode("utf-8")
                except Exception:
                    pass
                logger.error("HTTP error from %s: %s (%s)", self.display_name, http_err.code, err_text)
                error = f"Erreur {self.display_name} ({http_err.code}) : {err_text or http_err.reason}"
                if images and http_err.code in (400, 404, 415, 422):
                    error += (
                        f"\n\nLe modèle {chosen_model} ne lit peut-être pas les images : "
                        "choisis un modèle « vision » dans Paramètres → Fournisseur IA."
                    )
                yield {"type": "error", "error": error}
                return
            except Exception as ex:
                logger.error("Streaming error with %s: %s", self.display_name, ex)
                yield {"type": "error", "error": f"Erreur de communication : {ex}"}
                return

            add_usage(usage_total, round_usage)  # every request of the turn is billed, not only the last

            if final_round:
                break  # tool calls are ignored here, whatever the model sent

            if not tool_calls_accumulator:
                if turn_text_delta.strip() or step_counter == 0:
                    break
                # Tools ran but the model ended without a word: ask once for the answer.
                logger.warning("%s returned no text after %d tool call(s), asking for an answer", self.display_name, step_counter)
                final_round = True
                messages.append({"role": "user", "content": FINAL_ANSWER_NUDGE})
                continue

            # Execute the tool calls against Home Assistant
            assistant_msg: Dict[str, Any] = {
                "role": "assistant",
                "content": turn_text_delta or None,
                "tool_calls": [],
            }

            tool_messages: List[Dict[str, Any]] = []
            for idx, tc in sorted(tool_calls_accumulator.items()):
                t_name = tc.get("name", "")
                t_args_str = tc.get("arguments", "{}")
                t_id = tc.get("id", f"call_{idx}")

                try:
                    t_args = json.loads(t_args_str) if t_args_str else {}
                except Exception:
                    t_args = {}

                call_msg: Dict[str, Any] = {
                    "id": t_id,
                    "type": "function",
                    "function": {"name": t_name, "arguments": t_args_str},
                }
                if tc.get("extra_content"):
                    # Gemini 3 thought signatures must be sent back with the call.
                    call_msg["extra_content"] = tc["extra_content"]
                assistant_msg["tool_calls"].append(call_msg)

                step_counter += 1
                yield {
                    "type": "tool_start",
                    "tool": t_name,
                    "parameters": t_args,
                    "step_index": step_counter,
                }

                t_start = time.time()
                t_result = execute_ha_tool(t_name, t_args)
                t_duration = time.time() - t_start

                yield {
                    "type": "tool_end",
                    "tool": t_name,
                    "duration": t_duration,
                    "output": json.dumps(t_result, ensure_ascii=False),
                    "step_index": step_counter,
                }

                tool_messages.append({
                    "role": "tool",
                    "tool_call_id": t_id,
                    "name": t_name,
                    "content": json.dumps(t_result, ensure_ascii=False),
                })

            # One assistant message carrying every tool call, then one result per call.
            messages.append(assistant_msg)
            messages.extend(tool_messages)

        duration = time.time() - start_time
        yield {
            "type": "done",
            "response": accumulated_full_text,
            "duration_seconds": duration,
            "usage": {**usage_total, "model": chosen_model} if usage_total else usage_total,
        }
