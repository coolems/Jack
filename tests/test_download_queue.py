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
import time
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


# Synthetic 'exec_tools' package so the relative import in download_jobs_utils
# ('from .download_db import ...') resolves without importing the real tools package
# (which pulls in config / Playwright / etc.).
_pkg = types.ModuleType('exec_tools')
_pkg.__path__ = [str(ROOT / 'CLIENT' / 'tools' / 'builtin' / 'exec_tools')]
# download_jobs_utils lives in the exec_tools/download subfolder; its
# 'from .download_db import ...' resolves against this package path.
_pkg.__path__.append(str(ROOT / 'CLIENT' / 'tools' / 'builtin' / 'exec_tools' / 'download'))
sys.modules['exec_tools'] = _pkg

download_db = _load('exec_tools.download.download_db', 'CLIENT/tools/builtin/exec_tools/download/download_db.py')
download_jobs_utils = _load(
    'exec_tools.download.download_jobs_utils', 'CLIENT/tools/builtin/exec_tools/download/download_jobs_utils.py')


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

    def test_mark_job_error_flips_queued_to_error(self):
        """A job whose worker never started must not stay 'queued' forever (zombie row)."""
        self._insert('q1', 'queued', 100.0)
        download_jobs_utils.mark_job_error('q1', 'worker failed to start')
        row = download_jobs_utils.job_row('q1')
        self.assertEqual(row['status'], 'error')
        self.assertIn('worker failed to start', row['error'])

    def test_mark_job_error_never_touches_finished_rows(self):
        self._insert('d1', 'done', 100.0)
        download_jobs_utils.mark_job_error('d1', 'too late')
        row = download_jobs_utils.job_row('d1')
        self.assertEqual(row['status'], 'done')

    def _neutralize_disk_candidates(self):
        """Simulate a standalone CLIENT: no on-disk worker copy is reachable.

        The module under test was loaded from the repo (real __file__ -> the repo copy
        is candidate #1) and _candidate_roots() ends with os.getcwd() (the repo root
        when the suite runs here). Both are replaced so ONLY the delivered-source
        materialization can provide the script - exactly the CLIENT situation."""
        self.addCleanup(setattr, download_jobs_utils, '__file__', download_jobs_utils.__file__)
        download_jobs_utils.__file__ = '<remote_exec_tools.download.download_jobs_utils>'
        self.addCleanup(setattr, download_jobs_utils, '_candidate_roots',
                        download_jobs_utils._candidate_roots)
        download_jobs_utils._candidate_roots = lambda: []

    def test_worker_script_materializes_delivered_source(self):
        """No tools/ tree on disk (standalone CLIENT): the delivered worker source is
        unfolded to <COOLEMS_CLIENT_ROOT>/tools/download_worker/ and that path is used.

        The disk candidates are neutralized the way they are on a real CLIENT: the
        delivered module has a synthetic __file__ and the process does not sit inside a
        distribution root, so ONLY the materialization can provide the script."""
        client_root = os.path.join(self._tmp.name, 'client')
        os.makedirs(client_root)
        self.addCleanup(lambda: os.environ.pop('COOLEMS_CLIENT_ROOT', None))
        os.environ['COOLEMS_CLIENT_ROOT'] = client_root

        fake_mod = types.ModuleType('tools.exec_tools.download.bg_download_worker')
        fake_mod.__remote_source__ = '# delivered worker source\n'
        sys.modules['tools.exec_tools.download.bg_download_worker'] = fake_mod
        self.addCleanup(lambda: sys.modules.pop('tools.exec_tools.download.bg_download_worker', None))

        self._neutralize_disk_candidates()
        path = download_jobs_utils._worker_script_path()
        self.assertEqual(path, os.path.join(client_root, 'tools', 'download_worker',
                                            'bg_download_worker.py'))
        with open(path, 'r', encoding='utf-8') as fh:
            self.assertEqual(fh.read(), '# delivered worker source\n')

    def test_worker_script_refreshes_stale_materialized_copy(self):
        """An upgrade must not keep running the previously materialized worker."""
        client_root = os.path.join(self._tmp.name, 'client')
        os.makedirs(os.path.join(client_root, 'tools', 'download_worker'))
        dest = os.path.join(client_root, 'tools', 'download_worker',
                            'bg_download_worker.py')
        with open(dest, 'w', encoding='utf-8') as fh:
            fh.write('# old worker\n')
        self.addCleanup(lambda: os.environ.pop('COOLEMS_CLIENT_ROOT', None))
        os.environ['COOLEMS_CLIENT_ROOT'] = client_root

        fake_mod = types.ModuleType('tools.exec_tools.download.bg_download_worker')
        fake_mod.__remote_source__ = '# new worker\n'
        sys.modules['tools.exec_tools.download.bg_download_worker'] = fake_mod
        self.addCleanup(lambda: sys.modules.pop('tools.exec_tools.download.bg_download_worker', None))

        self._neutralize_disk_candidates()
        path = download_jobs_utils._worker_script_path()
        self.assertEqual(path, dest)
        with open(dest, 'r', encoding='utf-8') as fh:
            self.assertEqual(fh.read(), '# new worker\n')


