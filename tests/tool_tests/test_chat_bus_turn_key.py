"""The turn must run with the key of the connection that SUBMITTED it.

ChatBus used to keep only the FIRST authenticated connection's API key (set_ws_key) and
hand that to every later background turn - role-based tool filtering and outbound auth
then saw a stale credential. The submitting connection's key now travels in
prepared['ws_key']; the bus-level key is only a fallback.
"""

import asyncio

import pytest


@pytest.fixture
def bus_mod(client_app_scope):  # noqa: F811 - explicit dependency on the swap fixture
    from app.chat_bus import bus as bus_module
    return bus_module


def _make_bus(bus_mod):
    return bus_mod.ChatBus(db_path=":memory:", provider=None, model_name="m",
                           api_timeout=1, tool_orchestrator=None, stop_events={},
                           stop_grace_sec=0.05)


def test_turn_runs_with_the_submitting_connections_key(bus_mod, monkeypatch):
    seen = []

    async def fake_turn(ch, channel_ws, **kwargs):
        seen.append(kwargs.get("ws_key"))

    monkeypatch.setattr(bus_mod, "run_generation_turn", fake_turn)

    async def scenario():
        bus = _make_bus(bus_mod)
        bus.set_ws_key("first-connection-key")

        await bus.submit(None, "convkeya", {"ws_key": "key-of-A", "history": []})
        await asyncio.wait({bus.channels["convkeya"].task}, timeout=2)

        await bus.submit(None, "convkeyb", {"ws_key": "key-of-B", "history": []})
        await asyncio.wait({bus.channels["convkeyb"].task}, timeout=2)

    asyncio.run(scenario())
    assert seen == ["key-of-A", "key-of-B"]


def test_bus_key_is_only_a_fallback(bus_mod, monkeypatch):
    seen = []

    async def fake_turn(ch, channel_ws, **kwargs):
        seen.append(kwargs.get("ws_key"))

    monkeypatch.setattr(bus_mod, "run_generation_turn", fake_turn)

    async def scenario():
        bus = _make_bus(bus_mod)
        bus.set_ws_key("fallback-key")
        await bus.submit(None, "convkeyc", {"history": []})
        await asyncio.wait({bus.channels["convkeyc"].task}, timeout=2)

    asyncio.run(scenario())
    assert seen == ["fallback-key"]
