"""Multi-instance LLM backend registry (split package).

See registry/backend.py (LlmBackend) and registry/core.py (LlmBackendRegistry).
The public API is re-exported here and by the legacy backend_registry.py shim.
"""
from ._singleton import get_registry, set_registry
from .backend import LlmBackend
from .core import LlmBackendRegistry

__all__ = ["LlmBackend", "LlmBackendRegistry", "get_registry", "set_registry"]
