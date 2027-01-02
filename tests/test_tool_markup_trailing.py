"""Regression: prose followed by a complete tool-call markup block must execute.

Turn 15 (2027-01-02) ended with the raw ``<tool_call>`` block saved as the final
answer: the model narrated first and only then emitted the XML call. The detector
looked only at the start of the reply, so the block became final text and the
``edit_file`` call never ran. These tests pin the parser and the real loop path.
"""

import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from _client_imports import client_import_root

REPO = Path(__file__).resolve().parents[1]

_ARGS = {
    "filename": "ZZZ_STRATA_MUSE-GLIMMER-1.5-Q6_K_XL.bat",
    "path": "providers/strata",
    "old_string": 'set "ARGS=launch --vision off --port 8081"',
    "new_string": 'set "ARGS=launch --vision gpu --port 8081"',
}
_TURN15_REPLY = (
    "Found it - the projector is already in the model folder, and the starter "
    "already knows about it. The only blocker is that the starter explicitly turns "
    "vision off. Flipping that now:"
    "<tool_call>\n<function=edit_file>\n<arguments>"
    + json.dumps(_ARGS)
    + "</arguments>\n</function>\n</tool_call>"
)


def _stats(**kw):
    base = dict(prompt_tokens=123, generated_tokens=45, truncated=False,
                discarded_tool_calls=False, context_window=0, calculated_speed=0,
                tokens_remaining=0, reasoning_content="")
    base.update(kw)
    return SimpleNamespace(**base)


def _edit_def():
    return {"type": "function", "function": {
        "name": "edit_file",
        "description": "edit a file",
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {"type": "string"},
                "path": {"type": "string"},
                "old_string": {"type": "string"},
                "new_string": {"type": "string"},
            },
        },
    }}


class _FakeExecutor:
    def __init__(self):
        self.calls = []

    async def execute(self, **kwargs):
        self.calls.append(kwargs)
        return "file contents"


class TrailingMarkupParserTests(unittest.TestCase):
    def test_prose_then_arguments_json_is_detected_and_parsed(self):
        with client_import_root():
            from logic.tool_markup import (
                looks_like_tool_markup,
                parse_trailing_markup_tool_calls,
            )
            self.assertTrue(looks_like_tool_markup(_TURN15_REPLY))
            calls = parse_trailing_markup_tool_calls(_TURN15_REPLY)
            self.assertEqual(len(calls), 1)
            func = calls[0]["function"]
            self.assertEqual(func["name"], "edit_file")
            self.assertEqual(json.loads(func["arguments"]), _ARGS)

    def test_inline_mention_and_incomplete_markup_are_not_executed(self):
        with client_import_root():
            from logic.tool_markup import (
                looks_like_tool_markup,
                parse_trailing_markup_tool_calls,
            )
            inline = "Use <tool_call> in the protocol when you need a tool."
            self.assertFalse(looks_like_tool_markup(inline))
            trailing_prose = (
                "Example <tool_call><function=edit_file><arguments>{}</arguments>"
                "</function></tool_call> then more prose."
            )
            self.assertFalse(looks_like_tool_markup(trailing_prose))
            self.assertEqual(parse_trailing_markup_tool_calls(trailing_prose), [])

            truncated = 'Working...<tool_call>\n<function=edit_file>\n<arguments>{"filename": "a"'
            self.assertTrue(looks_like_tool_markup(truncated))
            self.assertEqual(parse_trailing_markup_tool_calls(truncated), [])


class TrailingMarkupLoopTests(unittest.TestCase):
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
                                      conversation_id="conv-markup",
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

    def test_prose_plus_tool_markup_executes_the_tool_not_a_final_answer(self):
        replies = [_TURN15_REPLY, "Done: starter updated to vision gpu."]
        calls = []

        async def provider(config, messages, enable_thinking_override=None):
            calls.append([dict(m) for m in messages])
            return replies[len(calls) - 1], _stats()

        outcome, executor = self._run(provider, tools=[_edit_def()])
        self.assertEqual(outcome.stop_reason, "done")
        self.assertEqual(outcome.final_response, "Done: starter updated to vision gpu.")
        self.assertEqual(outcome.iterations, 1)
        self.assertEqual(outcome.usage.provider_calls, 2)
        self.assertEqual(len(executor.calls), 1)
        self.assertEqual(executor.calls[0]["tool_name"], "edit_file")
        self.assertEqual(executor.calls[0]["tool_args"], _ARGS)

    def test_malformed_trailing_markup_is_retried_and_never_becomes_final_text(self):
        malformed = (
            "Trying:<tool_call>\n<function=edit_file>\n<arguments>{not json}"
            "</arguments>\n</function>\n</tool_call>"
        )
        replies = [malformed, "Corrected answer with no tool call."]
        calls = []

        async def provider(config, messages, enable_thinking_override=None):
            calls.append([dict(m) for m in messages])
            return replies[len(calls) - 1], _stats()

        outcome, executor = self._run(provider, tools=[_edit_def()])
        self.assertEqual(outcome.stop_reason, "done")
        self.assertEqual(outcome.final_response, "Corrected answer with no tool call.")
        self.assertNotIn("<tool_call>", outcome.final_response)
        self.assertEqual(executor.calls, [])
        self.assertEqual(len(calls), 2)
        self.assertTrue(any(
            "[SYSTEM NOTICE]" in str(m.get("content", ""))
            and "tool call was invalid" in str(m.get("content", ""))
            for m in calls[1]
        ))


if __name__ == "__main__":
    unittest.main()
