""""Erase file" must never refuse a job merely because it is FINISHED.

Reproduces the reported bug: one detached worker serves every job, so each row keeps the
worker's pid after it finishes. The guard in `DELETE /{id}?erase_file=true` compared that
pid with the live worker and refused - even for a `done` row - whenever the worker
happened to be busy with a DIFFERENT transfer ("cannot erase the file of a job that is
being transferred (status: done)").

The guard now keys on the job's own status: only a `running` row owned by the live worker
is off limits.

No app package, no FastAPI server call, no real worker: the router module is loaded with
stubbed `app.database` / `app.db_manager`, and the endpoint coroutine is called directly
against a temp SQLite store.
"""
import asyncio
import importlib.util
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / 'CLIENT'
LIVE_PID = 4242
DEAD_PID = 9999

COLUMNS = (
    "id", "url", "filename", "dir", "status", "created_at", "updated_at", "attempt",
    "pid", "downloaded_bytes", "total_bytes", "speed_bps", "eta_s", "error",
    "started_at", "finished_at", "owner_ip",
)

SCHEMA = """
CREATE TABLE download_jobs (
    id TEXT PRIMARY KEY, url TEXT, filename TEXT, dir TEXT, status TEXT,
    created_at REAL, updated_at REAL, attempt INTEGER, pid INTEGER,
    downloaded_bytes INTEGER DEFAULT 0, total_bytes INTEGER, speed_bps INTEGER DEFAULT 0,
    eta_s REAL, error TEXT, started_at REAL, finished_at REAL, owner_ip TEXT
);
CREATE TABLE download_worker (
    id INTEGER PRIMARY KEY CHECK (id = 1), pid INTEGER,
    started_at REAL, heartbeat_at REAL
);
"""

# The caller identity the endpoint guards read through app.helpers.get_client_ip.
REQ = types.SimpleNamespace(headers={}, client=types.SimpleNamespace(host='127.0.0.1'))
OWNER_IP = '127.0.0.1'


