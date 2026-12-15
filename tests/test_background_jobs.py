"""Task 9 (M4): generic turn-owned background jobs.

``BackgroundJobs`` replaces the read-only ``ReadTasks``: any whitelisted long-running tool
(python_exec, run_tests, workspace reads) can start as a background job, its status can be
polled, it can time out or be cancelled (python_exec receives a shared threading.Event),
and its result is collected by id. Jobs die with the turn.
"""

import asyncio
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from _client_imports import client_import_root

with client_import_root():
    from logic.background_jobs import BackgroundJobs, COOPERATIVE_TOOLS
    from app.background_job_schema import (
        START_NAME, COLLECT_NAME, STATUS_NAME, CANCEL_NAME, JOB_TOOL_NAMES,
        BACKGROUND_TOOLS, READ_TOOLS, START, COLLECT, STATUS, CANCEL,
    )

REPO = Path(__file__).resolve().parents[1]

SCHEMA = {
    "read_file": {"parameters": {
        "type": "object", "properties": {"filename": {"type": "string"}},
        "required": ["filename"], "additionalProperties": False}},
    "python_exec": {"parameters": {
        "type": "object", "properties": {"code": {"type": "string"}},
        "required": ["code"], "additionalProperties": False}},
}
READ_ARGS = {"tool": "read_file", "arguments": {"filename": "README.md"}}
PY_ARGS = {"tool": "python_exec", "arguments": {"code": "print(1)"}}


def _start(args=READ_ARGS):
    return {START_NAME: args}


class RegistryTests(unittest.TestCase):
    def test_start_returns_immediately_and_collect_returns_result(self):
        async def scenario():
            jobs = BackgroundJobs()
            release = asyncio.Event()
            entered = asyncio.Event()

            async def execute(tool, args, cancel_event=None):
                entered.set()
                await release.wait()
                return "contents"

            t0 = time.monotonic()
            started = await jobs.handle(START_NAME, READ_ARGS, SCHEMA, execute)
            self.assertLess(time.monotonic() - t0, 0.2)
            self.assertIn("job-1", started)
            await asyncio.wait_for(entered.wait(), 1)
            self.assertIn("job-1: running",
                          await jobs.handle(STATUS_NAME, {}, SCHEMA, execute))
            release.set()
            self.assertEqual(
                await jobs.handle(COLLECT_NAME, {"id": "job-1"}, SCHEMA, execute),
                "contents")
            self.assertNotIn("job-1", jobs.jobs)
            self.assertIn("Error", await jobs.handle(
                COLLECT_NAME, {"id": "job-1"}, SCHEMA, execute))
            await jobs.close()

        asyncio.run(scenario())

    def test_validation_and_limit(self):
        async def scenario():
            jobs = BackgroundJobs()
            gate = asyncio.Event()

            async def execute(tool, args, cancel_event=None):
                await gate.wait()
                return "x"

            bad = await jobs.handle(
                START_NAME, {"tool": "write_file", "arguments": {}},
                {**SCHEMA, "write_file": {"parameters": {}}}, execute)
            self.assertIn("cannot run as a background job", bad)
            self.assertIn("not in this turn's schema", await jobs.handle(
                START_NAME, {"tool": "run_tests", "arguments": {}}, SCHEMA, execute))
            self.assertIn("missing required", await jobs.handle(
                START_NAME, {"tool": "read_file", "arguments": {}}, SCHEMA, execute))
            self.assertIn("timeout_seconds", await jobs.handle(
                START_NAME, {**READ_ARGS, "timeout_seconds": 0}, SCHEMA, execute))
            for i in range(3):
                self.assertIn(f"job-{i + 1}",
                              await jobs.handle(START_NAME, READ_ARGS, SCHEMA, execute))
            self.assertIn("limit 3", await jobs.handle(START_NAME, READ_ARGS, SCHEMA, execute))
            gate.set()
            await jobs.close()

        asyncio.run(scenario())

    def test_collect_with_wait_seconds_polls_without_consuming(self):
        async def scenario():
            jobs = BackgroundJobs()
            release = asyncio.Event()

            async def execute(tool, args, cancel_event=None):
                await release.wait()
                return "later"

            await jobs.handle(START_NAME, READ_ARGS, SCHEMA, execute)
            msg = await jobs.handle(COLLECT_NAME, {"id": "job-1", "wait_seconds": 0},
                                    SCHEMA, execute)
            self.assertIn("still running", msg)
            self.assertIn("job-1", jobs.jobs)
            release.set()
            self.assertEqual(await jobs.handle(
                COLLECT_NAME, {"id": "job-1"}, SCHEMA, execute), "later")
            await jobs.close()

        asyncio.run(scenario())

    def test_tool_exception_becomes_failed_job_not_loop_error(self):
        async def scenario():
            jobs = BackgroundJobs()

            async def execute(tool, args, cancel_event=None):
                raise RuntimeError("boom")

            await jobs.handle(START_NAME, READ_ARGS, SCHEMA, execute)
            result = await jobs.handle(COLLECT_NAME, {"id": "job-1"}, SCHEMA, execute)
            self.assertIn("failed: boom", result)
            await jobs.close()

        asyncio.run(scenario())


