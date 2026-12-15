"""Task 5 (M2): a batch of independent read-only tool calls runs concurrently.

``_execute_single_tool_call`` is split into prepare -> run -> append, and
``_execute_tool_batch`` gathers a run of parallel-safe calls while still appending every
result (and every pre-execution rejection) in the ORIGINAL call order. Everything that is
not read-only stays a strict sequential barrier.
"""

import asyncio
import json
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from _client_imports import client_import_root

with client_import_root():
    from logic.react_loop.execution import (
        PARALLEL_SAFE_TOOLS,
        _execute_single_tool_call,
        _execute_tool_batch,
        can_run_parallel,
    )
    from logic.repeat_guard import RepeatToolCallGuard
    from logic.tool_lock import SCREEN_BROWSER_TOOLS

REPO = Path(__file__).resolve().parents[1]


def _def(name: str, **props) -> dict:
    # Both a file and a search-pattern field, so grep/read_file schemas validate either call.
    props = props or {"filename": {"type": "string"}, "pattern": {"type": "string"}}
    return {"type": "function", "function": {
        "name": name, "description": f"{name} tool",
        "parameters": {"type": "object", "properties": props}}}


def _config(*names):
    return SimpleNamespace(
        ollama_tools=[_def(n) for n in names],
        websocket=None,
        conversation_id="conv-test",
    )


def _tc(call_id: str, name: str, arguments) -> dict:
    args = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": args}}


class FakeExecutor:
    """Records how many calls ran at once and returns a deterministic result."""

    def __init__(self, delay: float = 0.05, fail=()):
        self.delay = delay
        self.fail = set(fail)
        self.active = 0
        self.max_active = 0
        self.calls = []

    async def execute(self, tool_name, tool_args, conversation_history, websocket,
                      live_messages=None, conversation_id=None):
        self.calls.append((tool_name, tool_args))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delay)
            if tool_name in self.fail:
                raise RuntimeError("boom")
            label = tool_args.get("filename") or tool_args.get("pattern") or ""
            return f"result:{tool_name}:{label}"
        finally:
            self.active -= 1


class ConcurrencyTests(unittest.TestCase):
    def test_batch_runs_concurrently_and_keeps_call_order(self):
        async def scenario():
            ex = FakeExecutor(delay=0.05)
            cfg = _config("read_file", "grep", "list_files")
            tcs = [
                _tc("c1", "read_file", {"filename": "a.py"}),
                _tc("c2", "grep", {"pattern": "TODO"}),
                _tc("c3", "list_files", {"filename": "."}),
            ]
            msgs = []
            t0 = time.monotonic()
            await _execute_tool_batch(tcs, ex, cfg, msgs, [], None)
            return time.monotonic() - t0, ex, msgs

        elapsed, ex, msgs = asyncio.run(scenario())
        self.assertEqual(ex.max_active, 3, "the three reads must overlap")
        self.assertLess(elapsed, 0.14, "sequential would be >= 0.15s")
        # Results land in the ORIGINAL call order, one message per tool_call_id.
        self.assertEqual([m["tool_call_id"] for m in msgs], ["c1", "c2", "c3"])
        self.assertEqual([m["role"] for m in msgs], ["tool"] * 3)
        self.assertEqual(msgs[0]["content"], "result:read_file:a.py")
        self.assertEqual(msgs[1]["content"], "result:grep:TODO")
        self.assertEqual(msgs[2]["content"], "result:list_files:.")

    def test_rejections_keep_their_slot_in_the_batch(self):
        async def scenario():
            ex = FakeExecutor(delay=0.01)
            cfg = _config("read_file", "grep")
            tcs = [
                _tc("c1", "read_file", {"filename": "a.py"}),
                _tc("c2", "read_file", "{not json"),
                _tc("c3", "grep", {"pattern": "x"}),
            ]
            msgs = []
            await _execute_tool_batch(tcs, ex, cfg, msgs, [], None)
            return ex, msgs

        ex, msgs = asyncio.run(scenario())
        self.assertEqual([m["tool_call_id"] for m in msgs], ["c1", "c2", "c3"])
        self.assertEqual(msgs[0]["content"], "result:read_file:a.py")
        self.assertIn("parsing failed", msgs[1]["content"])
        self.assertEqual(msgs[2]["content"], "result:grep:x")
        # The malformed call never reached the executor.
        self.assertEqual([c[0] for c in ex.calls], ["read_file", "grep"])

    def test_failure_is_isolated_and_not_recorded_by_the_repeat_guard(self):
        async def scenario():
            ex = FakeExecutor(delay=0.01, fail={"grep"})
            cfg = _config("read_file", "grep")
            tcs = [
                _tc("c1", "read_file", {"filename": "a.py"}),
                _tc("c2", "grep", {"pattern": "x"}),
            ]
            guard = RepeatToolCallGuard(window=1)
            msgs = []
            await _execute_tool_batch(tcs, ex, cfg, msgs, [], guard)
            return msgs, guard

        msgs, guard = asyncio.run(scenario())
        self.assertEqual(msgs[0]["content"], "result:read_file:a.py")
        self.assertEqual(msgs[1]["tool_call_id"], "c2")
        self.assertEqual(msgs[1]["content"], "Tool execution error: boom")
        # Only the call that actually executed is remembered.
        self.assertEqual(len(guard._history), 1)
        self.assertEqual(guard._history[0][0], "read_file")

    def test_repeat_guard_rejection_is_appended_in_its_slot(self):
        async def scenario():
            ex = FakeExecutor(delay=0.01)
            cfg = _config("read_file", "grep")
            guard = RepeatToolCallGuard(window=1)
            guard.record("read_file", {"filename": "a.py"}, "old result")
            tcs = [
                _tc("c1", "grep", {"pattern": "x"}),
                _tc("c2", "read_file", {"filename": "a.py"}),
            ]
            msgs = []
            await _execute_tool_batch(tcs, ex, cfg, msgs, [], guard)
            return ex, msgs

        ex, msgs = asyncio.run(scenario())
        self.assertEqual(msgs[0]["tool_call_id"], "c1")
        self.assertEqual(msgs[0]["content"], "result:grep:x")
        # rejection = role=tool "NOT RE-RUN" + the [SYSTEM NOTICE] user message
        self.assertEqual(msgs[1]["tool_call_id"], "c2")
        self.assertIn("NOT RE-RUN", msgs[1]["content"])
        self.assertEqual(msgs[2]["role"], "user")
        self.assertIn("[SYSTEM NOTICE]", msgs[2]["content"])
        self.assertEqual([c[0] for c in ex.calls], ["grep"])


