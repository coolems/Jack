"""Clear captures function - empties the console/network capture buffers"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "clear_captures",
        "description": "Empty the captured console and network buffers (listeners stay attached, so new messages/requests are captured from here). Read-only: does not connect or navigate.",
        "parameters": {"type": "object", "properties": {}, "required": []}
    }
}

import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def clear_captures() -> str:
    """Empty the console and network capture buffers."""
    from .shared_instance import clear_capture_buffers

    clear_capture_buffers()
    return "✅ Captured console/network buffers cleared."
