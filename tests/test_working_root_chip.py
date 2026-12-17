"""Regression checks for the working-root chip (CLIENT/static/ui/files/working-root-chip.js).

The chip is JavaScript, so the fixture lives in tests/js/working-root-chip.test.js and runs on
node. This wrapper keeps it inside the project suite: `python -m unittest` / pytest picks it up
and fails when a fixture fails. Node missing -> skip, not fail (a backend-only machine still passes).
"""
import shutil
import subprocess
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HARNESS = PROJECT_ROOT / 'tests' / 'js' / 'working-root-chip.test.js'


class WorkingRootChipTests(unittest.TestCase):
    def test_chip_fixtures(self):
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


class WorkingRootHoverHintTests(unittest.TestCase):
    """The chip's hover hint is a yellow CSS bubble (data-wr-tip), not the native title."""

    def test_hover_hint_is_a_yellow_bubble(self):
        css = (PROJECT_ROOT / 'CLIENT' / 'static' / 'ui' / 'css' / '01-base-layout.css').read_text(encoding='utf-8')
        marker = '.working-root-chip[data-wr-tip]:hover::after {'
        self.assertIn(marker, css)
        rule = css[css.index(marker) + len(marker):]
        rule = rule[:rule.index('}')]
        for decl in ('content: attr(data-wr-tip);', 'position: absolute;', 'color: #facc15;', 'pointer-events: none;'):
            self.assertIn(decl, rule)
        self.assertIn('.working-root-chip.editing[data-wr-tip]:hover::after { display: none; }', css)

    def test_hint_rides_on_data_attribute_not_title(self):
        js = (PROJECT_ROOT / 'CLIENT' / 'static' / 'ui' / 'files' / 'working-root-chip.js').read_text(encoding='utf-8')
        self.assertIn('chip.dataset.wrTip = tip;', js)
        self.assertNotIn('label.title = tip', js)
        html = (PROJECT_ROOT / 'CLIENT' / 'static' / 'main_page' / '03-sidebar-input-bar.html').read_text(encoding='utf-8')
        self.assertIn('data-wr-tip="Here you can change your Workspace working_root :', html)
        self.assertNotIn('title="Working folder - click to change"', html)


if __name__ == '__main__':
    unittest.main()
