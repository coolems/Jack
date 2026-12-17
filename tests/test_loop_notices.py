"""Task 10 (M5): transient loop notices are replaced/expired instead of stacking.

Covers the registry contract, routing through the tool executor and budget guardian,
and the loop wiring (no raw corrective-notice appends left).
"""

import asyncio
import json
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace

from _client_imports import client_import_root

with client_import_root():
    from logic.react_loop.budget import TokenBudget
    from logic.react_loop.execution import _execute_tool_batch
    from logic.react_loop.notices import (
        LoopNotices,
        context_guardian_text,
        notify_generation_stopped,
        truncation_resume_text,
    )
    from logic.react_loop.state import LoopState
    from logic.repeat_guard import RepeatToolCallGuard

REPO = Path(__file__).resolve().parents[1]


class FakeWebSocket:
    def __init__(self, fail=False):
        self.fail = fail
        self.sent = []

    async def send_text(self, data):
        if self.fail:
            raise RuntimeError("socket closed")
        self.sent.append(json.loads(data))


class LoopNoticesTests(unittest.TestCase):
    def test_emit_same_kind_replaces_previous_message(self):
        notices = LoopNotices(default_ttl=2)
        msgs = [{"role": "user", "content": "current prompt"}]

        notices.emit(msgs, "context_recovery", "first", iteration=1)
        notices.emit(msgs, "context_recovery", "second", iteration=2)

        contents = [m["content"] for m in msgs]
        self.assertEqual(contents, ["current prompt", "second"])
        self.assertEqual(notices.active_kinds(), ["context_recovery"])
        # context_recovery's kind TTL is 3 iterations (it survives two provider calls).
        self.assertEqual(notices.expires_at("context_recovery"), 5)

    def test_default_ttl_expires_at_the_configured_iteration(self):
        notices = LoopNotices(default_ttl=2)
        msgs = [{"role": "user", "content": "prompt"}]
        notices.emit(msgs, "custom", "temporary", iteration=5)

        # 5 -> 6 is the one following provider call; 7 is stale.
        self.assertEqual(notices.expire(msgs, 6), 0)
        self.assertIn("temporary", [m["content"] for m in msgs])
        self.assertEqual(notices.expire(msgs, 7), 1)
        self.assertEqual(msgs, [{"role": "user", "content": "prompt"}])
        self.assertEqual(notices.active_kinds(), [])

    def test_ttl_none_stays_until_explicitly_removed(self):
        notices = LoopNotices(default_ttl=2)
        msgs = [{"role": "user", "content": "prompt"}]
        notices.emit(msgs, "context_guardian", "guardian", iteration=0, ttl=None)

        self.assertEqual(notices.expire(msgs, 10_000), 0)
        self.assertEqual(len(msgs), 2)
        self.assertTrue(notices.remove(msgs, "context_guardian"))
        self.assertEqual(len(msgs), 1)
        self.assertFalse(notices.remove(msgs, "context_guardian"))

    def test_different_kinds_coexist_and_clear_removes_all(self):
        notices = LoopNotices(default_ttl=2)
        msgs = [{"role": "user", "content": "prompt"}]
        notices.emit(msgs, "context_recovery", "recover", iteration=0, ttl=3)
        notices.emit(msgs, "oversized_tool_args", "split", iteration=0, ttl=2)

        self.assertEqual(notices.active_kinds(), ["context_recovery", "oversized_tool_args"])
        self.assertEqual(len(msgs), 3)
        self.assertEqual(notices.clear(msgs), 2)
        self.assertEqual(msgs, [{"role": "user", "content": "prompt"}])

    def test_expiry_never_removes_an_equal_message_it_did_not_create(self):
        notices = LoopNotices(default_ttl=1)
        foreign = {"role": "user", "content": "[SYSTEM NOTICE] same text"}
        msgs = [foreign]
        notices.emit(msgs, "custom", "[SYSTEM NOTICE] same text", iteration=0, ttl=1)
        # Both dicts compare equal, but only the registry's own instance is removed.
        self.assertEqual(notices.expire(msgs, 1), 1)
        self.assertEqual(msgs, [foreign])
        self.assertIs(msgs[0], foreign)

    def test_emit_expires_stale_entries_before_appending(self):
        notices = LoopNotices(default_ttl=1)
        msgs = []
        notices.emit(msgs, "old", "old notice", iteration=0, ttl=1)
        notices.emit(msgs, "new", "new notice", iteration=5, ttl=3)
        self.assertEqual([m["content"] for m in msgs], ["new notice"])


class StopHelperTests(unittest.TestCase):
    def test_stop_frame_is_sent_once_and_errors_are_swallowed(self):
        ws = FakeWebSocket()
        asyncio.run(notify_generation_stopped(SimpleNamespace(websocket=ws)))
        self.assertEqual(ws.sent, [{
            "type": "system",
            "content": "Generation stopped. Type new message to continue.",
        }])

        broken = FakeWebSocket(fail=True)
        asyncio.run(notify_generation_stopped(SimpleNamespace(websocket=broken)))
        asyncio.run(notify_generation_stopped(SimpleNamespace(websocket=None)))