class TimeoutCancelTests(unittest.TestCase):
    def test_timeout_signals_cancel_event_and_keeps_partial_result(self):
        async def scenario():
            jobs = BackgroundJobs(cancel_grace=0.5)

            async def execute(tool, args, cancel_event=None):
                for _ in range(500):
                    if cancel_event.is_set():
                        return "partial output"
                    await asyncio.sleep(0.005)
                return "never"

            started = await jobs.handle(
                START_NAME, {**PY_ARGS, "timeout_seconds": 0.05}, SCHEMA, execute)
            self.assertIn("0.05s time limit", started)
            job = jobs.jobs["job-1"]
            for _ in range(100):
                if job.status != "running":
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(job.status, "timed_out")
            result = await jobs.handle(COLLECT_NAME, {"id": "job-1"}, SCHEMA, execute)
            self.assertIn("time limit", result)
            self.assertIn("partial output", result)
            await jobs.close()

        asyncio.run(scenario())

    def test_timeout_cancels_uncooperative_tool_after_grace(self):
        async def scenario():
            jobs = BackgroundJobs(cancel_grace=0.05)

            async def execute(tool, args, cancel_event=None):
                await asyncio.sleep(10)
                return "late"

            await jobs.handle(START_NAME, {**READ_ARGS, "timeout_seconds": 0.03},
                              SCHEMA, execute)
            job = jobs.jobs["job-1"]
            for _ in range(200):
                if job.status != "running":
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(job.status, "timed_out")
            result = await jobs.handle(COLLECT_NAME, {"id": "job-1"}, SCHEMA, execute)
            self.assertIn("time limit", result)
            await jobs.close()

        asyncio.run(scenario())

    def test_cancel_running_cooperative_job(self):
        async def scenario():
            jobs = BackgroundJobs(cancel_grace=0.5)
            started_event = asyncio.Event()

            async def execute(tool, args, cancel_event=None):
                started_event.set()
                while not cancel_event.is_set():
                    await asyncio.sleep(0.005)
                return "stopped early"

            await jobs.handle(START_NAME, PY_ARGS, SCHEMA, execute)
            await asyncio.wait_for(started_event.wait(), 1)
            msg = await jobs.handle(CANCEL_NAME, {"id": "job-1"}, SCHEMA, execute)
            self.assertIn("job-1", msg)
            job = jobs.jobs["job-1"]
            self.assertEqual(job.status, "cancelled")
            result = await jobs.handle(COLLECT_NAME, {"id": "job-1"}, SCHEMA, execute)
            self.assertIn("cancelled", result)
            self.assertIn("stopped early", result)
            await jobs.close()

        asyncio.run(scenario())

    def test_cancel_hard_cancels_uncooperative_tool(self):
        async def scenario():
            jobs = BackgroundJobs(cancel_grace=0.05)

            async def execute(tool, args, cancel_event=None):
                await asyncio.sleep(10)
                return "late"

            await jobs.handle(START_NAME, READ_ARGS, SCHEMA, execute)
            await asyncio.sleep(0)
            msg = await jobs.handle(CANCEL_NAME, {"id": "job-1"}, SCHEMA, execute)
            self.assertIn("job-1", msg)
            self.assertEqual(jobs.jobs["job-1"].status, "cancelled")
            await jobs.close()

        asyncio.run(scenario())

    def test_close_signals_and_clears_every_job(self):
        async def scenario():
            jobs = BackgroundJobs(cancel_grace=0.05)
            events = []

            async def execute(tool, args, cancel_event=None):
                events.append(cancel_event)
                while not cancel_event.is_set():
                    await asyncio.sleep(0.005)
                return "aborted"

            await jobs.handle(START_NAME, PY_ARGS, SCHEMA, execute)
            await jobs.handle(START_NAME, READ_ARGS, SCHEMA, execute)
            await asyncio.sleep(0.01)
            await jobs.close()
            self.assertFalse(jobs.jobs)
            self.assertEqual(len(events), 2)
            self.assertTrue(all(ev.is_set() for ev in events))

        asyncio.run(scenario())