def _load_router_module(db_path):
    """Load the downloads router against *db_path*, with its app.* imports stubbed."""
    app_pkg = types.ModuleType('app')
    app_pkg.__path__ = [str(CLIENT / 'app')]
    sys.modules['app'] = app_pkg

    db_mod = types.ModuleType('app.database')
    db_mod.DOWNLOAD_JOB_COLUMNS = COLUMNS
    sys.modules['app.database'] = db_mod

    dbm = types.ModuleType('app.db_manager')
    dbm.get_db_connection = lambda: sqlite3.connect(db_path)
    dbm.get_db_path = lambda: db_path
    sys.modules['app.db_manager'] = dbm

    helpers = types.ModuleType('app.helpers')
    helpers.get_client_ip = lambda request: request.client.host
    sys.modules['app.helpers'] = helpers

    events = types.ModuleType('app.security_events')
    events.record = lambda kind, **fields: {'kind': kind, **fields}
    sys.modules['app.security_events'] = events

    spec = importlib.util.spec_from_file_location(
        'app.routers.download_jobs', CLIENT / 'app' / 'routers' / 'download_jobs.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EraseFileGuardTests(unittest.TestCase):
    def setUp(self):
        # The stubbed 'app.*' modules are process-global; put the real ones back afterwards
        # so a later test in the same pytest run imports the genuine package.
        self._saved_modules = {name: sys.modules.get(name) for name in
                               ('app', 'app.database', 'app.db_manager', 'app.helpers',
                                'app.security_events', 'app.routers.download_jobs')}
        self.addCleanup(self._restore_modules)

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, 'chat_history.db')
        conn = sqlite3.connect(self.db_path)
        conn.executescript(SCHEMA)
        # A live worker: beating right now. It is NOT working on the rows below.
        conn.execute("INSERT INTO download_worker (id, pid, started_at, heartbeat_at)"
                     " VALUES (1, ?, ?, ?)", (LIVE_PID, time.time(), time.time()))
        conn.commit()
        conn.close()

        self.mod = _load_router_module(self.db_path)
        # The recycle bin is an OS concern; here the erased file is just removed.
        self.mod._recycle_path = lambda p: True if not os.path.exists(p) else (
            os.remove(p) or True)
        router = self.mod.create_download_jobs_router()
        self.erase = next(r.endpoint for r in router.routes
                          if getattr(r, 'path', '') == '/api/downloads/{job_id}')

    def _restore_modules(self):
        for name, module in self._saved_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def _job(self, job_id, status, pid):
        target = os.path.join(self._tmp.name, job_id + '.gguf')
        with open(target, 'wb') as f:
            f.write(b'x' * 16)
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "INSERT INTO download_jobs (id, url, filename, dir, status, created_at,"
            " updated_at, pid, downloaded_bytes, total_bytes, owner_ip)"
            " VALUES (?, 'https://example.com/m.gguf', ?, ?, ?, 1.0, 1.0, ?, 16, 16, ?)",
            (job_id, os.path.basename(target), self._tmp.name, status, pid, OWNER_IP))
        conn.commit()
        conn.close()
        return target

    def _row(self, job_id):
        conn = sqlite3.connect(self.db_path)
        rec = conn.execute("SELECT status, pid FROM download_jobs WHERE id=?",
                           (job_id,)).fetchone()
        conn.close()
        return rec

    def test_done_job_owned_by_a_busy_worker_can_be_erased(self):
        """The reported case: work is done, the worker is busy elsewhere -> must erase."""
        target = self._job('done1', 'done', LIVE_PID)
        result = asyncio.run(self.erase(REQ, 'done1', erase_file=True))
        self.assertTrue(result['ok'])
        self.assertTrue(result['erased_file'])
        self.assertEqual(result['erased'], 'file')
        self.assertFalse(os.path.exists(target))
        self.assertIsNotNone(self._row('done1'), "the job row must stay as history")

    def test_running_job_owned_by_the_live_worker_is_refused(self):
        target = self._job('run1', 'running', LIVE_PID)
        with self.assertRaises(Exception) as ctx:
            asyncio.run(self.erase(REQ, 'run1', erase_file=True))
        self.assertEqual(getattr(ctx.exception, 'status_code', None), 409)
        self.assertIn('being transferred', str(getattr(ctx.exception, 'detail', '')))
        self.assertTrue(os.path.exists(target))

    def test_finished_job_of_a_dead_worker_can_be_erased(self):
        target = self._job('done2', 'done', DEAD_PID)
        result = asyncio.run(self.erase(REQ, 'done2', erase_file=True))
        self.assertTrue(result['ok'])
        self.assertFalse(os.path.exists(target))

    def test_orphaned_running_job_can_be_erased(self):
        """'running' under a pid that is not the live worker: nobody writes it."""
        target = self._job('run2', 'running', DEAD_PID)
        result = asyncio.run(self.erase(REQ, 'run2', erase_file=True))
        self.assertTrue(result['ok'])
        self.assertFalse(os.path.exists(target))

    def test_part_file_is_erased_too(self):
        target = self._job('err1', 'error', LIVE_PID)
        part = target + '.part'
        with open(part, 'wb') as f:
            f.write(b'y' * 8)
        os.remove(target)
        result = asyncio.run(self.erase(REQ, 'err1', erase_file=True))
        self.assertTrue(result['ok'])
        self.assertFalse(os.path.exists(part))


class WorkerSpawnWindowTests(unittest.TestCase):
    """The router's spawn must be windowless too - it is the one the Downloads panel
    polls, so a console window here would pop up on every refresh."""

    def setUp(self):
        self._saved_modules = {name: sys.modules.get(name) for name in
                               ('app', 'app.database', 'app.db_manager', 'app.helpers',
                                'app.security_events', 'app.routers.download_jobs')}
        self.addCleanup(self._restore_modules)

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, 'chat_history.db')
        conn = sqlite3.connect(self.db_path)
        conn.executescript(SCHEMA)
        conn.commit()
        conn.close()
        self.mod = _load_router_module(self.db_path)

    def _restore_modules(self):
        for name, module in self._saved_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def test_spawn_worker_asks_for_no_window_on_windows(self):
        captured = {}
        real_popen = self.mod.subprocess.Popen
        real_platform = self.mod.sys.platform

        def fake_popen(cmd, **kwargs):
            captured.update(kwargs)
            return None

        self.mod.subprocess.Popen = fake_popen
        self.mod.sys.platform = 'win32'
        self.addCleanup(setattr, self.mod.subprocess, 'Popen', real_popen)
        self.addCleanup(setattr, self.mod.sys, 'platform', real_platform)

        conn = sqlite3.connect(self.db_path)
        try:
            self.mod._spawn_worker(conn)
        finally:
            conn.close()

        flags = captured.get('creationflags', 0)
        self.assertTrue(flags & 0x08000000,
                        'CREATE_NO_WINDOW must be set - the worker must never open a '
                        'console window or take focus')
        self.assertTrue(flags & 0x00000008, 'DETACHED_PROCESS must stay set')


if __name__ == '__main__':
    unittest.main()
