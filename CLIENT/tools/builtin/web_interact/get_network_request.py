"""Get network request function - one captured request with headers and timing"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "get_network_request",
        "description": "Return one captured network request by its 0-based index into the same filtered, newest-last slice that list_network_requests returns (same url/method/status/limit parameters, same defaults), including response headers and request timing. Read-only. Bodies are never captured.",
        "parameters": {
            "type": "object",
            "properties": {
                "index": {"type": "integer", "description": "Zero-based index into the filtered, limited slice (index 0 is the oldest entry list_network_requests would show with the same filters/limit)."},
                "url": {"type": "string", "description": "Only consider requests whose URL contains this substring (same as list_network_requests)."},
                "method": {"type": "string", "description": "Only consider requests with this HTTP method (e.g. 'GET')."},
                "status": {"type": "integer", "description": "Only consider requests with this HTTP status code."},
                "limit": {"type": "integer", "description": "Max requests in the slice, newest last (same default as list_network_requests).", "default": 100}
            },
            "required": ["index"]
        }
    }
}

import json
import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def get_network_request(index: int, url: str = None, method: str = None,
                              status: int = None, limit: int = 100) -> str:
    """Return the captured request at *index* of the slice list_network_requests
    would show with the same filters/limit, with headers and timing."""
    from .shared_instance import get_network_requests

    limit = max(1, min(int(limit), 500))
    entries = get_network_requests()
    if url:
        entries = [entry for entry in entries if url.lower() in entry.get("url", "").lower()]
    if method:
        entries = [entry for entry in entries if entry.get("method", "").upper() == method.upper()]
    if status is not None:
        entries = [entry for entry in entries if entry.get("status") == status]
    entries = entries[-limit:]
    if index < 0 or index >= len(entries):
        return (f"❌ No captured request at index {index} "
                f"({len(entries)} in the filtered/limited slice).")
    return json.dumps({"success": True, "index": index, "request": entries[index]}, indent=2)
