"""Regression tests for running many sessions in parallel against one model server.

Born from the 2026-12-11 investigation of "10 workspaces, only 4 generated at once":

  * ``LLAMA_MAX_CONCURRENCY`` silently clamped a correctly configured 10-slot endpoint
    (``strata_servers.json`` "concurrency": 10 AND ``--parallel 10``) down to 8, so the
    picker showed "8 slot(s)" and two slots were never used.
  * ``profiles.json`` "max_parallel_slots": 4 admitted exactly 4 of 10 queued requests and
    said nothing about it - the queue looked like an idle 4-slot server.

Each test drives the REAL queue/backend classes; nothing here needs a live llama-server.
"""

import asyncio

import pytest

from config import (
    LLAMA_MAX_CONCURRENCY,
    MIN_AGENTIC_CONTEXT_TOKENS,
    LlamaServerInstance,
)
from app.providers.llama.model_identity import model_key as model_key_of
from app.providers.llama.registry.backend import LlmBackend
from app.server_queue.queue_manager import RequestQueue
from app.server_queue.request import ChatRequest

MODEL = "gemma-4-12b-it-Q6_K.gguf"
# The queue partitions by CANONICAL model key (lower-case basename, no .gguf), never by the
# display name a client sends - workers poll the canonical group.
KEY = model_key_of(MODEL)
USER = "admin@example.com"


def _backend(configured, reported):
    """A backend with the given config 'concurrency' and /props.total_slots."""
    backend = LlmBackend(
        LlamaServerInstance("strata", "127.0.0.1", 8081, configured), allow_spawn=False
    )
    backend.total_slots = reported
    return backend


class _Sink:
    """Minimal frame sink (the queue only reads is_closed)."""

    is_closed = False

    async def push_frame(self, frame):  # pragma: no cover - never used by the queue
        pass


def _request(index, cap):
    return ChatRequest(
        owner_key=f"conn{index}|conv{index}",
        user_key=USER,
        max_parallel=cap,
        sink=_Sink(),
        model=MODEL,
        conv_id=f"conv{index}",
    )


# --- capacity: the endpoint's real slot count must survive the sanity guard -----------

def test_ten_slot_endpoint_routes_ten_slots():
    """concurrency=10 + /props 10 must give capacity 10 (the log showed 10, UI showed 8)."""
    assert LLAMA_MAX_CONCURRENCY >= 10, "the guard still clamps a 10-slot endpoint"
    assert _backend(10, 10).capacity == 10


def test_capacity_still_capped_by_configured_and_reported():
    """The guard is a ceiling, not a floor: min(configured, reported, ceiling) holds."""
    assert _backend(10, 4).capacity == 4          # endpoint says 4 -> never over-admit
    assert _backend(4, 10).capacity == 4          # operator asked for 4
    assert _backend(None, 10).capacity == min(10, LLAMA_MAX_CONCURRENCY)


def test_capacity_ceiling_is_a_high_sanity_guard():
    """An absurd value is still clamped - the guard exists so a typo cannot thrash VRAM."""
    assert _backend(999, 999).capacity == LLAMA_MAX_CONCURRENCY


# --- queue: the profile cap decides how many run, and it must be observable ----------

def test_profile_cap_admits_exactly_that_many_and_reports_the_rest():
    """10 queued, cap 4: four run, six are held back AND counted as cap_blocked."""

    async def scenario():
        queue = RequestQueue()
        for i in range(10):
            assert (await queue.enqueue(_request(i, 4))).accepted

        running = [await queue.get(KEY) for _ in range(4)]
        assert {r.conv_id for r in running} == {"conv0", "conv1", "conv2", "conv3"}

        # The 5th worker finds nothing eligible and waits instead of stealing a 5th slot.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(queue.get(KEY), timeout=0.05)

        stats = queue.stats()
        assert stats["running"] == 4
        assert stats["pending"] == 6
        assert stats["cap_blocked"] == 6, "held-back requests must be visible in the stats"

        # Finishing one generation frees the user slot for exactly one waiter.
        await queue.mark_done(running[0])
        fifth = await asyncio.wait_for(queue.get(KEY), timeout=0.5)
        assert fifth.conv_id == "conv4"
        assert queue.stats()["cap_blocked"] == 5

    asyncio.run(scenario())


