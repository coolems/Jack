"""Regression checks for /api/download-zip spooling (M1 fix).

The endpoint used to build the whole archive in an io.BytesIO before streaming it,
so peak RAM equalled the full compressed size of everything under `paths`. It now
spools into a system-temp file built off the event loop and streams via FileResponse.

These tests exercise `_build_zip_spool` directly - the module cannot be imported
standalone because its sibling imports pull in the whole CLIENT app package - so the
module source is loaded with those siblings stubbed out (same importlib pattern as
test_file_io.py).
"""
import logging
import os
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

FILES_DIR = Path(__file__).resolve().parents[1] / 'CLIENT' / 'app' / 'routers' / 'files'


def _load_module():
    """Load special_endpoints.py with its non-stdlib siblings stubbed."""
    mw_stub = types.ModuleType('mw_stub')
    mw_stub._safe_relative_path = lambda base, rel: (
        os.path.realpath(os.path.join(base, rel)) if rel else base)
    mw_stub._get_working_root_dir = lambda: ''
    mw_stub.logger = logging.getLogger('stub')

    keys_stub = types.ModuleType('keys_stub')
    keys_stub.is_subprocess_allowed = lambda: (True, '')

    saved = {n: sys.modules.get(n) for n in ('mw_stub', 'keys_stub')}
    sys.modules['mw_stub'] = mw_stub
    sys.modules['keys_stub'] = keys_stub
    try:
        src = (FILES_DIR / 'special_endpoints.py').read_text(encoding='utf-8')
        # Rewire the relative/sibling imports to the stubs above.
        src = src.replace('from .middleware import', 'from mw_stub import')
        src = src.replace('from app.keys import', 'from keys_stub import')
        mod = types.ModuleType('special_endpoints_under_test')
        exec(compile(src, str(FILES_DIR / 'special_endpoints.py'), 'exec'), mod.__dict__)
        return mod
    finally:
        for name, prev in saved.items():
            if prev is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = prev


mod = _load_module()


class BuildZipSpoolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / 'a.txt').write_text('alpha', encoding='utf-8')
        sub = self.root / 'sub'
        sub.mkdir()
        (sub / 'b.txt').write_text('beta', encoding='utf-8')
        self.addCleanup(self._tmp.cleanup)

    def test_files_and_folders_are_archived_with_relpaths(self):
        tmp_zip = mod._build_zip_spool(['a.txt', 'sub'], str(self.root))
        try:
            with zipfile.ZipFile(tmp_zip) as zf:
                # ZIP spec mandates '/' entry separators regardless of host OS.
                self.assertEqual(sorted(zf.namelist()), ['a.txt', 'sub/b.txt'])
                self.assertEqual(zf.read('a.txt'), b'alpha')
        finally:
            os.unlink(tmp_zip)

    def test_missing_paths_are_skipped_not_fatal(self):
        tmp_zip = mod._build_zip_spool(['nope.txt', 'a.txt'], str(self.root))
        try:
            with zipfile.ZipFile(tmp_zip) as zf:
                self.assertEqual(zf.namelist(), ['a.txt'])
        finally:
            os.unlink(tmp_zip)

    def test_spool_lands_in_system_temp_dir(self):
        tmp_zip = mod._build_zip_spool(['a.txt'], str(self.root))
        try:
            self.assertEqual(os.path.dirname(tmp_zip), tempfile.gettempdir())
        finally:
            os.unlink(tmp_zip)

    def test_build_failure_leaves_no_orphan_spool(self):
        # Simulate a failure right after mkstemp: no partial spool may survive.
        orig_zipfile = zipfile.ZipFile

        class BrokenZf:
            def __init__(self, *a, **k):
                raise RuntimeError('boom')

        before = set(os.listdir(tempfile.gettempdir()))
        try:
            zipfile.ZipFile = BrokenZf
            with self.assertRaises(RuntimeError):
                mod._build_zip_spool(['a.txt'], str(self.root))
            self.assertEqual(set(os.listdir(tempfile.gettempdir())), before)
        finally:
            zipfile.ZipFile = orig_zipfile


if __name__ == '__main__':
    unittest.main()