class SingleCallTests(unittest.TestCase):
    def test_single_path_unchanged_contract(self):
        async def scenario():
            ex = FakeExecutor(delay=0)
            cfg = _config("read_file")
            guard = RepeatToolCallGuard(window=1)
            msgs = []
            await _execute_single_tool_call(
                _tc("c1", "read_file", {"filename": "a.py"}), ex, cfg, msgs, [], guard)
            return msgs, guard

        msgs, guard = asyncio.run(scenario())
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["tool_call_id"], "c1")
        self.assertEqual(msgs[0]["content"], "result:read_file:a.py")
        self.assertEqual(len(guard._history), 1)


class AllowlistTests(unittest.TestCase):
    def test_only_read_only_tools_may_run_in_parallel(self):
        for name in ("read_file", "list_files", "glob_files", "grep",
                     "view_image", "transcribe_image",
                     "web_search", "fetch_url", "youtube_search", "get_current_time"):
            self.assertTrue(can_run_parallel(name), name)

    def test_side_effect_and_interactive_tools_stay_sequential(self):
        for name in ("python_exec", "write_file", "edit_file", "insert_lines",
                     "delete_file", "move_file", "rename_file", "generate_image",
                     "git_clone", "ask_user_question", "request_tools",
                     "start_background_job", "collect_background_job",
                     "check_background_jobs", "cancel_background_job",
                     "cua_click", "cua_screenshot", "goto", "browser_screenshot",
                     "check_url", "download_file"):
            self.assertFalse(can_run_parallel(name), name)

    def test_allowlist_never_contains_a_screen_or_browser_tool(self):
        self.assertFalse(PARALLEL_SAFE_TOOLS & set(SCREEN_BROWSER_TOOLS))
        self.assertNotIn("python_exec", PARALLEL_SAFE_TOOLS)


class LoopWiringTests(unittest.TestCase):
    def test_loop_uses_the_batch_dispatcher_for_consecutive_runs(self):
        src = (REPO / "CLIENT" / "logic" / "react_loop" / "loop.py").read_text(encoding="utf-8")
        self.assertIn("_execute_tool_batch(", src)
        self.assertIn("can_run_parallel(", src)
        self.assertIn("while tc_idx < len(tool_calls):", src)
        # the old strictly-sequential enumerate loop is gone
        self.assertNotIn("for tc_idx, tc in enumerate(tool_calls):", src)

    def test_ui_last_tool_strip_ignores_another_parallel_call(self):
        js = (REPO / "CLIENT" / "static" / "ui" / "cycle-shell.js").read_text(encoding="utf-8")
        self.assertIn("_stripId !== _doneId", js)


if __name__ == "__main__":
    unittest.main()
