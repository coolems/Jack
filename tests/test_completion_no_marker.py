"""Task 12 (M6): the completion signal is structural, not a magic string in prose.

A reply with NO tool call IS the final answer: the loop stops in one provider call and
never asks the model to repeat itself. The "Agentic AI: TASK DONE" marker protocol (and
the thinking-stall re-prompt that enforced it) is gone from the loop, the notices and
every prompt contract.
"""

import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from _client_imports import client_import_root

REPO = Path(__file__).resolve().parents[1]


def _stats(**kw):
    base = dict(prompt_tokens=123, generated_tokens=45, truncated=False,
                discarded_tool_calls=False, context_window=0, calculated_speed=0,
                tokens_remaining=0, reasoning_content="")
    base.update(kw)
    return SimpleNamespace(**base)


def _def(name):
    return {"type": "function", "function": {
        "name": name, "description": f"{name} tool",
        "parameters": {"type": "object", "properties": {"filename": {"type": "string"}}}}}


def _tool_result(name="read_file", args=None, call_id="call-1"):
    return {"type": "tool_calls",
            "tool_calls": [{"id": call_id, "type": "function",
                            "function": {"name": name,
                                         "arguments": json.dumps(args or {"filename": "a.py"})}}]}


class _FakeExecutor:
    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return "file contents"


class CompletionWithoutMarkerTests(unittest.TestCase):
    def _run(self, provider, tools=None):
        with client_import_root():
            import logic.react_loop as react_loop
            saved = (react_loop.max_history_tokens, react_loop.get_context_window,
                     react_loop.call_provider_with_retry)
            react_loop.max_history_tokens = lambda: 100_000
            react_loop.get_context_window = lambda: 120_000
            react_loop.call_provider_with_retry = provider
            try:
                cfg = SimpleNamespace(provider=None, model="m", websocket=None, stop_event=None,
                                      conversation_id="conv-complete",
                                      ollama_tools=list(tools or []))
                executor = _FakeExecutor()
                outcome = asyncio.run(react_loop.run_react_loop(
                    cfg, [{"role": "system", "content": "s"},
                          {"role": "user", "content": "u", "_protect": True}],
                    executor, [], return_result=True))
                return outcome, executor
            finally:
                (react_loop.max_history_tokens, react_loop.get_context_window,
                 react_loop.call_provider_with_retry) = saved

    def test_plain_text_reply_ends_the_turn_with_no_marker(self):
        calls = []
        answer = "Here is your answer: the audit is finished."

        async def provider(config, messages, enable_thinking_override=None):
            calls.append([dict(m) for m in messages])
            return answer, _stats()

        outcome, executor = self._run(provider)
        self.assertEqual(outcome.stop_reason, "done")
        self.assertEqual(outcome.final_response, answer)
        self.assertEqual(outcome.iterations, 0)
        self.assertEqual(outcome.usage.provider_calls, 1)
        self.assertEqual(len(calls), 1, "a text-only reply must end the loop immediately")
        self.assertEqual(executor.calls, [])

    def test_no_stall_notice_is_injected_after_a_text_only_reply(self):
        calls = []
        texts = []

        async def provider(config, messages, enable_thinking_override=None):
            calls.append(messages)
            texts.append(messages[-1])
            return "Let me think about the next step.", _stats()

        outcome, _ = self._run(provider)
        # Previously this was a "thinking step" (stall notice after 2 replies, extra calls).
        self.assertEqual(len(calls), 1)
        self.assertEqual(outcome.final_response, "Let me think about the next step.")
        self.assertFalse(any("[SYSTEM NOTICE]" in str(m.get("content", "")) for m in calls[0]))
        self.assertEqual(texts, calls[0][-1:])

    def test_tool_call_then_text_answer_ends_the_turn(self):
        replies = [_tool_result(), "Done: a.py contains 'file contents'."]
        calls = []

        async def provider(config, messages, enable_thinking_override=None):
            calls.append([dict(m) for m in messages])
            return replies[len(calls) - 1], _stats()

        outcome, executor = self._run(provider, tools=[_def("read_file")])
        self.assertEqual(outcome.stop_reason, "done")
        self.assertEqual(outcome.final_response, "Done: a.py contains 'file contents'.")
        self.assertEqual(len(calls), 2, "one provider call for the tool batch, one for the answer")
        self.assertEqual(len(executor.calls), 1)
        self.assertEqual(executor.calls[0]["tool_name"], "read_file")
        self.assertEqual(outcome.iterations, 1)
        self.assertEqual(outcome.usage.provider_calls, 2)

    def test_empty_reply_without_tool_calls_is_still_an_error(self):
        async def provider(config, messages, enable_thinking_override=None):
            return "", _stats()

        with self.assertRaises(RuntimeError):
            self._run(provider)


class MarkerProtocolRemovedTests(unittest.TestCase):
    def test_loop_source_has_no_marker_or_thinking_stall(self):
        src = (REPO / "CLIENT" / "logic" / "react_loop" / "loop.py").read_text(encoding="utf-8")
        self.assertNotIn("TASK DONE", src)
        self.assertNotIn("thinking_stall", src)
        self.assertNotIn("consecutive_thinking_count", src)
        self.assertNotIn("AGENTIC_MAX_THINKING_ITERATIONS", src)

    def test_prompt_contracts_no_longer_ask_for_a_marker(self):
        with client_import_root():
            from app.prompts import RESPONSE_LANG_RULE
            self.assertNotIn("TASK DONE", RESPONSE_LANG_RULE)
            self.assertIn("[LANG:xx]", RESPONSE_LANG_RULE)
        for rel in ("CLIENT/app/prompts/generic_tool_prompt.py", "CLIENT/app/prompts/planning_prompt.py"):
            src = (REPO / rel).read_text(encoding="utf-8")
            self.assertNotIn("TASK DONE", src, rel)

    def test_notice_and_steer_text_do_not_mention_a_marker(self):
        for rel in ("CLIENT/logic/react_loop/notices.py", "CLIENT/logic/repeat_guard.py",
                    "CLIENT/logic/user_intent.py"):
            src = (REPO / rel).read_text(encoding="utf-8")
            self.assertNotIn("TASK DONE", src, rel)

    def test_voice_stream_gate_uses_the_lang_frame(self):
        # The transport strips the [LANG:xx] header and sends a `lang` frame; the voice
        # stream opens on that frame (final answer started), never on a text regex.
        ws_src = (REPO / "CLIENT" / "static" / "ui" / "websocket.js").read_text(encoding="utf-8")
        self.assertIn("data.type === 'lang'", ws_src)
        src = (REPO / "CLIENT" / "static" / "ui" / "voice-ui.js").read_text(encoding="utf-8")
        self.assertIn("function onStreamLang(convId, lang)", src)
        gate = src[src.index("function onStreamChunk"):src.index("function onStreamReset")]
        self.assertIn("if (isAgentic) return;", gate)
        self.assertNotIn("TASK DONE", gate)
        self.assertNotIn("[LANG:", gate)

    def test_dead_thinking_limit_constant_is_removed(self):
        with client_import_root():
            import client_config
            self.assertFalse(hasattr(client_config, "AGENTIC_MAX_THINKING_ITERATIONS"))
            import client_config.config as cfg
            self.assertFalse(hasattr(cfg, "AGENTIC_MAX_THINKING_ITERATIONS"))


if __name__ == "__main__":
    unittest.main()
