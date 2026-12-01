"""Provider Factory and Registry for Françoise."""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List

from bridge.providers.agy_provider import AgyProvider
from bridge.providers.anthropic_provider import DEFAULT_CLAUDE_MODEL, AnthropicProvider
from bridge.providers.base import BaseProvider
from bridge.providers.codex_provider import CodexProvider
from bridge.providers.openai_compatible_provider import OpenAICompatibleProvider

logger = logging.getLogger("chassitant.providers.factory")

PROVIDER_IDS = ("agy", "codex", "anthropic", "gemini", "groq", "openrouter", "ollama", "custom")

# UI/API config field -> key in the bridge config file, per provider.
PROVIDER_FIELDS: Dict[str, Dict[str, str]] = {
    "codex": {"api_key": "codex_api_key", "model": "codex_model"},
    "anthropic": {"api_key": "anthropic_api_key", "model": "anthropic_model"},
    "gemini": {"api_key": "gemini_provider_api_key", "model": "gemini_model"},
    "groq": {"api_key": "groq_api_key", "model": "groq_model"},
    "openrouter": {"api_key": "openrouter_api_key", "model": "openrouter_model"},
    "ollama": {"url": "ollama_url", "model": "ollama_model"},
    "custom": {"api_key": "custom_api_key", "model": "custom_model", "url": "custom_base_url"},
}

GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"


class ProviderFactory:
    """Manages available providers and instantiates the active one."""

    def __init__(self, auth_manager: Any, agy_client: Any) -> None:
        self.auth_manager = auth_manager
        self.agy_client = agy_client
        self._providers: Dict[str, BaseProvider] = {}
        self._initialize_providers()

    def _setting(self, key: str, option: str = "", env: str = "", default: str = "") -> str:
        """UI setting (bridge config) > add-on option (/data/options.json) > environment > default."""
        value = self.auth_manager._config.get(key)
        if value:
            return str(value)
        if option:
            opt = self.auth_manager._read_addon_options().get(option)
            if opt:
                return str(opt)
        if env and os.getenv(env):
            return os.environ[env]
        return default

    def _initialize_providers(self) -> None:
        skip = self.auth_manager.get_skip_permissions
        s = self._setting

        self._providers["agy"] = AgyProvider(self.agy_client, skip_permissions=skip)
        self._providers["codex"] = CodexProvider(
            api_key=s("codex_api_key", env="OPENAI_API_KEY"), skip_permissions=skip
        )
        self._providers["anthropic"] = AnthropicProvider(
            api_key=s("anthropic_api_key", "anthropic_api_key", "ANTHROPIC_API_KEY"),
            default_model=s("anthropic_model", default=DEFAULT_CLAUDE_MODEL),
        )
        self._providers["gemini"] = OpenAICompatibleProvider(
            provider_id="gemini",
            display_name="Gemini (API Google AI Studio)",
            description="Modèles Gemini avec une clé API Google AI Studio (palier gratuit limité, puis facturé au token).",
            base_url=GEMINI_OPENAI_BASE_URL,
            api_key=s("gemini_provider_api_key", "gemini_api_key", "GEMINI_PROVIDER_API_KEY"),
            default_model=s("gemini_model", default="gemini-2.5-flash"),
            live_models=True,
        )
        self._providers["groq"] = OpenAICompatibleProvider(
            provider_id="groq",
            display_name="Groq (Llama 3.3 70B Gratuit)",
            description="Llama 3.3 70B gratuit et ultra-rapide (~500 tokens/s, 30 req/min).",
            base_url="https://api.groq.com/openai/v1",
            api_key=s("groq_api_key", "groq_api_key", "GROQ_API_KEY"),
            default_model=s("groq_model", default="llama-3.3-70b-versatile"),
        )
        self._providers["openrouter"] = OpenAICompatibleProvider(
            provider_id="openrouter",
            display_name="OpenRouter (DeepSeek R1 :free & autres)",
            description="Modèles gratuits (DeepSeek R1, Llama 3.3 :free) ou premium via une clé OpenRouter.",
            base_url="https://openrouter.ai/api/v1",
            api_key=s("openrouter_api_key", "openrouter_api_key", "OPENROUTER_API_KEY"),
            default_model=s("openrouter_model", default="deepseek/deepseek-r1:free"),
        )
        self._providers["ollama"] = OpenAICompatibleProvider(
            provider_id="ollama",
            display_name="Ollama (Modèles Locaux)",
            description="100% gratuit, privé et local sur votre réseau domestique (ex: Llama 3.2, Qwen 2.5).",
            base_url=s("ollama_url", "ollama_url", "OLLAMA_URL", "http://localhost:11434/v1"),
            api_key="ollama",
            default_model=s("ollama_model", default="llama3.2"),
            key_required=False,
        )
        self._providers["custom"] = OpenAICompatibleProvider(
            provider_id="custom",
            display_name="Compatible OpenAI (personnalisé)",
            description="Tout service compatible OpenAI : Mistral, DeepSeek, API OpenAI, LM Studio, vLLM...",
            base_url=s("custom_base_url", "custom_base_url"),
            api_key=s("custom_api_key", "custom_api_key"),
            default_model=s("custom_model", "custom_model", default="default"),
            live_models=True,
            key_required=False,  # local servers (LM Studio, vLLM) often need no key
        )

    def get_active_provider_id(self) -> str:
        pid = self.auth_manager._config.get("active_provider") or self.auth_manager._read_addon_options().get("provider")
        return pid if pid in self._providers else "agy"

    def get_active_provider(self) -> BaseProvider:
        return self._providers[self.get_active_provider_id()]

    def get_provider(self, provider_id: str) -> BaseProvider:
        return self._providers[provider_id]

    def set_active_provider(self, provider_id: str) -> bool:
        if provider_id not in self._providers:
            return False
        self.auth_manager._config["active_provider"] = provider_id
        self.auth_manager.save_config()
        logger.info("Switched active AI provider to '%s'", provider_id)
        return True

    def update_provider_config(self, provider_id: str, new_config: Dict[str, Any]) -> None:
        fields = PROVIDER_FIELDS.get(provider_id, {})
        cfg = self.auth_manager._config
        for field, cfg_key in fields.items():
            if field in new_config and new_config[field] is not None:
                cfg[cfg_key] = str(new_config[field]).strip()
        self.auth_manager.save_config()
        # Re-initialize providers with updated settings
        self._initialize_providers()

    def list_providers(self) -> List[Dict[str, Any]]:
        active_id = self.get_active_provider_id()
        result = []
        for pid, prov in self._providers.items():
            result.append({
                "id": pid,
                "name": prov.display_name,
                "description": prov.description,
                "is_active": (pid == active_id),
                "is_configured": prov.is_configured(),
                "models": prov.list_models(),
                "quota": prov.get_quota_status(),
                "config": {
                    # The key itself is never returned, only whether one is set.
                    "api_key_set": bool(getattr(prov, "api_key", False)) and pid != "ollama",
                    "base_url": getattr(prov, "base_url", ""),
                    "default_model": getattr(prov, "default_model", ""),
                },
            })
        return result

    def get_all_quotas(self) -> Dict[str, Any]:
        """Return quota and allowance status for all providers."""
        return {pid: prov.get_quota_status() for pid, prov in self._providers.items()}
