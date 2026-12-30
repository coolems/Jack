"""List network requests function - reads the captured request buffer"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "list_network_requests",
        "description": "List network requests captured from the shared Chrome pages since connect (method, URL, status, resource type). Read-only: does not connect or navigate. Headers are omitted here - use get_network_request(index) for one request's headers and timing. Bodies are never captured.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Only return requests whose URL contains this substring."},
                "method": {"type": "string", "description": "Only return requests with this HTTP method (e.g. 'GET')."},
                "status": {"type": "integer", "description": "Only return requests with this HTTP status code."},
                "limit": {"type": "integer", "description": "Max requests, newest last.", "default": 100}
            },
            "required": []
        }
    }
}

import json
import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def list_network_requests(url: str = None, method: str = None, status: int = None,
                                limit: int = 100) -> str:
    """Return captured requests (headers stripped), optionally filtered."""
    from .shared_instance import get_network_requests

    limit = max(1, min(int(limit), 500))
    entries = get_network_requests()
    if url:
        entries = [entry for entry in entries if url.lower() in entry.get("url", "").lower()]
    if method:
        entries = [entry for entry in entries if entry.get("method", "").upper() == method.upper()]
    if status is not None:
        entries = [entry for entry in entries if entry.get("status") == status]
    summary = [{key: value for key, value in entry.items() if key != "headers"}
               for entry in entries[-limit:]]
    return json.dumps({"success": True, "count": len(summary), "requests": summary}, indent=2)
