"""Regression: the SERVER must pass the CLIENT-authored tool schema through unchanged.

The CLIENT builds the per-request schema from the profile's allowed_tools policy
(tools_response) and injects its own control-flow tools (request_tools, the background-job
controls) plus CLIENT-local tools (ask_user_question, MCP). Those names are not in the
profile's allowed_tools list, so a server-side re-filter stripped them: with only
request_tools in the schema the model received an EMPTY tools array and wrote its tool
call as plain text (DeepSeek DSML markup) instead of a native tool call.
"""

import asyncio
import os
import sys

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

_INTERNAL = os.path.join(_REPO, "app", "providers", "coolems")


def _fn(name: str) -> dict:
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


# The schema a CLIENT actually sends: the policy tool, an allowed builtin, the loop's own
# control tools and CLIENT-local tools - none of the last three are in allowed_tools.
CLIENT_SCHEMA = [
    _fn("request_tools"),
    _fn("read_file"),
    _fn("start_background_job"),
    _fn("check_background_jobs"),
    _fn("collect_background_job"),
    _fn("cancel_background_job"),
    _fn("ask_user_question"),
    _fn("mcp__demo__ping"),
]


class _FakeWs:
    def __init__(self, user_info=None):
        self._user_info = user_info
        self.frames = []

    async def send(self, text):
        self.frames.append(text)


class _CaptureProvider:
    def __init__(self):
        self.kwargs = None

    async def chat_stream(self, **kwargs):
        self.kwargs = kwargs
        return "ok", None


class _FakeServerProvider:
    def __init__(self, provider):
        self._provider = provider

    def _get_local_provider(self):
        return self._provider


def _names(tools):
    return [t["function"]["name"] for t in tools]


def test_direct_shim_passes_client_schema_unchanged():
    from app.providers.coolems import chat_relay

    provider = _CaptureProvider()
    ws = _FakeWs({"role": "user", "allowed_tools": ["read_file"]})
    msg = {"model": "m", "messages": [{"role": "user", "content": "hi"}],
           "conv_id": "c1", "tools": CLIENT_SCHEMA}

    asyncio.run(chat_relay.relay_chat_websocket_direct(_FakeServerProvider(provider), msg, ws))

    assert provider.kwargs is not None
    assert _names(provider.kwargs["tools"]) == _names(CLIENT_SCHEMA)


def test_relay_shim_passes_client_schema_unchanged():
    from app.providers.coolems import chat_relay

    provider = _CaptureProvider()
    ws = _FakeWs()
    user_info = {"role": "user", "allowed_tools": ["read_file"]}
    msg = {"model": "m", "messages": [{"role": "user", "content": "hi"}],
           "conv_id": "c1", "tools": CLIENT_SCHEMA, "_relay_from": "client-1"}

    asyncio.run(chat_relay.relay_chat_websocket(_FakeServerProvider(provider), msg, ws, user_info))

    assert provider.kwargs is not None
    assert _names(provider.kwargs["tools"]) == _names(CLIENT_SCHEMA)


def test_server_no_longer_refilters_the_request_tools():
    """No server path may drop client-owned tool names from the request schema again."""
    for rel in ("chat_relay.py", os.path.join("direct_ws", "ws_loop.py"),
                os.path.join("ws_brain_relay", "request_handler.py")):
        src = open(os.path.join(_INTERNAL, rel), encoding="utf-8").read()
        assert "_filter_tools_by_profile" not in src, rel
        assert "_extract_tool_names" not in src, rel

    for rel in (os.path.join("direct_ws", "ws_loop.py"),
                os.path.join("ws_brain_relay", "request_handler.py")):
        src = open(os.path.join(_INTERNAL, rel), encoding="utf-8").read()
        assert 'tools=msg.get("tools") or None' in src, rel


def test_request_tools_is_not_policy_gated_on_the_client():
    """The client's base schema is request_tools regardless of the allowed list - which is
    why the server must not strip it (it can never be in a profile's allowed_tools)."""
    client_root = os.path.join(_REPO, "CLIENT")
    src_path = os.path.join(client_root, "tools", "remote_tools", "orchestrator.py")
    src = open(src_path, encoding="utf-8").read()
    assert "return [REQUEST_TOOLS_DEFINITION]" in src