def test_cap_equal_to_slots_admits_every_workspace():
    """cap 10 on a 10-slot endpoint: all ten workspaces generate at the same time."""

    async def scenario():
        queue = RequestQueue()
        for i in range(10):
            assert (await queue.enqueue(_request(i, 10))).accepted

        running = await asyncio.wait_for(
            asyncio.gather(*[queue.get(KEY) for _ in range(10)]), timeout=0.5
        )
        assert len(running) == 10
        stats = queue.stats()
        assert stats["running"] == 10
        assert stats["cap_blocked"] == 0

        for req in running:
            await queue.mark_done(req)
        assert queue.stats()["running"] == 0

    asyncio.run(scenario())


# --- the shipped fleet configuration must stay coherent --------------------------------
#
# One dial lives in three files, and the 2026-12-11 bug was exactly that drift: the bat
# said --parallel 10, the guard said 8, the profile said 4. These tests read the SHIPPED
# files, so moving one of them without the others fails here instead of in a log at 3am.
# The shipped slot count itself is NOT hard-coded: the bat is the source of truth, the
# other two dials are checked against it (they are what silently queue a workspace away).

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _admin_profile():
    return json.loads((ROOT / "config" / "profiles.json").read_text(encoding="utf-8"))["admin"]


def _bat_knobs():
    """(PARALLEL, CTX) as set by the Gemma bat - the pair llama-server is really started with."""
    text = (ROOT / "providers" / "llama" / "ZZZ_LLAMA_GEMMA_4_12B.bat").read_text(
        encoding="utf-8", errors="replace"
    )

    def knob(name):
        match = re.search(rf'set "{name}=(\d+)"', text)
        assert match, f'no set "{name}=N" in the Gemma bat'
        return int(match.group(1))

    return knob("PARALLEL"), knob("CTX")


def _strata_8081():
    """The LOCAL endpoint the Gemma bat starts (127.0.0.1:8081).

    A remote node may also listen on 8081 on another host (it has its own slot count),
    so match host as well as port - the coherence check is about the local endpoint.
    """
    entries = json.loads(
        (ROOT / "config" / "strata_servers.json").read_text(encoding="utf-8")
    )
    local = [entry for entry in entries
             if entry.get("port") == 8081
             and str(entry.get("host", "")).lower() in ("127.0.0.1", "localhost", "::1")]
    assert local, "strata_servers.json has no local 8081 endpoint (127.0.0.1:8081)"
    return local[0]


def test_shipped_config_is_coherent_for_the_shipped_parallel_sessions():
    """Slot count, per-slot context, endpoint bound and guard must all agree."""
    parallel, ctx = _bat_knobs()
    assert parallel >= 1, f"bat --parallel {parallel} is not a usable slot count"

    cap = _admin_profile()["max_parallel_slots"]
    assert cap == parallel, (
        f"profile max_parallel_slots {cap} != bat --parallel {parallel}: the role admits "
        f"{cap} generation(s) while the endpoint serves {parallel} - one of the two dials "
        f"was moved alone"
    )

    per_slot = ctx // parallel
    assert per_slot >= MIN_AGENTIC_CONTEXT_TOKENS, (
        f"ctx {ctx} / {parallel} slots = {per_slot} tokens per slot, below the "
        f"{MIN_AGENTIC_CONTEXT_TOKENS} floor - every tool request would be refused"
    )
    assert _strata_8081()["concurrency"] >= cap, "the endpoint bound still limits the fleet"
    assert LLAMA_MAX_CONCURRENCY >= parallel, "the sanity guard still clamps this endpoint"


def test_socket_headroom_leaves_room_for_the_control_channel():
    """One socket per generating workspace PLUS the client's persistent control channel."""
    admin = _admin_profile()
    assert admin["max_connections"] > admin["max_parallel_slots"], (
        f"max_connections {admin['max_connections']} <= max_parallel_slots "
        f"{admin['max_parallel_slots']}: the control channel would push the last "
        f"workspace over the limit"
    )
