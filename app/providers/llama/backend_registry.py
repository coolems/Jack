"""Backward-compatible shim for the LLM backend registry.

The registry was split into app/providers/llama/registry/ (backend.py, core.py,
_singleton.py). This module re-exports the same public API so every existing
``from .backend_registry import ...`` / ``from app.providers.llama.backend_registry
import ...`` site keeps working unchanged.
"""
from .registry import get_registry, set_registry, LlmBackend, LlmBackendRegistry

__all__ = ["LlmBackend", "LlmBackendRegistry", "get_registry", "set_registry"]
