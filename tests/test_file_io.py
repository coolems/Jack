"""Regression checks for lossless text reads (read_text_file sanitize contract).

The preview Edit button and the compare view's Save both POST the content they
received back to disk. If the read that fed them stripped control characters
(form feeds, ESC, ...), saving would permanently drop them from the file.
read_text_file() therefore defaults to lossless output; display/prompt
consumers opt in with sanitize=True.
"""
import importlib.util
import tempfile
import unittest
from pathlib import Path

CLIENT_ROOT = Path(__file__).resolve().parents[1] / 'CLIENT'

spec = importlib.util.spec_from_file_location(
    'file_io_under_test', CLIENT_ROOT / 'app' / 'utils' / 'common' / 'file_io.py')
file_io = importlib.util.module_from_spec(spec)
spec.loader.exec_module(file_io)

# A file whose content mixes legitimate control chars with normal text.
# NOTE: \r is deliberately NOT in the sample - read_text_file opens in text mode,
# so universal newlines translate \r\n -> \n on read (pre-existing behavior, out of
# scope for this fix). The control chars under test are \x0c and \x1b.
SAMPLE = "line1\x0cpage\x1besc\nline2\ttab\nline3"


class ReadTextFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / 'sample.txt'
        self.path.write_text(SAMPLE, encoding='utf-8')
        self.addCleanup(self._tmp.cleanup)

    def test_default_read_is_lossless(self):
        self.assertEqual(file_io.read_text_file(str(self.path)), SAMPLE)

    def test_sanitize_read_drops_control_chars(self):
        sanitized = file_io.read_text_file(str(self.path), sanitize=True)
        # \x0c (form feed) and \x1b (ESC) dropped; \n \t kept.
        self.assertEqual(sanitized, "line1pageesc\nline2\ttab\nline3")
        self.assertNotIn('\x0c', sanitized)
        self.assertNotIn('\x1b', sanitized)
        self.assertIn('\n', sanitized)
        self.assertIn('\t', sanitized)

    def test_save_roundtrip_preserves_control_chars(self):
        # The exact loss path the fix targets: read -> client sends back -> file rewritten.
        content = file_io.read_text_file(str(self.path))
        self.path.write_text(content, encoding='utf-8', newline='')
        self.assertEqual(self.path.read_text(encoding='utf-8'), SAMPLE)

    def test_sanitize_helper_keeps_newline_tab_cr(self):
        self.assertEqual(file_io._sanitize_for_display("a\x00b\x0cc\nd\te\rf"), "abc\nd\te\rf")


if __name__ == '__main__':
    unittest.main()