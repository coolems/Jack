"""Regression coverage for queue admission, worker ownership and offline metadata."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.providers.llama import backend_model_cache as cache
from app.server_queue.queue_manager import RequestQueue
from app.server_queue.request import ChatRequest
from app.server_queue.worker_pool import WorkerPool
from _client_imports import client_import_root, load_module


def request(owner):
    return ChatRequest(owner, SimpleNamespace(is_closed=False), model_key="model",
                       stop_event=asyncio.Event())


@pytest.mark.parametrize("reason", ["cancelled", "closed"])
def test_queue_rechecks_liveness_when_capacity_opens(reason):
    async def scenario():
        queue = RequestQueue(max_pending=1, grace_sec=5)
        original, waiting = request("first"), request("second")
        assert (await queue.enqueue(original)).accepted
        blocked = asyncio.create_task(queue.enqueue(waiting))
        try:
            await asyncio.sleep(0)
            assert not blocked.done()
            if reason == "cancelled":
                waiting.stop_event.set()
            else:
                waiting.sink.is_closed = True
            await queue.cancel_owner(original.owner_key)
            result = await asyncio.wait_for(blocked, 1)
            assert not result.accepted
            assert not result.retryable
            assert queue.pending_count() == 0
            assert (await queue.enqueue(request("third"))).accepted
        finally:
            blocked.cancel()
            await asyncio.gather(blocked, return_exceptions=True)

    asyncio.run(scenario())


def test_queue_rejects_closed_sink_even_with_space():
    async def scenario():
        queue = RequestQueue()
        req = request("closed")
        req.sink.is_closed = True
        assert not (await queue.enqueue(req)).accepted
        assert queue.pending_count() == 0

    asyncio.run(scenario())


def test_transport_cancelled_enqueue_is_refundable():
    """A request refused because its stop signal / connection died never ran: the result
    carries refund=True so the caller returns the rate-limit token it consumed for it."""
    async def scenario():
        queue = RequestQueue()
        closed = request("closed")
        closed.sink.is_closed = True
        result = await queue.enqueue(closed)
        assert not result.accepted and result.refund and not result.retryable

        cancelled = request("cancelled")
        cancelled.stop_event.set()
        result = await queue.enqueue(cancelled)
        assert not result.accepted and result.refund

        # the ordinary "no model" rejection is NOT a transport refund
        no_model = ChatRequest("x", SimpleNamespace(is_closed=False), model_key="")
        result = await queue.enqueue(no_model)
        assert not result.accepted and not result.refund

    asyncio.run(scenario())


@pytest.mark.parametrize("remove_first", [True, False])
def test_workers_retire_and_replacement_gets_own_workers(remove_first):
    async def scenario():
        def backend():
            return SimpleNamespace(key=("endpoint",), model_key="model", capacity=2,
                                   healthy=True, ctx_per_slot=1, label="endpoint",
                                   instance=SimpleNamespace(name="endpoint"))

        original, replacement = backend(), backend()
        registry = SimpleNamespace(backends={original.key: original})
        queue = RequestQueue()
        pool = WorkerPool(registry, queue)
        entered, finish, replacement_ran = asyncio.Event(), asyncio.Event(), asyncio.Event()
        seen = []

        async def execute(node, req):
            seen.append(node)
            if node is original:
                entered.set()
                await finish.wait()
            else:
                replacement_ran.set()

        pool._execute = execute
        pool.start()
        try:
            await queue.enqueue(request("first"))
            await asyncio.wait_for(entered.wait(), 1)
            old_states = list(pool._workers[original.key])
            busy = next(state for state in old_states if state["busy"])
            idle = next(state for state in old_states if not state["busy"])
            if remove_first:
                registry.backends.clear()
                pool.reconcile()
                assert original.key not in pool._workers
            registry.backends[replacement.key] = replacement
            pool.reconcile()
            await asyncio.wait_for(asyncio.gather(idle["task"], return_exceptions=True), 1)
            assert idle["task"].cancelled()
            assert not busy["task"].done()
            await queue.enqueue(request("second"))
            await asyncio.wait_for(replacement_ran.wait(), 1)
            finish.set()
            await asyncio.wait_for(busy["task"], 1)
            assert len(seen) == 2 and seen[1] is replacement
        finally:
            await pool.stop()

    asyncio.run(scenario())


def test_corrupt_model_cache_recovers_and_keeps_valid_entries(tmp_path, monkeypatch):
    path = tmp_path / "cache.json"
    monkeypatch.setattr(cache, "_cache_path", lambda: str(path))
    path.write_bytes(b"\xff")
    assert cache.remembered_models() == []
    path.write_text(json.dumps({"backends": {
        "host|node": {"models": None},
        "broken-entry": [],
        "other": {"models": [{"model_key": []}, {"model_key": "model",
                             "aliases": [None, "ok", 1]}]},
    }}), encoding="utf-8")
    remembered = cache.remembered_models()
    assert [(item["model_key"], item["aliases"]) for item in remembered] == [("model", ["ok"])]

    path.write_text(json.dumps({"backends": {"llama|node:8000": []}}), encoding="utf-8")
    node = SimpleNamespace(parent=None, is_hosted=False, kind="llama", model_key="new",
                           model_label="New", model_aliases=set(),
                           instance=SimpleNamespace(host="node", port=8000, name="Node"))
    assert cache.remember(SimpleNamespace(backends={node.instance.name: node}))
    assert cache.remembered_models()[0]["model_key"] == "new"


@pytest.mark.parametrize("raw", [False, True])
def test_frame_is_buffered_only_if_no_subscriber_received_it(raw):
    with client_import_root():
        channel = load_module("CLIENT/app/chat_bus/channel.py", "review_channel").ChatChannel("chat")

        class Socket:
            def __init__(self, disconnected=False):
                self.disconnected = disconnected
                self.sent = []

            async def send_text(self, text):
                if self.disconnected:
                    raise RuntimeError("socket closed")
                self.sent.append(text)

        frame = {"type": "content", "content": "final chunk"}
        text = json.dumps(frame)

        async def send():
            if raw:
                await channel.emit_raw(text)
            else:
                await channel.emit_frame(frame)

        async def scenario():
            live = Socket()
            channel.attach(live)
            channel.attach(Socket(disconnected=True))
            await send()
            assert live.sent == [text]
            assert not channel.buffered_frames()
            live.disconnected = True
            await send()
            assert not channel.subscribers
            assert channel.buffered_frames() == [text]

        asyncio.run(scenario())


def test_worker_capacity_can_shrink_and_recover_while_busy():
    async def scenario():
        node = SimpleNamespace(key=("endpoint",), model_key="model", capacity=2,
                               healthy=True, ctx_per_slot=1, label="endpoint",
                               instance=SimpleNamespace(name="endpoint"))
        queue = RequestQueue()
        pool = WorkerPool(SimpleNamespace(backends={node.key: node}), queue)
        entered = asyncio.Queue()
        finish = asyncio.Event()

        async def execute(backend, req):
            entered.put_nowait(req)
            await finish.wait()

        pool._execute = execute
        pool.start()
        try:
            for owner in ("first", "second"):
                await queue.enqueue(request(owner))
                await asyncio.wait_for(entered.get(), 1)
            states = list(pool._workers[node.key])
            node.capacity = 1
            pool.reconcile()
            assert [state["retire"] for state in states] == [False, True]
            node.capacity = 2
            pool.reconcile()
            assert pool._workers[node.key] == states
            assert all(not state["retire"] for state in states)
            # Both slots must serve new work without waiting for another watchdog pass.
            finish.set()
            await asyncio.sleep(0)
            finish.clear()
            for owner in ("third", "fourth"):
                await queue.enqueue(request(owner))
                await asyncio.wait_for(entered.get(), 1)
        finally:
            await pool.stop()

    asyncio.run(scenario())

# ---------------------------------------------------------------------------
# 2026-12 boot/turn cost refactor: lazy workers, queue warm-up gate, one probe wave
# ---------------------------------------------------------------------------

def _node(name, model_key, capacity=2, healthy=True):
    return SimpleNamespace(key=(name,), model_key=model_key, capacity=capacity,
                           healthy=healthy, ctx_per_slot=1, label=name,
                           instance=SimpleNamespace(name=name))


def test_workers_start_on_first_request_not_at_boot():
    async def scenario():
        used, untouched = _node("used", "model", capacity=3), _node("idle", "other", capacity=8)
        registry = SimpleNamespace(backends={used.key: used, untouched.key: untouched})
        queue = RequestQueue()
        pool = WorkerPool(registry, queue)

        async def execute(backend, req):
            return None

        pool._execute = execute
        pool.start()
        try:
            # No turn yet -> no task per slot of a group nobody asked for.
            assert pool._tasks == []
            assert pool._workers == {}

            assert (await queue.enqueue(request("a"))).accepted   # helper uses model_key="model"
            assert len(pool._workers[used.key]) == 3
            assert untouched.key not in pool._workers             # its slots stay unspawned

            other = ChatRequest("b", SimpleNamespace(is_closed=False), model_key="other",
                                stop_event=asyncio.Event())
            assert (await queue.enqueue(other)).accepted
            assert len(pool._workers[untouched.key]) == 8
        finally:
            await pool.stop()

    asyncio.run(scenario())


def test_wait_queue_gate_releases_only_once_published():
    async def scenario():
        queue_module = __import__("app.server_queue.queue_manager", fromlist=["x"])
        queue_module.set_queue(None)
        assert queue_module.get_queue() is None
        assert await queue_module.wait_queue(timeout=0.01) is None

        published = RequestQueue()
        waiter = asyncio.create_task(queue_module.wait_queue(timeout=5))
        await asyncio.sleep(0.01)
        assert not waiter.done()          # warm-up still running
        queue_module.set_queue(published)
        try:
            assert await asyncio.wait_for(waiter, 1) is published
        finally:
            queue_module.set_queue(None)

    asyncio.run(scenario())


def test_start_all_probes_endpoints_and_attach_only_in_one_wave():
    """The attach-only probe must START before the hosted endpoints finish (one gather)."""
    from app.providers.llama.backend_registry import LlmBackendRegistry

    async def scenario():
        registry = LlmBackendRegistry([])
        endpoint = SimpleNamespace(key=("hosted",), parent=None, spawnable=False,
                                   label="hosted", kind="openai")
        node = SimpleNamespace(key=("node",), parent=None, spawnable=False,
                               label="node", kind="llama")
        local = SimpleNamespace(key=("local",), parent=None, spawnable=True,
                                label="local", kind="llama")
        registry.endpoints = {endpoint.key: endpoint}
        registry.backends = {node.key: node, local.key: local}

        order = []
        endpoint_started, attach_started = asyncio.Event(), asyncio.Event()

        async def start_one(backend):
            order.append(backend.label)
            if backend is endpoint:
                endpoint_started.set()
                await asyncio.wait_for(attach_started.wait(), 1)
            elif backend is node:
                attach_started.set()
                await asyncio.wait_for(endpoint_started.wait(), 1)
            return backend, True

        registry._start_one = start_one
        registry.sync_hosted_models = lambda: order.append("sync")
        registry.registry_title = lambda: "FLEET"
        registry.log_fleet_table = lambda *a, **k: None
        registry._remember_models = lambda: None

        assert await asyncio.wait_for(registry.start_all(), 5) is True
        # Both attach waves overlapped, hosted expansion came after, local spawn last.
        assert order[:2] == ["hosted", "node"] or order[:2] == ["node", "hosted"]
        assert order[-2:] == ["sync", "local"]

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 2026-12 audit fixes
# ---------------------------------------------------------------------------

def test_wait_queue_signal_is_per_event_loop():
    """The queue-ready signal must not bind itself to the FIRST loop that waited.

    asyncio.Event binds to the loop that parks on it; a module-level Event therefore raised
    "is bound to a different event loop" for every later loop (each pytest scenario runs in
    its own asyncio.run, and the SERVER boots on one loop then serves on another).
    """
    async def scenario():
        queue_module = __import__("app.server_queue.queue_manager", fromlist=["x"])
        queue_module.set_queue(None)
        # Parks on the event -> this loop is the one that used to get bound forever.
        assert await queue_module.wait_queue(timeout=0.01) is None

        published = RequestQueue()
        waiter = asyncio.create_task(queue_module.wait_queue(timeout=5))
        await asyncio.sleep(0.01)
        queue_module.set_queue(published)
        try:
            assert await asyncio.wait_for(waiter, 1) is published
        finally:
            queue_module.set_queue(None)

    asyncio.run(scenario())
    asyncio.run(scenario())          # SECOND loop in the same process must work too


def test_wait_listening_returns_at_once_in_relay_mode():
    """WEB-RELAY mode binds no local port, so code.py must not sit out the full timeout."""
    import time

    from app.providers.coolems import server_provider as sp

    original = sp.USE_WEB_SERVER
    sp.USE_WEB_SERVER = "relay.example:443"
    try:
        async def scenario():
            holder = SimpleNamespace(_listening_event=None)   # never set in relay mode
            started = time.monotonic()
            ok = await sp.CoolemsServerProvider.wait_listening(holder, timeout=5)
            return ok, time.monotonic() - started

        ok, elapsed = asyncio.run(scenario())
    finally:
        sp.USE_WEB_SERVER = original

    assert ok is True
    assert elapsed < 1.0
