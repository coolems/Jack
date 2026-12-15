"""Task 7 (M1): ONE source of truth for prompt token accounting.

Before: the budget chain ran ``refresh_exact_token_cache`` every iteration - one sequential
``provider.tokenize()`` round-trip per message >= 2000 chars (the whole reloaded history on
every new turn), mixed with a chars/4 estimate and a server-reported prompt_tokens anchor.

Now: the server anchor is the only absolute truth (prompt_tokens after every provider call;
ONE whole-prompt tokenize call seeds it at the start of a turn), the local chars/4
estimator tracks deltas and trim weights, and the schema cost is memoized per
(model, schema) instead of being re-tokenized every turn.
"""

import asyncio
import inspect
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace

from _client_imports import client_import_root

with client_import_root():
    import logic.react_loop.tools_control as tools_control
    from logic.react_loop.budget import TokenBudget
    from logic.react_loop.state import LoopState
    from utils.history_manager import estimate_message_tokens
    from utils.history_trimmer import get_token_count
    from utils.token_counter import calibrate_prompt_tokens

REPO = Path(__file__).resolve().parents[1]
CLIENT = REPO / "CLIENT"
LOG = logging.getLogger("test.token_accounting")


class FakeProvider:
    """Tokenizer stand-in that records every call (text + model)."""

    def __init__(self, count=777):
        self.calls = []
        self.count = count

    async def tokenize(self, text, model=None):
        self.calls.append((text, model))
        return self.count