def _def(name: str) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": f"{name} tool",
        "parameters": {"type": "object", "properties": {
            "filename": {"type": "string"},
            "pattern": {"type": "string"},
        }}}}


def _config(*names):
    return SimpleNamespace(
        ollama_tools=[_def(n) for n in names],
        websocket=None,
        conversation_id="conv-test",
    )


def _tc(call_id: str, name: str, arguments) -> dict:
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}


class ExecutorNoticeRoutingTests(unittest.TestCase):
    def test_repeat_guard_notice_goes_through_registry_and_replaces(self):
        class Exec:
            calls = []

            async def execute(self, **kwargs):
                self.calls.append(kwargs)
                return "should not run"

        ex = Exec()
        cfg = _config("read_file")
        guard = RepeatToolCallGuard(window=1)
        guard.record("read_file", {"filename": "a.py"}, "old result")
        notices = LoopNotices(default_ttl=2)

        async def scenario():
            msgs = []
            await _execute_tool_batch(
                [_tc("c1", "read_file", {"filename": "a.py"})], ex, cfg, msgs, [],
                guard, notices=notices, iteration=3,
            )
            first = list(msgs)
            await _execute_tool_batch(
                [_tc("c2", "read_file", {"filename": "a.py"})], ex, cfg, msgs, [],
                guard, notices=notices, iteration=4,
            )
            return first, msgs

        first, msgs = asyncio.run(scenario())
        self.assertEqual(ex.calls, [])
        # Tool result first, then the single registry-owned user notice.
        self.assertEqual([m["role"] for m in first], ["tool", "user"])
        self.assertIn("NOT RE-RUN", first[0]["content"])
        self.assertIn("[SYSTEM NOTICE]", first[1]["content"])
        # Second rejection replaced the first notice instead of stacking a second one.
        self.assertEqual([m["role"] for m in msgs], ["tool", "tool", "user"])
        self.assertEqual(sum(1 for m in msgs if m["role"] == "user"), 1)
        self.assertEqual(notices.active_kinds(), ["repeat_guard"])
        self.assertEqual(notices.expires_at("repeat_guard"), 6)


class BudgetGuardianNoticeTests(unittest.TestCase):
    def test_guardian_notice_is_registry_owned_and_cleared_when_context_recovers(self):
        budget = TokenBudget(logging.getLogger("test.notices"),
                             lambda: 1000, lambda: 1000)
        cfg = SimpleNamespace(provider=None, model=None, websocket=None, ollama_tools=[])
        state = LoopState()
        state.anchor_set = True
        state.seed_attempted = True
        notices = LoopNotices(default_ttl=2)
        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "current", "_protect": True},
            {"role": "assistant", "content": "x" * 5000},
        ]

        asyncio.run(budget.apply(state, msgs, cfg, 0, notices=notices))
        self.assertIn("context_guardian", notices.active_kinds())
        guardian_msgs = [m for m in msgs
                         if m.get("role") == "user" and "context window is at" in m.get("content", "")]
        self.assertEqual(len(guardian_msgs), 1)
        self.assertIsNone(notices.expires_at("context_guardian"))

        # The next iteration sees the context below the guardian threshold: the stale
        # instruction is removed by state, not left in the live context.
        asyncio.run(budget.apply(state, msgs, cfg, 1, notices=notices))
        self.assertNotIn("context_guardian", notices.active_kinds())
        self.assertFalse(any("context window is at" in m.get("content", "") for m in msgs))


class LoopWiringTests(unittest.TestCase):
    def test_loop_owns_one_registry_and_no_raw_notice_appends(self):
        src = (REPO / "CLIENT" / "logic" / "react_loop" / "loop.py").read_text(encoding="utf-8")
        self.assertIn("notices = LoopNotices()", src)
        self.assertIn("notices.expire(messages, tool_iteration)", src)
        self.assertIn("notices=notices", src)
        self.assertIn("notify_generation_stopped(config)", src)
        # the copy-pasted stop frame and old raw corrective-notice vars are gone
        self.assertNotIn("force_completion_msg", src)
        self.assertNotIn("recovery_notice", src)
        self.assertNotIn("Generation stopped. Type new message to continue.", src)

    def test_execution_and_budget_accept_the_registry(self):
        exec_src = (REPO / "CLIENT" / "logic" / "react_loop" / "execution.py").read_text(encoding="utf-8")
        budget_src = (REPO / "CLIENT" / "logic" / "react_loop" / "budget.py").read_text(encoding="utf-8")
        self.assertIn("notices: Optional[Any] = None", exec_src)
        self.assertIn('notices.emit(messages, kind, content, iteration=iteration)', exec_src)
        self.assertIn("notices: Any = None", budget_src)
        self.assertIn('notices.emit(', budget_src)
        self.assertIn('"context_guardian"', budget_src)

    def test_notice_builders_no_longer_require_a_completion_marker(self):
        guardian = context_guardian_text(95, 950, 50, 1000, "trim could not free room")
        self.assertIn("final response with no tool call", guardian)
        self.assertNotIn("TASK DONE", guardian)
        resumed = truncation_resume_text("Your previous answer was cut off.")
        self.assertEqual(resumed, "[SYSTEM NOTICE] Your previous answer was cut off.")


if __name__ == "__main__":
    unittest.main()
