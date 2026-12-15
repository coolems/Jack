"""tools_request handler: ship the profile's tool POLICY to the CLIENT.

The CLIENT owns all tool code (``CLIENT/tools/builtin``) and builds its catalog locally.
The SERVER ships policy only: the profile's explicit ``allowed_tools`` list (the only tool
names the client may offer), its python_exec blocked-libs set and the role.
"""

import json

from .log import logger


def _load_profile_blocked_libs(user_info):
    """Load the authenticated profile's python_exec blocked-libs set from config/.

    Returns a list of module names to block on import:
      - []            -> empty admin clean set: NO restrictions at all (allow everything)
      - ["os", ...]   -> only these modules are import-blocked
      - None          -> no per-profile set / unreadable file: the tool falls back to its
                         built-in default blocklist (fail-safe, never fail-open)

    The result is shipped with tools_response so python_exec enforces EXACTLY this
    profile's constraints on the CLIENT where it actually executes.
    """
    if not user_info:
        return None
    filename = user_info.get("python_exec_blocked_libs")
    if not filename:
        logger.info("[SERVER] Profile has no python_exec blocked-libs set -> built-in defaults apply (role=%s)", user_info.get("role"))
        return None
    try:
        from app.auth_gateway.profile_loader import _resolve_config_dir, load_blocked_libs_file
        modules = load_blocked_libs_file(_resolve_config_dir(), filename)
    except Exception as e:
        logger.warning("[SERVER] Could not load blocked-libs set %r: %s -> built-in defaults apply", filename, e)
        return None
    if modules is None:
        logger.warning("[SERVER] Blocked-libs file %r missing/invalid -> built-in defaults apply (fail-safe)", filename)
        return None
    logger.info("[SERVER] python_exec blocked-libs set %r loaded: %d module(s) for role=%s%s",
                filename, len(modules), user_info.get("role"), " (EMPTY = allow everything)" if not modules else "")
    return modules


async def _handle_tools_request(ws, user_info, server_provider):
    """Answer tools_request with the profile's tool policy only (no definitions, no code)."""
    allowed_tools = user_info.get("allowed_tools") if user_info else None
    if not isinstance(allowed_tools, list):
        logger.error("[SERVER] Profile for role=%s has no explicit allowed_tools list - refusing tools_response",
                     user_info.get("role") if user_info else "?")
        await ws.send(json.dumps({
            "type": "tools_response",
            "error": "Profile has no explicit allowed_tools list",
        }))
        return

    payload = {
        "type": "tools_response",
        "allowed_tools": allowed_tools,
        "role": user_info.get("role", "user"),
        "python_exec_blocked_libs": _load_profile_blocked_libs(user_info),
    }
    logger.info("[SERVER->CLIENT] Tool policy: %d allowed tool(s), role=%s",
                len(allowed_tools), payload["role"])
    await ws.send(json.dumps(payload))
