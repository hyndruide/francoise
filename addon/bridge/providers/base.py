"""Base class for all AI agent and LLM providers in Françoise."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple


class BaseProvider(ABC):
    """Abstract interface defining the contract for AI providers."""

    # Stateless API providers receive the earlier turns through ``history`` and
    # the pre-prompt as a system prompt. CLI providers (agy, codex) keep their
    # own server-side session and leave this False.
    supports_history: bool = False

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """Unique identifier (e.g. 'agy', 'groq', 'openrouter', 'ollama')."""
        ...

    @property
    @abstractmethod
    def display_name(self) -> str:
        """Human-readable name (e.g. 'Google Antigravity (agy)')."""
        ...

    @property
    @abstractmethod
    def description(self) -> str:
        """Brief description of the provider and its quota model."""
        ...

    @abstractmethod
    def is_configured(self) -> bool:
        """Check if required binary, URL or API key is set."""
        ...

    @abstractmethod
    def check_auth(self, timeout: int = 15) -> Tuple[bool, str]:
        """Check if authentication or connection is currently valid."""
        ...

    @abstractmethod
    def list_models(self) -> List[Dict[str, str]]:
        """Return available models [{'id': '...', 'name': '...'}]."""
        ...

    def get_quota_status(self) -> Dict[str, Any]:
        """Return account quota, tier and rate limit information."""
        return {
            "provider": self.provider_id,
            "display_name": self.display_name,
            "plan": "Forfait standard",
            "summary": "Actif",
        }

    @abstractmethod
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
        """
        Stream events from the provider.

        ``images`` holds the pictures attached to ``prompt``: [{"path": ..., "mime": ...}].
        ``files`` holds the other attached files (AttachmentStore.resolve_files):
        [{"id", "name", "mime", "size", "path", "text_path", "kind", "text", "truncated", "note"?}].

        ``history`` (only passed when ``supports_history`` is True) holds the
        stored messages before ``prompt``: [{"role": "user"|"assistant", "text": ...}].
        Yields:
          - {"type": "status", "message": ...}
          - {"type": "init", "conversation_id": ...}
          - {"type": "tool_start", "tool": ..., "parameters": ..., "step_index": ...}
          - {"type": "tool_end", "tool": ..., "duration": ..., "output": ...}
          - {"type": "text_delta", "delta": ...}
          - {"type": "done", "response": ..., "duration_seconds": ..., "usage": ...}
          - {"type": "cancelled", "message": ...}
          - {"type": "error", "error": ...}
        """
        ...
