"""Module-level backend registry singleton.

Created at boot by the provider; None until then. Kept in its own module so both
LlmBackend (registry/backend.py) and LlmBackendRegistry (registry/core.py) can reference
get_registry without an import cycle.
"""
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .core import LlmBackendRegistry

_registry: Optional["LlmBackendRegistry"] = None


def set_registry(registry: "LlmBackendRegistry") -> None:
    """Register the live registry (called once during SERVER boot)."""
    global _registry
    _registry = registry


def get_registry() -> Optional["LlmBackendRegistry"]:
    return _registry
