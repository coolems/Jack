"""Task 6 (H3): one tool result may put at most AGENTIC_TOOL_RESULT_MAX_CHARS into history.

Before this the ReAct loop appended whatever a tool returned. Now ``ToolExecutor.execute``
calls ``cap_tool_result`` right after the base64 sanitizer: a short result is untouched, a
long one keeps its head and tail with an explicit CUT note, and its full text is spilled to
``<working_root>/.temp/spill/tool_result_*.txt`` so the AI can page through it.
"""

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from _client_imports import client_import_root

with client_import_root():
    import tools as _client_tools  # noqa: F401  (real CLIENT 'tools' package on sys.path)
    import logic.tool_result_cap as cap_mod
    from logic.tool_result_cap import SPILL_PREFIX, cap_tool_result

REPO = Path(__file__).resolve().parents[1]
LIMIT = cap_mod.AGENTIC_TOOL_RESULT_MAX_CHARS
TAIL = cap_mod.AGENTIC_TOOL_RESULT_TAIL_CHARS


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


def _spill_dir(root: str) -> Path:
    return Path(root) / ".temp" / "spill"


class CapUnitTests(unittest.TestCase):
    def test_short_result_is_returned_unchanged(self):
        with _TempRoot() as tmp:
            text = "a" * LIMIT  # exactly at the limit -> untouched
            out = cap_tool_result("read_file", text)
            self.assertIs(out, text)
            self.assertFalse(_spill_dir(tmp.root).exists())

    def test_long_result_keeps_head_tail_note_and_spills_full_text(self):
        with _TempRoot() as tmp:
            text = "HEAD-MARKER " + ("x" * 60000) + " END-MARKER"
            out = cap_tool_result("grep", text)

            self.assertLessEqual(len(out), LIMIT)
            self.assertTrue(out.startswith("HEAD-MARKER "))
            self.assertTrue(out.endswith(" END-MARKER"))
            self.assertEqual(out[-TAIL:], text[-TAIL:])
            self.assertIn("[... TOOL RESULT CUT:", out)
            self.assertIn(f"{len(text):,} chars", out)
            self.assertIn(f"{LIMIT:,}-char limit", out)

            spill_rel = out.split("Full result saved to ", 1)[1].split(" (", 1)[0]
            self.assertTrue(spill_rel.startswith(".temp/spill/" + SPILL_PREFIX))
            spill_file = Path(tmp.root) / spill_rel
            self.assertTrue(spill_file.is_file())
            self.assertEqual(spill_file.read_text(encoding="utf-8"), text)

    def test_cut_length_never_exceeds_the_limit(self):
        for limit in (200, 1000, LIMIT):
            for tail in (0, 50, 100000):
                with _TempRoot():
                    out = cap_tool_result("python_exec", "y" * 90000, max_chars=limit, tail_chars=tail)
                    self.assertLessEqual(len(out), limit, (limit, tail))

    def test_error_prefix_survives_at_the_head(self):
        with _TempRoot():
            out = cap_tool_result("grep", "Error: boom\n" + "z" * 50000)
            self.assertTrue(out.startswith("Error: boom\n"))

    def test_spill_failure_still_cuts_and_says_rerun(self):
        with mock.patch.object(cap_mod, "_spill_full_result", return_value=""):
            text = "A" * 50000
            out = cap_tool_result("python_exec", text)
        self.assertLessEqual(len(out), LIMIT)
        self.assertIn("[... TOOL RESULT CUT:", out)
        self.assertIn("Re-run the tool with narrower arguments", out)
        self.assertNotIn("Full result saved to", out)

    def test_spill_ring_prunes_only_its_own_files(self):
        with _TempRoot() as tmp:
            sdir = _spill_dir(tmp.root)
            sdir.mkdir(parents=True, exist_ok=True)
            foreign = sdir / "grep_20261215_000000.txt"
            foreign.write_text("other producer", encoding="utf-8")

            with mock.patch.object(cap_mod, "AGENTIC_TOOL_RESULT_SPILL_KEEP", 2):
                for i in range(3):
                    cap_tool_result("python_exec", f"run {i} " + "q" * 50000)
                    for j, name in enumerate(sorted(p.name for p in sdir.glob(SPILL_PREFIX + "*.txt"))):
                        os.utime(sdir / name, (1_000_000 + j, 1_000_000 + j))

            kept = sorted(p.name for p in sdir.glob(SPILL_PREFIX + "*.txt"))
            self.assertEqual(len(kept), 2)
            self.assertTrue(foreign.is_file(), "another producer's spill file must never be pruned")


class ToolExecutorWiringTests(unittest.TestCase):
    def test_executor_returns_the_capped_result(self):
        with client_import_root(), _TempRoot() as tmp:
            from logic.tool_executor import ToolExecutor

            class FakeOrch:
                def execute_tool(self, tool_name, tool_args, **kwargs):
                    return "BIG-START:" + ("v" * 80000) + ":BIG-END"

            class FakeWS:
                def __init__(self):
                    self.frames = []

                async def send_text(self, text):
                    self.frames.append(text)

            ws = FakeWS()
            ex = ToolExecutor(orchestrator=FakeOrch())
            import asyncio
            out = asyncio.run(ex.execute("list_files", {"path": ""}, [], ws))

            self.assertLessEqual(len(out), LIMIT)
            self.assertTrue(out.startswith("BIG-START:"))
            self.assertTrue(out.endswith(":BIG-END"))
            self.assertIn("[... TOOL RESULT CUT:", out)
            spill = list(_spill_dir(tmp.root).glob(SPILL_PREFIX + "*.txt"))
            self.assertEqual(len(spill), 1)
            self.assertEqual(len(spill[0].read_text(encoding="utf-8")), 80018)

    def test_cap_runs_after_sanitize_and_before_the_error_marker_checks(self):
        src = (REPO / "CLIENT" / "logic" / "tool_executor.py").read_text(encoding="utf-8")
        i_sanitize = src.index("result_str = sanitize_base64_in_string(result_str)")
        i_cap = src.index("result_str = cap_tool_result(tool_name, result_str)")
        i_abort_check = src.index("result_str.startswith(PYEXEC_ABORT_RESULT_PREFIX)")
        self.assertLess(i_sanitize, i_cap)
        self.assertLess(i_cap, i_abort_check)


if __name__ == "__main__":
    unittest.main()
