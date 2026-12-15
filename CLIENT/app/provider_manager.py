"""Global provider manager singleton.
Allows any module (including standalone tool functions) to access the active provider.

A process-local startup singleton. On the CLIENT it is a real local module, imported
at boot before any WebSocket connection exists; builtin tool code doing
'from app.provider_manager import ProviderManager' resolves to this same module.
The SERVER keeps an identical copy (byte-identical, stateless holder) so server-side
code that imports it keeps working.
"""

from typing import List, Optional
from app.providers import BaseProvider


class ProviderManager:
    """Singleton that holds the active provider instance."""

    _provider: Optional[BaseProvider] = None
    _ocr_models: List[str] = []

    @classmethod
    def set_provider(cls, provider: BaseProvider) -> None:
        """Register the active provider instance (called once at boot)."""
        cls._provider = provider

    @classmethod
    def get_provider(cls) -> Optional[BaseProvider]:
        """Return the active provider, or None before boot has set one."""
        return cls._provider

    @classmethod
    def set_ocr_models(cls, models: List[str]) -> None:
        """Store the model names available for OCR transcription."""
        cls._ocr_models = models

    @classmethod
    def get_ocr_models(cls) -> List[str]:
        """Return the configured OCR model names (empty list if unset)."""
        return cls._ocr_models