class SchemaInjectionTests(unittest.TestCase):
    def test_job_schema_contracts(self):
        self.assertEqual(JOB_TOOL_NAMES,
                         {START_NAME, COLLECT_NAME, STATUS_NAME, CANCEL_NAME})
        self.assertEqual(START["function"]["parameters"]["required"], ["tool", "arguments"])
        self.assertEqual(COLLECT["function"]["parameters"]["required"], ["id"])
        self.assertEqual(CANCEL["function"]["parameters"]["required"], ["id"])
        self.assertEqual(STATUS["function"]["parameters"]["required"], [])
        self.assertTrue(set(READ_TOOLS) <= set(BACKGROUND_TOOLS))
        self.assertIn("python_exec", BACKGROUND_TOOLS)
        self.assertNotIn("write_file", BACKGROUND_TOOLS)
        self.assertIn("python_exec", COOPERATIVE_TOOLS)

    def test_job_tools_injected_only_with_background_capable_tool(self):
        with client_import_root():
            from CLIENT.tools.remote_tools.orchestrator import RemoteToolOrchestrator

            async def scenario():
                orch = RemoteToolOrchestrator()
                orch._initialized = True
                orch.local_definitions = AsyncMock(return_value=[])
                defs = [
                    {"definition": {"type": "function", "function": {"name": "python_exec"}}},
                    {"definition": {"type": "function", "function": {"name": "read_file"}}},
                ]
                orch._cache.set_definitions(defs, ["python_exec", "read_file"])
                base = await orch.base_tools()
                self.assertEqual({d["function"]["name"] for d in base}, {"request_tools"})
                grown = await orch.inject_tools(base, ["python_exec"])
                names = {d["function"]["name"] for d in grown}
                self.assertTrue({"python_exec", *JOB_TOOL_NAMES} <= names)
                only_requests = await orch.inject_tools(base, ["nope"])
                self.assertEqual({d["function"]["name"] for d in only_requests},
                                 {"request_tools"})

            asyncio.run(scenario())


class WiringTests(unittest.TestCase):
    def test_loop_wires_background_jobs(self):
        src = (REPO / "CLIENT" / "logic" / "react_loop" / "loop.py").read_text(
            encoding="utf-8")
        for needle in ("BackgroundJobs()", "jobs.handle(_fn, args, schema, run_job)",
                       "cancel_event=cancel_event", "await jobs.close()", "JOB_TOOL_NAMES"):
            self.assertIn(needle, src)
        for old in ("start_background_read", "collect_background_read", "ReadTasks"):
            self.assertNotIn(old, src)
        self.assertFalse((REPO / "CLIENT" / "logic" / "read_tasks.py").exists())

    def test_python_exec_receives_job_cancel_event(self):
        with client_import_root():
            import app.chat_bus.pyexec_abort as pyexec_abort
            from logic.tool_executor import ToolExecutor

            captured = {}

            class FakeOrch:
                async def execute_tool(self, tool_name, arguments, **kwargs):
                    captured["tool"] = tool_name
                    captured["abort_event"] = kwargs.get("abort_event")
                    captured["registered"] = any(
                        v is kwargs.get("abort_event") for v in pyexec_abort._events.values())
                    return "ran"

            class FakeWS:
                async def send_text(self, text):
                    pass

            ex = ToolExecutor(orchestrator=FakeOrch())

            async def allow(*args, **kwargs):
                return SimpleNamespace(allowed=True, decision="allow", request_id="")

            ex._ask_user_for_python_exec = allow
            ev = threading.Event()
            out = asyncio.run(ex.execute(
                "python_exec", {"code": "print(1)"}, [], FakeWS(),
                conversation_id="conv-test", cancel_event=ev))
            self.assertEqual(out, "ran")
            self.assertEqual(captured["tool"], "python_exec")
            self.assertIs(captured["abort_event"], ev)
            self.assertTrue(captured["registered"])
            self.assertTrue(hasattr(pyexec_abort, "register_event"))


if __name__ == "__main__":
    unittest.main()