class CalibrationTests(unittest.TestCase):
    def test_one_call_covers_the_whole_prompt(self):
        msgs = [
            {"role": "system", "content": "S" * 100},
            {"role": "assistant", "content": None,
             "tool_calls": [{"id": "1", "type": "function",
                             "function": {"name": "read_file", "arguments": "{\"path\": \"x.py\"}"}}]},
            {"role": "user", "content": "hello world"},
        ]
        prov = FakeProvider(1234)
        n = asyncio.run(calibrate_prompt_tokens(prov, msgs, model="m1"))
        self.assertEqual(n, 1234)
        self.assertEqual(len(prov.calls), 1, "one tokenize round-trip for the whole prompt")
        text, model = prov.calls[0]
        self.assertEqual(model, "m1")
        self.assertIn("S" * 100, text)
        self.assertIn("read_file", text)
        self.assertIn("hello world", text)

    def test_image_parts_are_not_part_of_the_tokenized_text(self):
        msgs = [{"role": "user", "content": [
            {"type": "text", "text": "caption"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
        ]}]
        prov = FakeProvider(10)
        asyncio.run(calibrate_prompt_tokens(prov, msgs))
        self.assertEqual(len(prov.calls), 1)
        self.assertIn("caption", prov.calls[0][0])
        self.assertNotIn("QUJD", prov.calls[0][0])

    def test_empty_prompt_is_zero_without_a_call(self):
        prov = FakeProvider(5)
        self.assertEqual(asyncio.run(calibrate_prompt_tokens(prov, [])), 0)
        self.assertEqual(prov.calls, [])

    def test_unavailable_tokenizer_returns_none(self):
        class NoTok:
            pass

        class Raises:
            async def tokenize(self, text, model=None):
                raise ConnectionError("down")

        class NullTok:
            async def tokenize(self, text, model=None):
                return None

        msgs = [{"role": "user", "content": "hi"}]
        self.assertIsNone(asyncio.run(calibrate_prompt_tokens(NoTok(), msgs)))
        self.assertIsNone(asyncio.run(calibrate_prompt_tokens(Raises(), msgs)))
        self.assertIsNone(asyncio.run(calibrate_prompt_tokens(NullTok(), msgs)))
        self.assertIsNone(asyncio.run(calibrate_prompt_tokens(None, msgs)))


class BudgetAnchorTests(unittest.TestCase):
    def _budget(self):
        return TokenBudget(LOG, lambda: 100000, lambda: 200000)

    def _config(self, provider):
        return SimpleNamespace(provider=provider, model="m1", websocket=None, ollama_tools=[])

    def test_seed_once_then_zero_tokenize_calls(self):
        prov = FakeProvider(777)
        cfg = self._config(prov)
        state = LoopState()
        messages = [{"role": "system", "content": "a" * 4000}, {"role": "user", "content": "hi"}]
        local = get_token_count(messages)

        messages = asyncio.run(self._budget().apply(state, messages, cfg, 0))

        self.assertEqual(len(prov.calls), 1, "seed = ONE tokenize round-trip")
        self.assertTrue(state.anchor_set)
        self.assertEqual(state.anchor_overhead, 777 - local)
        self.assertEqual(state.current_tokens, 777 + state.est_tools_tokens)

        # Next iteration: the list grew by one message; the anchor carries the delta and
        # NO tokenize call is made (not for the new message, not for anything).
        messages.append({"role": "assistant", "content": "b" * 800})
        messages = asyncio.run(self._budget().apply(state, messages, cfg, 1))
        self.assertEqual(len(prov.calls), 1)
        self.assertEqual(
            state.current_tokens,
            get_token_count(messages) + state.est_tools_tokens + state.anchor_overhead,
        )

    def test_unavailable_tokenizer_is_not_reasked_every_iteration(self):
        class NullTok:
            def __init__(self):
                self.calls = 0

            async def tokenize(self, text, model=None):
                self.calls += 1
                return None

        prov = NullTok()
        cfg = self._config(prov)
        budget = self._budget()
        state = LoopState()
        messages = [{"role": "system", "content": "a" * 4000}, {"role": "user", "content": "hi"}]
        for it in range(3):
            messages = asyncio.run(budget.apply(state, messages, cfg, it))
            if it < 2:
                messages.append({"role": "assistant", "content": f"step {it}"})
        self.assertEqual(prov.calls, 1, "one calibration attempt per run, not one per iteration")
        self.assertFalse(state.anchor_set)
        self.assertEqual(state.anchor_overhead, 0)
        self.assertEqual(state.current_tokens, get_token_count(messages) + state.est_tools_tokens)


class SingleEstimatorTests(unittest.TestCase):
    def test_estimate_message_tokens_ignores_the_retired_exact_cache(self):
        msg = {"role": "user", "content": "x" * 400, "_exact_tokens": 5}
        self.assertEqual(estimate_message_tokens(msg), 3 + round(400 / 4))

    def test_estimate_message_tokens_source_has_no_exact_cache_branch(self):
        src = inspect.getsource(estimate_message_tokens)
        self.assertNotIn("_exact_tokens", src)


class SchemaCostMemoTests(unittest.TestCase):
    def setUp(self):
        tools_control._SCHEMA_COST_CACHE.clear()

    def tearDown(self):
        tools_control._SCHEMA_COST_CACHE.clear()

    def test_memoized_per_model_and_schema(self):
        prov = FakeProvider(250)
        tools = [{"type": "function", "function": {"name": "read_file", "parameters": {}}}]
        cfg = SimpleNamespace(provider=prov, model="model-a")
        a1 = asyncio.run(tools_control._schema_token_cost(cfg, tools))
        a2 = asyncio.run(tools_control._schema_token_cost(cfg, tools))
        self.assertEqual((a1, a2), (250, 250))
        self.assertEqual(len(prov.calls), 1, "same model + schema = memo hit, no round-trip")

        cfg.model = "model-b"
        asyncio.run(tools_control._schema_token_cost(cfg, tools))
        self.assertEqual(len(prov.calls), 2, "another model has another tokenizer")

        other = [{"type": "function", "function": {"name": "grep", "parameters": {}}}]
        asyncio.run(tools_control._schema_token_cost(cfg, other))
        self.assertEqual(len(prov.calls), 3, "another schema is another cost")

    def test_memo_is_bounded(self):
        prov = FakeProvider(10)
        cfg = SimpleNamespace(provider=prov, model="m")
        for i in range(tools_control._SCHEMA_COST_CACHE_MAX + 5):
            tools = [{"type": "function", "function": {"name": f"t{i}", "parameters": {}}}]
            asyncio.run(tools_control._schema_token_cost(cfg, tools))
        self.assertLessEqual(len(tools_control._SCHEMA_COST_CACHE), tools_control._SCHEMA_COST_CACHE_MAX)


class WiringTests(unittest.TestCase):
    def test_budget_uses_the_calibration_not_per_message_counting(self):
        src = (CLIENT / "logic" / "react_loop" / "budget.py").read_text(encoding="utf-8")
        self.assertIn("calibrate_prompt_tokens(", src)
        self.assertNotIn("refresh_exact_token_cache", src)

    def test_loop_no_longer_imports_per_message_counting(self):
        src = (CLIENT / "logic" / "react_loop" / "loop.py").read_text(encoding="utf-8")
        self.assertNotIn("refresh_exact_token_cache", src)

    def test_token_counter_has_no_per_message_counter(self):
        src = (CLIENT / "utils" / "token_counter.py").read_text(encoding="utf-8")
        for gone in ("def exact_message_tokens", "def refresh_exact_token_cache",
                     "def _needs_exact_count", "EXACT_COUNT_MIN_CHARS"):
            self.assertNotIn(gone, src)


if __name__ == "__main__":
    unittest.main()
