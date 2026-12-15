"""Policy fetcher - requests the SERVER's tool policy over the provider WebSocket.

The SERVER ships policy only (``allowed_tools`` list, ``python_exec_blocked_libs``,
``role``); tool code is never requested - it lives on the CLIENT (``CLIENT/tools/builtin``).
"""

import asyncio
import logging
from typing import Dict, Optional

logger = logging.getLogger("COOLEMS.Tools.Remote.Fetcher")


class ToolFetcher:
    """Sends tool policy requests to SERVER via the client provider's WebSocket helpers.

    All communication goes through CoolemsClientProvider helper methods
    so it works in both direct and relay modes transparently.
    """

    # Startup fetch retries: the CLIENT often starts before (or while) the
    # SERVER is still booting, which surfaces as a refused connection
    # ([WinError 1225]) or an empty response. Retry with backoff instead of
    # failing on the first attempt.
    FETCH_TOOLS_MAX_ATTEMPTS = 5
    FETCH_TOOLS_RETRY_DELAY_SEC = 2.0

    def __init__(self, provider):
        self._provider = provider  # CoolemsClientProvider instance

    async def fetch_tools(self) -> Optional[Dict]:
        """Request the SERVER's tool policy (allowed tools, blocked libs, role).

        Retries on transient failures (SERVER not up yet / connection refused /
        no response) with a short backoff before giving up.

        Returns:
            The ``tools_response`` dict, or None on error.
        """
        last_error = "no response"
        for attempt in range(1, self.FETCH_TOOLS_MAX_ATTEMPTS + 1):
            try:
                result = await self._provider.send_tool_request("tools_request")
                if result and result.get("type") == "tools_response":
                    logger.info(f"Fetcher: received tool policy (attempt {attempt})")
                    return result
                last_error = f"unexpected tools_response format: {result!r}"
                logger.error(f"Fetcher: unexpected tools_response format: {result}")
            except Exception as e:
                last_error = str(e) or type(e).__name__
                logger.error(f"Fetcher: failed to fetch tool policy (attempt {attempt}): {e}")

            if attempt < self.FETCH_TOOLS_MAX_ATTEMPTS:
                delay = self.FETCH_TOOLS_RETRY_DELAY_SEC * attempt
                target = getattr(self._provider, "api_url", "") or "SERVER"
                logger.warning(
                    f"Fetcher: SERVER did not deliver tool policy (attempt {attempt}/{self.FETCH_TOOLS_MAX_ATTEMPTS}) - "
                    f"retrying in {delay:.0f}s. Is the COOLEMS SERVER running and reachable at {target}?"
                )
                await asyncio.sleep(delay)

        logger.error(
            f"Fetcher: giving up after {self.FETCH_TOOLS_MAX_ATTEMPTS} attempts - last error: {last_error}. "
            f"Start the COOLEMS SERVER (code.py in the server root) and make sure its address/port match "
            f"CLIENT config settings.json, then restart the CLIENT."
        )
        return None
