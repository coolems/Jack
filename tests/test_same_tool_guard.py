"""Tests for the consecutive-same-tool guard (RepeatToolCallGuard.track_same_tool).

The identical-repeat guard only catches byte-identical calls; a reasoning model that
re-searches with DIFFERENT arguments (grep pattern A, B, C, ...) slips past it and can spin
for the whole iteration budget. The same-tool counter nudges that spin to converge instead
of hard-stopping. ``repeat_guard.py`` is dependency-free, so it is loaded directly from its
source (the ``logic`` package __init__ pulls the heavy CLIENT graph and cannot be imported
wholesale in the test sandbox).
"""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "repeat_guard_under_test", ROOT / "CLIENT" / "logic" / "repeat_guard.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
RepeatToolCallGuard = _mod.RepeatToolCallGuard


def _guard(limit: int = 6) -> RepeatToolCallGuard:
    return RepeatToolCallGuard(window=3, same_tool_limit=limit)


class SameToolGuardTests(unittest.TestCase):
    def test_below_threshold_returns_none(self):
        g = _guard()
        for _ in range(5):
            self.assertIsNone(g.track_same_tool("grep"))

    def test_fires_at_threshold_with_notice(self):
        g = _guard(limit=6)
        for _ in range(5):
            g.track_same_tool("grep")
        notice = g.track_same_tool("grep")
        self.assertIsNotNone(notice)
        self.assertIn("[SYSTEM NOTICE]", notice)
        self.assertIn("grep", notice)
        self.assertIn("6 times in a row", notice)
        self.assertIn("final answer without calling a tool", notice)

    def test_different_tool_resets_run(self):
        g = _guard(limit=6)
        for _ in range(5):
            g.track_same_tool("grep")
        g.track_same_tool("read_file")  # resets
        for _ in range(4):
            self.assertIsNone(g.track_same_tool("grep"))  # back to 1..5

    def test_fire_resets_run(self):
        g = _guard(limit=3)
        for _ in range(2):
            g.track_same_tool("grep")
        self.assertIsNotNone(g.track_same_tool("grep"))  # fires at 3
        self.assertIsNone(g.track_same_tool("grep"))      # run was reset
        self.assertIsNone(g.track_same_tool("grep"))

    def test_empty_name_is_ignored(self):
        g = _guard(limit=3)
        for _ in range(10):
            self.assertIsNone(g.track_same_tool(""))


class IdenticalRepeatGuardTests(unittest.TestCase):
    """The identical-only guard must keep working alongside the new same-tool counter."""

    def test_identical_repeat_still_detected(self):
        g = _guard()
        for _ in range(3):
            g.record("grep", {"pattern": "TODO"}, "no matches")
        self.assertTrue(g.is_repeat("grep", {"pattern": "TODO"}))
        self.assertFalse(g.is_repeat("grep", {"pattern": "FIXME"}))


if __name__ == "__main__":
    unittest.main()