class WorkerSlotCleanupTests(unittest.TestCase):
    """A stale worker must be CLOSED before a replacement is spawned (no process spam)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, 'chat_history.db')
        os.environ['COOLEMS_DOWNLOAD_DB'] = self.db_path
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(lambda: os.environ.pop('COOLEMS_DOWNLOAD_DB', None))
        conn = download_db.connect(self.db_path)
        download_db.ensure_schema(conn)
        conn.close()

    def _register(self, pid, beat):
        conn = download_db.connect(self.db_path)
        conn.execute("INSERT OR REPLACE INTO download_worker (id, pid, started_at,"
                     " heartbeat_at) VALUES (1, ?, ?, ?)", (pid, beat, beat))
        conn.commit()
        conn.close()

    def test_kill_registered_worker_terminates_and_clears_the_row(self):
        """The reported bug: a frozen worker (stale heartbeat, process still alive) was
        left in the air and every retry spawned another python process."""
        self._register(4321, time.time() - 600.0)      # stale -> dead as far as we care
        killed = []
        self.addCleanup(setattr, download_jobs_utils, '_terminate_pid',
                        download_jobs_utils._terminate_pid)
        download_jobs_utils._terminate_pid = killed.append

        download_jobs_utils._kill_registered_worker(self.db_path)

        self.assertEqual(killed, [4321], "the leftover worker process must be closed")
        conn = download_db.connect(self.db_path)
        rec = conn.execute("SELECT pid FROM download_worker WHERE id=1").fetchone()
        conn.close()
        self.assertIsNone(rec, "the dead worker's slot must be cleared")

    def test_kill_registered_worker_is_a_noop_when_nothing_is_registered(self):
        killed = []
        self.addCleanup(setattr, download_jobs_utils, '_terminate_pid',
                        download_jobs_utils._terminate_pid)
        download_jobs_utils._terminate_pid = killed.append
        download_jobs_utils._kill_registered_worker(self.db_path)
        self.assertEqual(killed, [])

    def test_terminate_pid_never_raises(self):
        """A pid that cannot be killed (already gone, no permission) must not break the
        spawn path - the replacement still has to start."""
        real = download_jobs_utils.subprocess.run

        def boom(*args, **kwargs):
            raise OSError('no such process')

        download_jobs_utils.subprocess.run = boom
        self.addCleanup(setattr, download_jobs_utils.subprocess, 'run', real)
        download_jobs_utils._terminate_pid(999999)      # must not raise

    def test_ensure_worker_running_closes_a_frozen_worker_before_spawning(self):
        """End-to-end shape of the fix: stale slot -> old pid terminated -> new spawn."""
        self._register(4321, time.time() - 600.0)
        killed, spawned = [], []
        self.addCleanup(setattr, download_jobs_utils, '_terminate_pid',
                        download_jobs_utils._terminate_pid)
        self.addCleanup(setattr, download_jobs_utils, '_spawn_detached',
                        download_jobs_utils._spawn_detached)
        download_jobs_utils._terminate_pid = killed.append

        class _Proc:
            pid = 5555

            def kill(self):
                pass

        def fake_spawn(script, db_path):
            spawned.append(script)
            return _Proc()

        download_jobs_utils._spawn_detached = fake_spawn
        self.addCleanup(setattr, download_jobs_utils, '_wait_for_worker',
                        download_jobs_utils._wait_for_worker)
        download_jobs_utils._wait_for_worker = lambda *a, **k: 5555

        pid = download_jobs_utils.ensure_worker_running()

        self.assertEqual(pid, 5555)
        self.assertEqual(killed, [4321], "the frozen worker must be closed first")
        self.assertEqual(len(spawned), 1, "exactly one replacement worker is spawned")


class WorkerSpawnWindowTests(unittest.TestCase):
    """The worker must start with NO console window: it never pops up or steals focus."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, 'chat_history.db')
        os.environ['COOLEMS_DOWNLOAD_DB'] = self.db_path
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(lambda: os.environ.pop('COOLEMS_DOWNLOAD_DB', None))
        conn = download_db.connect(self.db_path)
        download_db.ensure_schema(conn)
        conn.close()

    def test_spawn_detached_asks_for_no_window_on_windows(self):
        captured = {}
        real_popen = download_jobs_utils.subprocess.Popen
        real_platform = download_jobs_utils.sys.platform

        def fake_popen(cmd, **kwargs):
            captured.update(kwargs)
            return None

        download_jobs_utils.subprocess.Popen = fake_popen
        download_jobs_utils.sys.platform = 'win32'
        self.addCleanup(setattr, download_jobs_utils.subprocess, 'Popen', real_popen)
        self.addCleanup(setattr, download_jobs_utils.sys, 'platform', real_platform)

        download_jobs_utils._spawn_detached('worker.py', self.db_path)

        flags = captured.get('creationflags', 0)
        self.assertTrue(flags & 0x08000000,
                        'CREATE_NO_WINDOW must be set - otherwise a console window '
                        'pops up and grabs focus on every spawn')
        self.assertTrue(flags & 0x00000008, 'DETACHED_PROCESS must stay set')

    def test_spawn_detached_starts_a_new_session_on_posix(self):
        captured = {}
        real_popen = download_jobs_utils.subprocess.Popen
        real_platform = download_jobs_utils.sys.platform

        def fake_popen(cmd, **kwargs):
            captured.update(kwargs)
            return None

        download_jobs_utils.subprocess.Popen = fake_popen
        download_jobs_utils.sys.platform = 'linux'
        self.addCleanup(setattr, download_jobs_utils.subprocess, 'Popen', real_popen)
        self.addCleanup(setattr, download_jobs_utils.sys, 'platform', real_platform)

        download_jobs_utils._spawn_detached('worker.py', self.db_path)
        self.assertTrue(captured.get('start_new_session'))


