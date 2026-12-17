"""Frontend static check wrapper for CLIENT/static/ui.

The checker itself is JavaScript (tests/js/lint.js: compile every browser-bundle file the way
the browser would, then flag `debugger` statements), so this wrapper keeps it inside the
project suite - `python -m unittest` / pytest picks it up and fails when a finding appears.
Node missing -> skip, not fail (a backend-only machine still passes).
"""
import shutil
import subprocess
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
LINTER = PROJECT_ROOT / 'tests' / 'js' / 'lint.js'


class FrontendLintTests(unittest.TestCase):
    def test_browser_bundle_is_clean(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node is not installed')
        proc = subprocess.run(
            [node, str(LINTER)],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(proc.returncode, 0, '\n' + proc.stdout + proc.stderr)
        self.assertIn('file(s) checked', proc.stdout)


if __name__ == '__main__':
    unittest.main()
