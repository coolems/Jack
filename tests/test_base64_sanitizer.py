"""Task 14 (L2): ONE canonical base64 sanitizer for tool results and history.

Before: ``history_manager._sanitize_base64_in_string`` and
``tool_executor._sanitize_image_result`` implemented the same regex + quote scan twice
(and disagreed on how the reference filename was picked). Now
``CLIENT/utils/base64_sanitizer.py::sanitize_base64_in_string`` is the only implementation;
history loading, the token estimate, the prompt text and tool-executor results all call it.
"""

import asyncio
import inspect
import sys
import tempfile
import types
import unittest
from pathlib import Path

from _client_imports import client_import_root

with client_import_root():
    from utils.base64_sanitizer import (
        BASE64_THRESHOLD,
        sanitize_base64_in_string,
    )

REPO = Path(__file__).resolve().parents[1]
CLIENT = REPO / "CLIENT"


class _TempRoot:
    """Publish a temp directory as the tools working root for one test."""

    def __enter__(self):
        self._dir = tempfile.TemporaryDirectory()
        self.root = self._dir.name
        self._fake = types.ModuleType("tools.utils")
        self._fake.get_working_root = lambda: self.root
        self._prev = sys.modules.get("tools.utils")
        sys.modules["tools.utils"] = self._fake
        return self

    def __exit__(self, *exc):
        if self._prev is None:
            sys.modules.pop("tools.utils", None)
        else:
            sys.modules["tools.utils"] = self._prev
        self._dir.cleanup()
        return False


class SanitizerTests(unittest.TestCase):
    def test_json_double_quotes_are_replaced_by_a_reference(self):
        value = "A" * 12000
        text = ('{"image_base64": "' + value + '", "screenshot_path": "C:/tmp/shot.png", '
                '"status": "ok"}')
        out = sanitize_base64_in_string(text)
        self.assertIn('"[image: shot.png (12,000 chars sanitized)]"', out)
        self.assertNotIn("A" * 100, out)
        self.assertTrue(out.endswith('"status": "ok"}'))
        self.assertLess(len(out), len(text))

    def test_python_single_quotes_are_replaced_by_a_reference(self):
        text = str({"image_base64": "B" * 15000, "screenshot_path": r"C:\tmp\pic.png"})
        out = sanitize_base64_in_string(text)
        self.assertIn("'[image: pic.png (15,000 chars sanitized)]'", out)
        self.assertNotIn("B" * 100, out)

    def test_threshold_boundary_and_identity_for_small_text(self):
        below = "'image_base64': '" + "C" * (BASE64_THRESHOLD - 1) + "'"
        self.assertIs(sanitize_base64_in_string(below), below)
        plain = "just some text mentioning base64 but no field"
        self.assertIs(sanitize_base64_in_string(plain), plain)
        self.assertEqual(sanitize_base64_in_string(None), None)
        at = "'image_base64': '" + "C" * BASE64_THRESHOLD + "'"
        self.assertIn(f"[image: image ({BASE64_THRESHOLD:,} chars sanitized)]",
                      sanitize_base64_in_string(at))

    def test_escaped_quote_does_not_end_the_value(self):
        value = "A" * 5000 + "\\'" + "A" * 6000  # 11002 chars incl. the backslash
        text = "'image_base64': '" + value + "' tail"
        out = sanitize_base64_in_string(text)
        self.assertTrue(out.endswith("' tail"), out[-40:])
        self.assertIn("(11,002 chars sanitized)", out)

    def test_escaped_backslash_before_a_quote_is_a_real_closing_quote(self):
        value = "A" * 10000 + "\\\\"
        text = "'image_base64': '" + value + "' tail"
        out = sanitize_base64_in_string(text)
        self.assertTrue(out.endswith("' tail"), out[-40:])
        self.assertIn("(10,002 chars sanitized)", out)

    def test_idempotent(self):
        text = str({"image_base64": "D" * 11000, "screenshot_path": "x/one.png"})
        once = sanitize_base64_in_string(text)
        self.assertEqual(sanitize_base64_in_string(once), once)

    def test_every_large_field_is_replaced_and_filename_prefers_screenshot_path(self):
        text = ("{'path': 'in.png', 'image_base64': '" + "D" * 11000 + "', "
                "'thumb_base64': '" + "E" * 12000 + "', 'screenshot_path': 'out.png'}")
        out = sanitize_base64_in_string(text)
        self.assertEqual(out.count("[image: out.png ("), 2)
        self.assertNotIn("D" * 100, out)
        self.assertNotIn("E" * 100, out)

    def test_no_path_field_uses_generic_image_name(self):
        out = sanitize_base64_in_string("'image_base64': '" + "F" * 10001 + "'")
        self.assertIn("[image: image (10,001 chars sanitized)]", out)


