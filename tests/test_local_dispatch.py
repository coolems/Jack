"""ToolExecutor must hand the turn's channel (or its recorder) to CLIENT-local tools.

The regression this pins: a CLIENT-local tool used to fail with 'no live chat channel'
because the executor never passed the channel to the local dispatch. ask_user_question
is the local tool that owns a card + Future on this machine; the executor must give it
the turn's channel, or - when the caller built none - a fallback carrying the
executor's own recorder so the card still reaches the UI.
"""
import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path

from _client_imports import client_import_root

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "CLIENT"


class _FakeRecorder:
    """Stand-in for the turn's CycleRecorder."""

    def __init__(self):
        self.rows = []


class _FakeChannel:
    def __init__(self, recorder):
        self.cycle = recorder


class ExecutorLocalDispatchTests(unittest.TestCase):
    """ToolExecutor must hand the turn's channel (or its recorder) to local tools."""

    def _load_executor(self):
        # Load tool_executor as part of a 'logic' package so its relative imports
        # (from .tool_lock import ...) resolve. The package __init__ is replaced by an
        # empty namespace BEFORE any import of 'logic', so the heavy CLIENT graph
        # (logic/__init__ -> normal -> app.providers.coolems_client) never loads.
        pkg_path = CLIENT / "logic"
        pkg = types.ModuleType("logic")
        pkg.__path__ = [str(pkg_path)]
        sys.modules["logic"] = pkg

        # Stub the heavy module-level imports of tool_executor so it loads standalone.
        stubs = {
            "client_config": types.ModuleType("client_config"),
            "app.providers": types.ModuleType("app.providers"),
        }
        stubs["client_config"].MODEL_NAME = "test-model"
        stubs["client_config"].AGENTIC_TOOL_OUTPUT_MAX_CHARS = 8000
        stubs["client_config"].PYEXEC_ABORT_RESULT_PREFIX = "ABORTED"
        # logic/tool_result_cap.py reads the per-result history bound at import time
        stubs["client_config"].AGENTIC_TOOL_RESULT_MAX_CHARS = 24000
        stubs["client_config"].AGENTIC_TOOL_RESULT_TAIL_CHARS = 6000
        stubs["client_config"].AGENTIC_TOOL_RESULT_SPILL_KEEP = 40
        stubs["app.providers"].BaseProvider = object
        saved = {k: sys.modules.get(k) for k in stubs}
        sys.modules.update(stubs)
        try:
            spec = importlib.util.spec_from_file_location(
                "logic.tool_executor", pkg_path / "tool_executor.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules["logic.tool_executor"] = mod
            spec.loader.exec_module(mod)
            return mod
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def _patch_registry(self):
        captured = {}

        async def _fake_call(name, args, *, channel, websocket, conversation_id,
                             session_timer, role):
            captured["channel"] = channel
            return "OK"

        import tools.local_ask_registry as reg
        saved = (reg.is_local_tool, reg.call)
        reg.is_local_tool = lambda name: name == "ask_user_question"
        reg.call = _fake_call
        self.addCleanup(lambda: (setattr(reg, "is_local_tool", saved[0]),
                                 setattr(reg, "call", saved[1])))
        return captured

    class _Orch:
        async def execute_tool(self, *a, **k):  # pragma: no cover - must not run
            raise AssertionError("remote dispatch must not run for local tools")

    class _Ws:
        async def send_text(self, text):
            pass

    def test_local_channel_fallback_uses_recorder(self):
        # tool_executor imports `app.turn_log` (CLIENT tree) at module level: the CLIENT
        # import root is active for this block only (tests/conftest.py restores afterwards).
        with client_import_root():
            mod = self._load_executor()
            recorder = _FakeRecorder()
            captured = self._patch_registry()

            executor = mod.ToolExecutor(self._Orch(), cycle=recorder, channel=None)
            result = asyncio.run(executor.execute(
                "ask_user_question", {"question": "hi?"},
                conversation_history=[], websocket=self._Ws(), conversation_id="conv-test"))
            self.assertEqual(result, "OK")
            # The fallback channel must carry the executor's recorder.
            self.assertIsNotNone(captured.get("channel"))
            self.assertIs(captured["channel"].cycle, recorder)

    def test_channel_passed_through_when_present(self):
        with client_import_root():
            mod = self._load_executor()
            recorder = _FakeRecorder()
            channel = _FakeChannel(recorder)
            captured = self._patch_registry()

            executor = mod.ToolExecutor(self._Orch(), cycle=recorder, channel=channel)
            result = asyncio.run(executor.execute(
                "ask_user_question", {"question": "hi?"},
                conversation_history=[], websocket=self._Ws(), conversation_id="conv-test"))
            self.assertEqual(result, "OK")
            self.assertIs(captured["channel"], channel)


if __name__ == "__main__":
    unittest.main()