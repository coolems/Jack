"""Regression wrapper for tests/js/cycle-block-settle.test.js.

A vision refusal (and any final answer that never streamed) settles the turn block with
no speech text - CycleBlock.settle() must still paint the final text into the AI strip.
Node missing -> skip, not fail (a backend-only machine still passes).
"""
import shutil
import subprocess
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HARNESS = PROJECT_ROOT / 'tests' / 'js' / 'cycle-block-settle.test.js'


class CycleBlockSettleTests(unittest.TestCase):
    def test_unstreamed_final_answer_is_painted(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node is not installed')
        proc = subprocess.run(
            [node, str(HARNESS)],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(proc.returncode, 0, '\n' + proc.stdout + proc.stderr)
        self.assertIn('checks', proc.stdout)


if __name__ == '__main__':
    unittest.main()