class SingleImplementationTests(unittest.TestCase):
    def test_old_copies_are_gone_and_both_callers_use_the_canonical_module(self):
        executor = (CLIENT / "logic" / "tool_executor.py").read_text(encoding="utf-8")
        history = (CLIENT / "utils" / "history_manager.py").read_text(encoding="utf-8")
        tokens = (CLIENT / "utils" / "token_counter.py").read_text(encoding="utf-8")

        for src in (executor, history, tokens):
            self.assertNotIn("def _sanitize_image_result", src)
            self.assertNotIn("def _sanitize_base64_in_string", src)
            self.assertNotIn(r"\w*base64\w*", src)
            self.assertIn("sanitize_base64_in_string", src)
        self.assertIn("from utils.base64_sanitizer import sanitize_base64_in_string", executor)
        self.assertIn("from utils.base64_sanitizer import sanitize_base64_in_string", history)
        self.assertIn("from utils.base64_sanitizer import sanitize_base64_in_string", tokens)

    def test_canonical_module_is_the_only_base64_regex_owner(self):
        hits = []
        for p in CLIENT.rglob("*.py"):
            if "__pycache__" in p.parts:
                continue
            try:
                src = p.read_text(encoding="utf-8")
            except OSError:
                continue
            if r"\w*base64\w*" in src:
                hits.append(p.relative_to(REPO).as_posix())
        self.assertEqual(hits, ["CLIENT/utils/base64_sanitizer.py"])


class CallerTests(unittest.TestCase):
    def test_history_sanitizer_and_token_estimate_use_the_canonical_rule(self):
        with client_import_root():
            import utils.history_manager as hm
            big = "{" + "'image_base64': '" + "A" * 20000 + "', 'screenshot_path': 's/a.png'}"
            msgs = hm.sanitize_images_in_history([{"role": "user", "content": big}])
            self.assertIn("[image: a.png (20,000 chars sanitized)]", msgs[0]["content"])
            self.assertLess(len(msgs[0]["content"]), 300)
            cost = hm.estimate_message_tokens({"role": "user", "content": big})
            self.assertLess(cost, 200, "a screenshot blob must count as a short reference")

    def test_prompt_text_for_calibration_is_sanitized(self):
        with client_import_root():
            import utils.token_counter as tc
            big = "'image_base64': '" + "A" * 20000 + "'"
            text = tc._message_text({"role": "tool", "content": big})
            self.assertIn("[image: image (20,000 chars sanitized)]", text)
            self.assertLess(len(text), 300)

    def test_tool_executor_result_is_sanitized_end_to_end(self):
        with client_import_root(), _TempRoot():
            import logic.tool_executor as te_mod
            from logic.tool_executor import ToolExecutor

            raw = ("{'status': 'ok', 'screenshot_path': 'C:/t/x/shot.png', "
                   "'image_base64': '" + "B" * 30000 + "'}")

            class FakeOrch:
                def execute_tool(self, tool_name, tool_args, **kwargs):
                    return raw

            class FakeWS:
                def __init__(self):
                    self.frames = []

                async def send_text(self, text):
                    self.frames.append(text)

            ex = ToolExecutor(orchestrator=FakeOrch())
            out = asyncio.run(ex.execute("list_files", {"path": ""}, [], FakeWS()))
            self.assertIn("[image: shot.png (30,000 chars sanitized)]", out)
            self.assertNotIn("B" * 100, out)
            self.assertEqual(te_mod.sanitize_base64_in_string.__module__,
                             "utils.base64_sanitizer")

    def test_canonical_source_has_no_character_loop_over_the_value(self):
        src = inspect.getsource(sanitize_base64_in_string)
        self.assertIn("_find_closing_quote", src)
        self.assertNotIn("while pos <", src)


if __name__ == "__main__":
    unittest.main()
