"""Downloads panel: save-path tooltip field + "Open location" endpoint.

POST /api/downloads/{job_id}/open-location must reveal the job's real file in the OS
file manager (explorer.exe /select,<path> on Windows, open -R on macOS, xdg-open on
Linux), using ONLY the path stored on the job row - never a path from the request - and
refuse when nothing is on disk. GET /api/downloads/state adds `path` (full destination
path shown in the state-badge tooltip) next to `has_file` (drives button visibility).

No app package, no FastAPI server: the router module is loaded with stubbed
`app.database` / `app.db_manager`, and the endpoint coroutines are called directly
against a temp SQLite store with subprocess.Popen captured.
"""
import asyncio
import importlib.util
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / 'CLIENT'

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


class OpenLocationTests(unittest.TestCase):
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
        conn.commit()
        conn.close()

        self.mod = _load_router_module(self.db_path)
        # Gate + spawn are OS/SERVER concerns; capture them instead of running them.
        self.mod._subprocess_allowed = lambda: (True, '')
        self.popen_calls = []
        real_popen = self.mod.subprocess.Popen
        self.mod.subprocess.Popen = lambda argv, *a, **k: self.popen_calls.append(argv)
        self.addCleanup(setattr, self.mod.subprocess, 'Popen', real_popen)
        real_platform = self.mod.sys.platform
        self.mod.sys.platform = 'win32'
        self.addCleanup(setattr, self.mod.sys, 'platform', real_platform)

        router = self.mod.create_download_jobs_router()
        routes = {getattr(r, 'path', ''): r.endpoint for r in router.routes}
        self.open_location = routes['/api/downloads/{job_id}/open-location']
        self.get_state = routes['/api/downloads/state']

    def _restore_modules(self):
        for name, module in self._saved_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def _job(self, job_id, status='done', with_file=True, with_part=False,
             dir_exists=True, filename='model.gguf'):
        dest = os.path.join(self._tmp.name, job_id + '_dir')
        if dir_exists:
            os.makedirs(dest, exist_ok=True)
        target = os.path.join(dest, filename)
        if with_file:
            with open(target, 'wb') as f:
                f.write(b'x' * 8)
        if with_part:
            with open(target + '.part', 'wb') as f:
                f.write(b'y' * 4)
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "INSERT INTO download_jobs (id, url, filename, dir, status, created_at,"
            " updated_at, downloaded_bytes, total_bytes, owner_ip)"
            " VALUES (?, 'https://example.com/model.gguf', ?, ?, ?, 1.0, 1.0, 8, 8, ?)",
            (job_id, filename, dest, status, OWNER_IP))
        conn.commit()
        conn.close()
        return target

    # --- open-location ---------------------------------------------------------

    def test_done_job_reveals_the_file_selected_in_explorer(self):
        target = self._job('done1')
        result = asyncio.run(self.open_location(REQ, 'done1'))
        self.assertTrue(result['ok'])
        self.assertEqual(result['path'], target)
        self.assertEqual(len(self.popen_calls), 1)
        argv = self.popen_calls[0]
        self.assertEqual(os.path.basename(argv[0]).lower(), 'explorer.exe')
        self.assertEqual(argv[1], '/select,' + target)

    def test_part_file_is_selected_when_final_file_is_missing(self):
        target = self._job('run1', status='running', with_file=False, with_part=True)
        result = asyncio.run(self.open_location(REQ, 'run1'))
        self.assertTrue(result['ok'])
        self.assertEqual(result['path'], target + '.part')
        self.assertEqual(self.popen_calls[0][1], '/select,' + target + '.part')

    def test_missing_file_with_existing_folder_opens_the_folder(self):
        target = self._job('gone1', with_file=False)
        folder = os.path.dirname(target)
        result = asyncio.run(self.open_location(REQ, 'gone1'))
        self.assertTrue(result['ok'])
        self.assertEqual(result['path'], folder)
        self.assertEqual(self.popen_calls[0][1], folder)

    def test_missing_file_and_folder_is_404(self):
        self._job('gone2', with_file=False, dir_exists=False)
        with self.assertRaises(Exception) as ctx:
            asyncio.run(self.open_location(REQ, 'gone2'))
        self.assertEqual(getattr(ctx.exception, 'status_code', None), 404)
        self.assertIn('no longer on disk', str(getattr(ctx.exception, 'detail', '')))
        self.assertEqual(self.popen_calls, [])

    def test_unknown_job_is_404(self):
        with self.assertRaises(Exception) as ctx:
            asyncio.run(self.open_location(REQ, 'nope'))
        self.assertEqual(getattr(ctx.exception, 'status_code', None), 404)

    def test_subprocess_gate_blocks_spawning(self):
        self._job('done2')
        self.mod._subprocess_allowed = lambda: (False, 'subprocess forbidden by profile')
        with self.assertRaises(Exception) as ctx:
            asyncio.run(self.open_location(REQ, 'done2'))
        self.assertEqual(getattr(ctx.exception, 'status_code', None), 403)
        self.assertIn('subprocess forbidden', str(getattr(ctx.exception, 'detail', '')))
        self.assertEqual(self.popen_calls, [])

    # --- platform argv ---------------------------------------------------------

    def test_reveal_command_per_platform(self):
        mod = self.mod
        mod.sys.platform = 'darwin'
        self.assertEqual(mod._reveal_command('/tmp/a.txt', True), ['open', '-R', '/tmp/a.txt'])
        self.assertEqual(mod._reveal_command('/tmp/folder', False), ['open', '/tmp/folder'])
        mod.sys.platform = 'linux'
        self.assertEqual(mod._reveal_command('/tmp/folder/a.txt', True), ['xdg-open', '/tmp/folder'])
        self.assertEqual(mod._reveal_command('/tmp/folder', False), ['xdg-open', '/tmp/folder'])

    # --- /state fields the panel renders ----------------------------------------

    def test_state_exposes_path_and_has_file(self):
        target = self._job('state1')
        data = asyncio.run(self.get_state(REQ))
        job = next(j for j in data['jobs'] if j['id'] == 'state1')
        self.assertEqual(job['path'], target)
        self.assertTrue(job['has_file'])

        os.remove(target)
        data = asyncio.run(self.get_state(REQ))
        job = next(j for j in data['jobs'] if j['id'] == 'state1')
        self.assertEqual(job['path'], target, 'the tooltip path stays even without the file')
        self.assertFalse(job['has_file'], 'the button hides once nothing is on disk')


if __name__ == '__main__':
    unittest.main()
