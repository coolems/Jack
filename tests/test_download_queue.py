"""The download queue must never fail a job for waiting its turn.

Pins the two behaviours that replace the old 20s "claim window":
  * job_start_state() returns 'queued' (+ a FIFO position) as a LEGITIMATE result - it
    never reports "no worker claimed the job";
  * _queue_position() counts the running job plus any queued jobs ahead of it, so the
    tool can honestly say "waiting in queue (position N)".

No network, no real worker process: a temp SQLite store (via $COOLEMS_DOWNLOAD_DB) is the
whole fixture.
"""
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name, relative_path):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# Synthetic 'web_interact' package so the relative import in download_jobs_utils
# ('from .download_db import ...') resolves without importing the real tools package
# (which pulls in config / Playwright / etc.).
_pkg = types.ModuleType('web_interact')
_pkg.__path__ = [str(ROOT / 'tools' / 'web_interact')]
sys.modules['web_interact'] = _pkg

download_db = _load('web_interact.download_db', 'tools/web_interact/download_db.py')
download_jobs_utils = _load(
    'web_interact.download_jobs_utils', 'tools/web_interact/download_jobs_utils.py')


class DownloadQueueTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, 'chat_history.db')
        os.environ['COOLEMS_DOWNLOAD_DB'] = self.db_path
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(lambda: os.environ.pop('COOLEMS_DOWNLOAD_DB', None))
        conn = download_db.connect(self.db_path)
        download_db.ensure_schema(conn)
        conn.close()

    def _insert(self, job_id, status, created_at):
        conn = download_db.connect(self.db_path)
        conn.execute(
            "INSERT INTO download_jobs (id, url, filename, dir, status, created_at,"
            " updated_at) VALUES (?, 'https://example.com/x', 'x.bin', '/tmp', ?, ?, ?)",
            (job_id, status, created_at, created_at))
        conn.commit()
        conn.close()

    def test_queue_position_counts_running_and_queued_ahead(self):
        self._insert('run1', 'running', 100.0)
        self._insert('q1', 'queued', 200.0)
        self._insert('q2', 'queued', 300.0)
        self.assertEqual(download_jobs_utils._queue_position('q2'), 3)

    def test_queue_position_head_is_one(self):
        self._insert('q1', 'queued', 100.0)
        self.assertEqual(download_jobs_utils._queue_position('q1'), 1)

    def test_queue_position_ignores_finished_ahead(self):
        self._insert('done1', 'done', 50.0)
        self._insert('q1', 'queued', 100.0)
        self.assertEqual(download_jobs_utils._queue_position('q1'), 1)

    def test_job_start_state_reports_queued_not_failure(self):
        self._insert('run1', 'running', 100.0)
        self._insert('q1', 'queued', 200.0)
        status, position, error = download_jobs_utils.job_start_state('q1', settle_s=0.1)
        self.assertEqual(status, 'queued')
        self.assertEqual(position, 2)
        self.assertEqual(error, '')

    def test_job_start_state_reports_running_immediately(self):
        self._insert('run1', 'running', 100.0)
        status, position, error = download_jobs_utils.job_start_state('run1', settle_s=0.1)
        self.assertEqual(status, 'running')
        self.assertEqual(position, 0)
        self.assertEqual(error, '')

    def test_job_start_state_reads_the_row_even_without_a_settle_window(self):
        """settle_s=0 must report the CURRENT state, not a make-believe 'row unreadable'."""
        self._insert('q1', 'queued', 100.0)
        status, position, error = download_jobs_utils.job_start_state('q1', settle_s=0.0)
        self.assertEqual(status, 'queued')
        self.assertEqual(position, 1)
        self.assertEqual(error, '')


if __name__ == '__main__':
    unittest.main()
