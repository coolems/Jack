"""Regressions for per-turn discovery, MCP results, and bounded read concurrency."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from tools.test_tools._client_imports import client_app_scope


def test_image_and_structured_results(tmp_path):
    from app.mcp.client import McpClient
    from app.mcp.config import McpServerConfig
    client = McpClient(McpServerConfig("demo", "stdio"), spill_dir=str(tmp_path))
    image = client._reduce({"content": [{"type": "image", "mimeType": "image/png", "data": "YWJj"}]}, "look")
    assert Path(image.spill_path).read_bytes() == b"abc"
    assert "YWJj" not in image.text
    assert "job_id" in client._reduce({"structuredContent": {"job_id": 1}}, "submit").text


def test_background_reads():
    from logic.read_tasks import ReadTasks

    async def scenario():
        reads = ReadTasks()
        release = asyncio.Event()
        entered = asyncio.Event()

        async def execute(name, args):
            entered.set()
            await release.wait()
            return "contents"

        schema = {"read_file": {"parameters": {"required": ["filename"]}}}
        args = {"tool": "read_file", "arguments": {"filename": "README.md"}}
        start = lambda: reads.handle("start_background_read", args, schema, execute)
        assert "Error" in await reads.handle("start_background_read", args, {}, execute)
        assert "read-1" in await start()
        await asyncio.wait_for(entered.wait(), 1)
        await start()
        await start()
        assert "limit 3" in await start()
        release.set()
        assert await reads.handle("collect_background_read", {"id": "read-1"}, schema, execute) == "contents"
        await reads.close()
        assert not reads.tasks
    asyncio.run(scenario())


def test_gate_refresh_removes_disconnected_tool():
    from logic.react_loop import _refresh_local_tools
    orch = SimpleNamespace(local_definitions=AsyncMock(return_value=[]), local_tool_names=set)
    config = SimpleNamespace(tool_orchestrator=orch, ollama_tools=[{"function": {"name": "mcp__lost__tool"}}])
    assert asyncio.run(_refresh_local_tools(config)) == []


def test_allowlist_and_uncategorized_lookup():
    from CLIENT.tools.remote_tools.orchestrator import RemoteToolOrchestrator

    async def scenario():
        orch = RemoteToolOrchestrator()
        orch._initialized = True
        orch.local_definitions = AsyncMock(return_value=[])
        definition = {"type": "function", "function": {"name": "read_file"}}
        orch._cache.set_definitions([{"definition": definition}], ["read_file"])
        grown = await orch.inject_tools([], ["read_file"])
        assert {d["function"]["name"] for d in grown} >= {"read_file", "start_background_read", "collect_background_read"}
        orch._cache.set_definitions([definition], [])
        assert not await orch.is_tool_allowed("read_file")
        assert not await orch.get_ollama_tools()
        assert "not available" in await orch.execute_tool("read_file", {})
        assert definition not in await orch.inject_tools(grown, ["read_file"])
    asyncio.run(scenario())


def test_concurrent_mcp_context_and_role_filtered_discovery(monkeypatch):
    from CLIENT.tools import mcp_local
    from app.mcp.config import McpServerConfig
    cfg = McpServerConfig("demo", "stdio", roles=["admin"])
    client = SimpleNamespace(connected=True, cfg=cfg, tools=[SimpleNamespace(name="mcp__demo__look")])
    reg = SimpleNamespace(status=lambda: [{"name": "demo"}], get=lambda _: client, problems=[])
    monkeypatch.setattr(mcp_local, "_registry_or_error", lambda: (reg, ""))

    async def discover(role):
        token = mcp_local.set_call_context({"role": role})
        try:
            await asyncio.sleep(0)
            return await mcp_local.list_mcp_servers()
        finally:
            mcp_local.clear_call_context(token)

    async def scenario():
        admin, user = await asyncio.gather(discover("admin"), discover("user"))
        assert "mcp__demo__look" in admin and "mcp__demo__look" not in user
        assert mcp_local._ctx() == {}
    asyncio.run(scenario())
