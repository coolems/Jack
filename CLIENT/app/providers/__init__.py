"""COOLEMS CLIENT provider package.

The provider contract (``BaseProvider`` ABC + ``TokenStats``) is a normal local module
here on the CLIENT (``base.py`` / ``token_stats.py``): the client owns all of its code
and receives nothing but policy (allowed tools, blocked libs) from the SERVER.

Get the provider through ``get_provider``; only ``coolems_client`` is supported - every
request goes through the SERVER WebSocket.
"""

from .base import BaseProvider
from .token_stats import TokenStats

__all__ = [
    "BaseProvider",
    "TokenStats",
    "CoolemsClientProvider",
    "get_provider",
]


def get_provider(provider_name: str, api_url: str, timeout: int):
    """Factory function for CLIENT-side providers only.

    ONLY supports 'coolems_client' (WebSocket connection to SERVER).
    Direct LLM access is BLOCKED - the SERVER relay is the only path.
    """
    if provider_name.lower().strip() != "coolems_client":
        raise ValueError(
            f"CLIENT cannot use provider '{provider_name}'. "
            f"It must connect to SERVER via 'coolems_client' (WebSocket relay). "
            f"To start a local UI with direct LLM access, run code.py in the SERVER root folder."
        )

    from .coolems_client.client_provider import CoolemsClientProvider
    return CoolemsClientProvider(api_url or "", timeout)


def __getattr__(name):
    """PEP 562 lazy attribute: CoolemsClientProvider imports the heavy client stack."""
    if name == "CoolemsClientProvider":
        from .coolems_client.client_provider import CoolemsClientProvider
        return CoolemsClientProvider
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
