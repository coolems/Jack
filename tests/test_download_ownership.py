"""Ownership guard on the downloads router (/api/downloads/*).

download_jobs.owner_ip = the client that queued the job (stamped by enqueue_job from the
turn's workspace owner). Every endpoint that acts on a job BY ID must:

  * refuse another client's job with 404 and report 'download_foreign';
  * keep a legacy row (no owner recorded: NULL / '' / 'unknown') reachable and report
    'download_unowned' on every access;
  * list only this client's rows (+ legacy unowned) in GET /state and clear only those
    in DELETE /history.

Same stubbed-import harness as test_download_erase.py: the router module is loaded
against a temp SQLite store, with app.database / app.db_manager / app.helpers /
app.security_events replaced.
"""
import asyncio
import importlib.util
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / 'CLIENT'

OWN_IP = '10.0.0.7'
OTHER_IP = '10.0.0.99'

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


def _request(host):
    return types.SimpleNamespace(headers={}, client=types.SimpleNamespace(host=host))


def _load_router_module(db_path, events):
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

    sec = types.ModuleType('app.security_events')
    sec.record = lambda kind, **fields: events.append({'kind': kind, **fields})
    sys.modules['app.security_events'] = sec

    spec = importlib.util.spec_from_file_location(
        'app.routers.download_jobs', CLIENT / 'app' / 'routers' / 'download_jobs.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DownloadOwnershipTests(unittest.TestCase):
    _NAMES = ('app', 'app.database', 'app.db_manager', 'app.helpers',
              'app.security_events', 'app.routers.download_jobs')

    def setUp(self):
        self._saved_modules = {name: sys.modules.get(name) for name in self._NAMES}
        self.addCleanup(self._restore_modules)

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = self._tmp.name + '/chat_history.db'
        conn = sqlite3.connect(self.db_path)
        conn.executescript(SCHEMA)
        conn.commit()
        conn.close()

        self.events = []
        self.mod = _load_router_module(self.db_path, self.events)
        router = self.mod.create_download_jobs_router()
        self.routes = {getattr(r, 'path', ''): r.endpoint for r in router.routes}
        self.route_paths = [getattr(r, 'path', '') for r in router.routes]

    def _restore_modules(self):
        for name, module in self._saved_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def _insert(self, job_id, owner, status='done'):
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "INSERT INTO download_jobs (id, url, filename, dir, status, created_at,"
            " updated_at, downloaded_bytes, total_bytes, owner_ip)"
            " VALUES (?, 'https://example.com/x.gguf', ?, ?, ?, 1.0, 1.0, 8, 8, ?)",
            (job_id, job_id + '.gguf', self._tmp.name, status, owner))
        conn.commit()
        conn.close()

    def _status(self, job_id):
        conn = sqlite3.connect(self.db_path)
        rec = conn.execute("SELECT status FROM download_jobs WHERE id=?", (job_id,)).fetchone()
        conn.close()
        return rec[0] if rec else None

    def _ids(self):
        conn = sqlite3.connect(self.db_path)
        rows = conn.execute("SELECT id FROM download_jobs ORDER BY id").fetchall()
        conn.close()
        return [r[0] for r in rows]

    # --- /state -----------------------------------------------------------------

    def test_state_lists_only_own_and_unowned_rows(self):
        self._insert('mine', OWN_IP)
        self._insert('theirs', OTHER_IP)
        self._insert('legacy', None)
        data = asyncio.run(self.routes['/api/downloads/state'](_request(OWN_IP)))
        self.assertEqual({j['id'] for j in data['jobs']}, {'mine', 'legacy'})

    # --- per-job actions ----------------------------------------------------------

    def test_foreign_job_cannot_be_acted_on(self):
        self._insert('theirs', OTHER_IP)
        req = _request(OWN_IP)
        from fastapi import HTTPException

        for action in ('cancel', 'pause', 'resume', 'retry', 'restart'):
            with self.assertRaises(HTTPException) as err:
                asyncio.run(self.routes[f'/api/downloads/{{job_id}}/{action}'](req, 'theirs'))
            self.assertEqual(err.exception.status_code, 404, action)

        with self.assertRaises(HTTPException) as err:
            asyncio.run(self.routes['/api/downloads/{job_id}'](req, 'theirs'))
        self.assertEqual(err.exception.status_code, 404)

        self.assertEqual(self._status('theirs'), 'done', 'a refused action must change nothing')
        kinds = [e['kind'] for e in self.events]
        self.assertIn('download_foreign', kinds)

    def test_unowned_legacy_row_is_reachable_and_reported(self):
        self._insert('legacy', None, status='queued')
        res = asyncio.run(self.routes['/api/downloads/{job_id}/cancel'](_request(OWN_IP), 'legacy'))
        self.assertTrue(res['ok'])
        self.assertEqual(self._status('legacy'), 'cancelled')
        self.assertIn('download_unowned', [e['kind'] for e in self.events])

    def test_own_job_action_runs_without_a_security_event(self):
        self._insert('mine', OWN_IP, status='queued')
        res = asyncio.run(self.routes['/api/downloads/{job_id}/cancel'](_request(OWN_IP), 'mine'))
        self.assertTrue(res['ok'])
        self.assertEqual(self._status('mine'), 'cancelled')
        self.assertEqual(self.events, [])

    def test_open_location_refuses_foreign_job_before_spawning(self):
        self._insert('theirs', OTHER_IP)
        self.mod._subprocess_allowed = lambda: (True, '')
        spawns = []
        # self.mod.subprocess IS the shared subprocess module - put Popen back afterwards
        self.addCleanup(setattr, self.mod.subprocess, 'Popen', self.mod.subprocess.Popen)
        self.mod.subprocess.Popen = lambda *a, **k: spawns.append(a)
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as err:
            asyncio.run(self.routes['/api/downloads/{job_id}/open-location'](
                _request(OWN_IP), 'theirs'))
        self.assertEqual(err.exception.status_code, 404)
        self.assertEqual(spawns, [])

    # --- /history ---------------------------------------------------------------

    def test_history_route_is_registered_before_job_id(self):
        """FastAPI matches routes in definition order: /{job_id} must not swallow /history."""
        self.assertLess(
            self.route_paths.index('/api/downloads/history'),
            self.route_paths.index('/api/downloads/{job_id}'),
            'DELETE /api/downloads/history is shadowed by /{job_id} declared first',
        )

    def test_clear_history_only_touches_visible_rows(self):
        self._insert('mine', OWN_IP)
        self._insert('theirs', OTHER_IP)
        self._insert('legacy', None)
        res = asyncio.run(self.routes['/api/downloads/history'](_request(OWN_IP)))
        self.assertEqual(res['dropped'], 2)
        self.assertEqual(self._ids(), ['theirs'])


if __name__ == '__main__':
    unittest.main()