class WorkerBeatTests(unittest.TestCase):
    """The worker itself must never steal a slot that another LIVE worker owns."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, 'chat_history.db')
        conn = download_db.connect(self.db_path)
        download_db.ensure_schema(conn)
        conn.close()
        self.worker = _load('exec_tools.download.bg_download_worker',
                            'CLIENT/tools/builtin/exec_tools/download/bg_download_worker.py')
        self.addCleanup(self._tmp.cleanup)

    def _register(self, pid, beat):
        conn = download_db.connect(self.db_path)
        conn.execute("INSERT OR REPLACE INTO download_worker (id, pid, started_at,"
                     " heartbeat_at) VALUES (1, ?, ?, ?)", (pid, beat, beat))
        conn.commit()
        conn.close()

    def _owner(self):
        conn = download_db.connect(self.db_path)
        rec = conn.execute("SELECT pid FROM download_worker WHERE id=1").fetchone()
        conn.close()
        return rec[0] if rec else None

    def test_beat_refuses_a_fresh_foreign_slot(self):
        """Two workers on one slot means two transfers writing the same .part file."""
        self._register(4242, time.time())
        conn = download_db.connect(self.db_path)
        try:
            self.assertFalse(self.worker._beat(conn))
        finally:
            conn.close()
        self.assertEqual(self._owner(), 4242, "the live worker keeps its slot")

    def test_beat_takes_over_a_stale_slot(self):
        self._register(4242, time.time() - 600.0)
        conn = download_db.connect(self.db_path)
        try:
            self.assertTrue(self.worker._beat(conn))
        finally:
            conn.close()
        self.assertEqual(self._owner(), os.getpid())

    def test_beat_keeps_our_own_slot(self):
        self._register(os.getpid(), time.time() - 600.0)
        conn = download_db.connect(self.db_path)
        try:
            self.assertTrue(self.worker._beat(conn))
        finally:
            conn.close()
        self.assertEqual(self._owner(), os.getpid())


if __name__ == '__main__':
    unittest.main()
