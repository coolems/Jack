"""Stop path: the hard-cancel backstop must survive GC and must kill real work.

Regression guards for the "I hit Stop and the task kept running" report:
  * the backstop task is held in a strong reference until it finishes (asyncio keeps only
    weak refs to tasks, so a fire-and-forget task can be collected mid-execution);
  * the backstop really hard-cancels a turn that ignores the cooperative stop event;
  * Stop also signals the abortable tool calls of THAT chat - python_exec runs in a worker
    thread (asyncio.to_thread), so cancelling the turn only cancels the await and would
    leave the child process working.

CLIENT modules are imported as `app` through _client_imports (two trees ship that name).
"""

import asyncio
import gc

import pytest

from tools.test_tools._client_imports import client_app_scope  # noqa: F401  (autouse)


@pytest.fixture
def bus_env(client_app_scope):  # noqa: F811 - explicit dependency on the swap fixture
    """CLIENT's ChatBus module + its channel/abort registry, imported inside the swap."""
    from app.chat_bus import bus as bus_mod
    from app.chat_bus import pyexec_abort
    from app.chat_bus.channel import ChatChannel

    with pyexec_abort._lock:
        pyexec_abort._events.clear()
    yield bus_mod, pyexec_abort, ChatChannel
    with pyexec_abort._lock:
        pyexec_abort._events.clear()


def _make_bus(bus_mod, grace: float = 0.05):
    return bus_mod.ChatBus(db_path=":memory:", provider=None, model_name="test",
                           api_timeout=1, tool_orchestrator=None, stop_events={},
                           stop_grace_sec=grace)


async def _stuck_turn():
    """A turn that never polls the stop event (a tool that ignores it)."""
    await asyncio.sleep(60)


def test_backstop_is_referenced_and_hard_cancels_a_stuck_turn(bus_env):
    bus_mod, _pyexec, ChatChannel = bus_env

    async def scenario():
        bus = _make_bus(bus_mod)
        ch = bus.get_or_create("conv-stuck")
        ch.task = asyncio.create_task(_stuck_turn(), name="chat-turn-stuck")

        assert await bus.stop("conv-stuck", send_frame=False) is True

        backstops = [t for t in bus_mod._background_tasks
                     if t.get_name().startswith("chat-stop-backstop-")]
        assert len(backstops) == 1, (
            "the stop backstop must be strongly referenced, never fire-and-forget")
        assert bus_mod._background_tasks, "reference set must hold the running backstop"

        # A fire-and-forget task is exactly what gc.collect() would be free to destroy.
        gc.collect()
        assert not backstops[0].done(), "the backstop was collected/cancelled instead of waiting"

        await asyncio.wait({ch.task}, timeout=2.0)
        assert ch.task.cancelled(), "the stuck turn must be hard-cancelled by the backstop"

        await asyncio.wait({backstops[0]}, timeout=2.0)
        assert backstops[0].done()
        await asyncio.sleep(0)  # done-callback drops the reference
        assert backstops[0] not in bus_mod._background_tasks, (
            "a finished backstop must be released from the reference set")

    asyncio.run(scenario())


def test_finished_turn_is_not_hard_cancelled_after_the_grace(bus_env):
    bus_mod, _pyexec, _ChatChannel = bus_env

    async def scenario():
        bus = _make_bus(bus_mod, grace=0.2)
        ch = bus.get_or_create("conv-quick")
        done = asyncio.Event()

        async def quick_turn():
            await asyncio.sleep(0.01)
            done.set()

        ch.task = asyncio.create_task(quick_turn(), name="chat-turn-quick")
        assert await bus.stop("conv-quick", send_frame=False) is True
        await asyncio.wait({ch.task}, timeout=2.0)
        await asyncio.sleep(0.3)  # past the grace window
        assert done.is_set(), "a turn that unwinds on its own must not be cancelled"
        assert not ch.task.cancelled()

    asyncio.run(scenario())


def test_stop_signals_abortable_tools_of_that_chat_only(bus_env):
    bus_mod, pyexec_abort, _ChatChannel = bus_env

    async def scenario():
        bus = _make_bus(bus_mod)
        ch = bus.get_or_create("conv-a")
        ch.task = asyncio.create_task(_stuck_turn(), name="chat-turn-a")

        mine = pyexec_abort.register("conv-a", "conv-a:call1")
        other = pyexec_abort.register("conv-b", "conv-b:call2")
        await bus.stop("conv-a", send_frame=False)
        assert mine.is_set(), "Stop must kill the code running in this chat"
        assert not other.is_set(), "Stop must never touch another chat's call"

        ch.stop_event.set()
        ch.task.cancel()
        await asyncio.wait({ch.task}, timeout=2.0)

    asyncio.run(scenario())


def test_stop_all_aborts_tools_of_every_live_channel(bus_env):
    bus_mod, pyexec_abort, _ChatChannel = bus_env

    async def scenario():
        bus = _make_bus(bus_mod)
        tasks = []
        events = []
        for conv in ("conv-1", "conv-2"):
            ch = bus.get_or_create(conv)
            ch.task = asyncio.create_task(_stuck_turn(), name=f"chat-turn-{conv}")
            tasks.append(ch.task)
            events.append(pyexec_abort.register(conv, f"{conv}:call"))

        summary = await bus.stop_all("ui-closed")
        assert summary["stopped"] == 2
        assert all(ev.is_set() for ev in events), (
            "closing the UI must stop the code every chat was running")
        for t in tasks:
            await asyncio.wait({t}, timeout=2.0)

    asyncio.run(scenario())


def test_stop_without_a_live_task_reports_nothing_stopped(bus_env):
    bus_mod, _pyexec, _ChatChannel = bus_env

    async def scenario():
        bus = _make_bus(bus_mod)
        assert await bus.stop("conv-idle", send_frame=False) is False

    asyncio.run(scenario())


def test_abort_all_is_conversation_scoped_and_idempotent(bus_env):
    _bus_mod, pyexec_abort, _ChatChannel = bus_env

    events = [pyexec_abort.register("conv-x", f"conv-x:c{i}") for i in range(2)]
    foreign = pyexec_abort.register("conv-y", "conv-y:c0")

    assert pyexec_abort.abort_all("conv-x") == 2
    assert all(ev.is_set() for ev in events)
    assert not foreign.is_set()
    assert pyexec_abort.abort_all("conv-nobody") == 0
