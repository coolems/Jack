"""List console messages function - reads the captured console buffer"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "list_console_messages",
        "description": "List console messages captured from the shared Chrome pages since connect (console.log/warn/error, page errors). Read-only: does not connect or navigate. Filter by type ('log', 'warning', 'error', 'pageerror', ...).",
        "parameters": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "description": "Only return messages of this type."},
                "limit": {"type": "integer", "description": "Max messages, newest last.", "default": 100}
            },
            "required": []
        }
    }
}

import json
import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def list_console_messages(type: str = None, limit: int = 100) -> str:
    """Return captured console messages, optionally filtered by type."""
    from .shared_instance import get_console_messages

    limit = max(1, min(int(limit), 500))
    messages = get_console_messages()
    if type:
        messages = [entry for entry in messages if entry.get("type") == type]
    return json.dumps({"success": True, "count": len(messages), "messages": messages[-limit:]}, indent=2)
