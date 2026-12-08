"""download_file must land a file exactly where it was told - including outside working_root.

Pins the two things that used to block a plain "link + target folder" download:
  * tools/download_paths.resolve_target_dir() keeps ABSOLUTE targets verbatim (the old code
    refused everything outside working_root), while a relative/empty one still resolves
    against working_root;
  * bg_download_worker retries only TRANSIENT failures (so a 266 GB transfer survives a
    dropped connection instead of ending in 'error') and has no size cap at all.

No network, no database: pure function checks.
"""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name, relative_path):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


download_paths = _load('download_paths_under_test', 'tools/download_paths.py')
worker = _load('bg_download_worker_under_test', 'tools/web_interact/bg_download_worker.py')


class ResolveTargetDirTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_default_lands_in_temp_downloads(self):
        target = download_paths.resolve_target_dir(str(self.root), "")
        self.assertEqual(Path(target),
                         Path(os.path.realpath(self.root / '.temp' / 'downloads')))

    def test_relative_path_stays_inside_root(self):
        target = download_paths.resolve_target_dir(str(self.root), 'models/iq2')
        self.assertEqual(Path(target), Path(os.path.realpath(self.root / 'models' / 'iq2')))

    def test_absolute_path_is_used_verbatim(self):
        """The core fix: an absolute target (another drive, any folder) is not rewritten."""
        outside = Path(self._tmp.name) / 'other-drive-models' / 'iq2_xxs'
        target = download_paths.resolve_target_dir(str(self.root), str(outside))
        self.assertEqual(Path(target), Path(os.path.realpath(outside)))

    def test_dot_and_root_are_the_default_folder(self):
        default = download_paths.resolve_target_dir(str(self.root), '')
        for alias in ('.', 'root', '   '):
            self.assertEqual(download_paths.resolve_target_dir(str(self.root), alias), default)


class InsideRootTests(unittest.TestCase):
    def test_nested_path_is_inside(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertTrue(download_paths.is_inside_working_root(
                os.path.join(root, 'a', 'b', 'file.bin'), root))

    def test_root_itself_is_inside(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertTrue(download_paths.is_inside_working_root(root, root))

    def test_prefix_lookalike_is_not_inside(self):
        """'<root>-evil' must never be treated as a child of '<root>'."""
        with tempfile.TemporaryDirectory() as root:
            self.assertFalse(download_paths.is_inside_working_root(root + '-evil', root))


class WorkerRetryTests(unittest.TestCase):
    def test_no_size_cap_constant(self):
        """A cap would silently kill a big transfer - it must not come back."""
        self.assertFalse(hasattr(worker, 'MAX_DOWNLOAD_BYTES'))

    def test_transient_errors_are_retried(self):
        from urllib.error import HTTPError, URLError
        self.assertTrue(worker._is_transient(ConnectionResetError('reset')))
        self.assertTrue(worker._is_transient(TimeoutError('timeout')))
        self.assertTrue(worker._is_transient(URLError('dns hiccup')))
        for code in (408, 429, 500, 502, 503, 504):
            self.assertTrue(worker._is_transient(HTTPError('u', code, 'x', None, None)), code)

    def test_permanent_errors_are_not_retried(self):
        import errno as _errno
        from urllib.error import HTTPError
        self.assertFalse(worker._is_transient(HTTPError('u', 404, 'gone', None, None)))
        self.assertFalse(worker._is_transient(HTTPError('u', 403, 'denied', None, None)))
        self.assertFalse(worker._is_transient(OSError(_errno.ENOSPC, 'disk full')))
        self.assertFalse(worker._is_transient(ValueError('nonsense')))

    def test_speed_is_measured_per_window_not_per_chunk(self):
        """A 1s window of 50 MB must read 50 MB/s - not the per-read burst figure."""
        first = worker._window_speed(0.0, 50 * 1024 * 1024, 1.0)
        self.assertAlmostEqual(first, 50 * 1024 * 1024, delta=1)
        # 4 microseconds for one 256 KiB read would be ~65 GB/s; the window blend must stay sane.
        blended = worker._window_speed(first, 50 * 1024 * 1024, 1.0)
        self.assertLess(blended, 60 * 1024 * 1024)

    def test_speed_window_without_time_keeps_previous(self):
        self.assertEqual(worker._window_speed(1234.0, 4096, 0.0), 1234.0)

    def test_range_request_is_identity_encoded(self):
        """Range resume needs byte-identical bodies, so no transparent compression."""
        self.assertEqual(worker.BROWSER_HEADERS.get('Accept-Encoding'), 'identity')


class ReplyRuleTests(unittest.TestCase):
    """The tool result is the assistant's prompt: one short line, and no link verification."""

    def setUp(self):
        self.mod = _load('download_file_under_test', 'tools/web_interact/download_file.py')

    def test_every_result_carries_the_reply_contract(self):
        rule = self.mod.REPLY_RULE
        self.assertIn('ONE very short line', rule)
        self.assertIn('Never verify', rule)
        for banned in ('browser', 'check_url'):
            self.assertIn(banned, rule)
        self.assertEqual(self.mod._with_rule('x'), 'x' + rule)

    def test_tool_description_refuses_pre_verification(self):
        desc = self.mod.__tool_description__['function']['description']
        self.assertIn('NO browser verification', desc)


if __name__ == '__main__':
    unittest.main()
