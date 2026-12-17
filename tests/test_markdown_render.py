"""Regression checks for the chat markdown renderer (CLIENT/static/ui/markdown-*.js).

The renderer is JavaScript, so the fixtures live in tests/js/markdown.test.js and run on node.
This wrapper keeps them inside the project suite: `python -m unittest` / pytest picks it up and
fails when a fixture fails. Node missing -> skip, not fail (a backend-only machine still passes).
"""
import shutil
import subprocess
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HARNESS = PROJECT_ROOT / 'tests' / 'js' / 'markdown.test.js'


class MarkdownRenderTests(unittest.TestCase):
    def test_renderer_fixtures(self):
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
