"""Regression checks for the training storage and authenticated transfer protocol."""
import asyncio
import base64
import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from utils.training import gpu as gpu_mod
from utils.training import jobs, methods, presets, runtime, storage

spec = importlib.util.spec_from_file_location('training_handler', ROOT / 'app/providers/coolems/direct_ws/training_handler.py')
handler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handler)


class Socket:
    def __init__(self, frames=()):
        self.frames = iter(frames)
        self.sent = []

    async def recv(self):
        return json.dumps(next(self.frames))

    async def send(self, text):
        self.sent.append(json.loads(text))


class TrainingTests(unittest.TestCase):
    def test_presets(self):
        presets_by_key = {p['key']: p for p in presets.list_presets()}
        self.assertEqual(presets_by_key['quick-9b']['epochs'], 1)
        self.assertEqual(presets_by_key['quality-9b']['gradient_accumulation_steps'], 8)

    def test_methods_catalog_matches_server_whitelist(self):
        # The panel shows every method; the available subset must match exactly what
        # manager.py accepts for kind="train" (qlora, lora, fft), and every unavailable
        # entry must carry a reason so the UI can explain why it is grayed out.
        catalog = methods.list_methods()
        keys = [m['key'] for m in catalog]
        self.assertEqual(len(keys), len(set(keys)))
        available = {m['key'] for m in catalog if m['available'] and m['axis'] == 'weights'}
        self.assertEqual(available, {'qlora', 'lora', 'fft'})
        for m in catalog:
            if not m['available']:
                self.assertTrue(m.get('reason'), f"{m['key']} lacks a reason")
            self.assertTrue(m.get('description'), f"{m['key']} lacks a description")
        # The action the panel polls must return it.
        self.assertEqual(handler._run_action('methods', {})['methods'], catalog)

    def test_presets_include_fft(self):
        by_key = {p['key']: p for p in presets.list_presets()}
        fft = by_key['fft-2b']
        self.assertEqual(fft['method'], 'fft')
        self.assertFalse(fft['load_in_4bit'])
        self.assertLess(fft['learning_rate'], 1e-4)
        self.assertEqual(by_key['fft-9b-h200']['method'], 'fft')

    def test_fft_vram_estimate_is_params_based(self):
        g2b = gpu_mod.estimate_vram_gb({"base_model": "unsloth/Qwen3.5-2B", "method": "fft"})
        g9b = gpu_mod.estimate_vram_gb({"base_model": "unsloth/Qwen3.5-9B", "method": "fft"})
        g27b = gpu_mod.estimate_vram_gb({"base_model": "unsloth/Qwen3.5-27B", "method": "fft"})
        # Full fine-tuning VRAM must be dominated by parameter count, so 27B >> 9B >> 2B.
        self.assertGreater(g9b, g2b)
        self.assertGreater(g27b, g9b)
        # ~10 bytes/param + activations: 9B -> ~92 GB, 27B -> ~272 GB.
        self.assertGreater(g9b, 80.0)
        self.assertGreater(g27b, 250.0)

    def test_paths(self):
        for name in ('..', '', 'jobs/test', 'C:relative'):
            with self.assertRaises(ValueError):
                jobs.job_dir(name)
        for path in ('../jobs', '/jobs', 'C:tmp'):
            self.assertIsNone(storage.resolve_folder(path))
        for name in ('nul.txt', 'c:test', 'file:stream', 'file.'):
            self.assertIsNone(storage.resolve_upload_path(name))

    def test_vram_estimate(self):
        self.assertGreater(gpu_mod.estimate_vram_gb({"base_model": "unsloth/Qwen3.5-27B"}),
                           gpu_mod.estimate_vram_gb({"base_model": "unsloth/Qwen3.5-4B"}))
        self.assertGreater(gpu_mod.estimate_vram_gb({"base_model": "X-9b", "method": "lora"}),
                           gpu_mod.estimate_vram_gb({"base_model": "X-9b", "method": "qlora"}))

    def test_dataset_stats(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.temp') as folder:
            with patch.object(storage, 'TRAINING_ROOT', folder):
                p = Path(folder) / 'datasets'
                p.mkdir()
                (p / 'a.jsonl').write_text(
                    '{"messages":[{"role":"assistant","content":"Răspuns: 11/12"}]}\n'
                    'not json\n'
                    '{"messages":[{"role":"assistant","content":"Răspuns: 1/2"}]}\n',
                    encoding='utf-8')
                stats = storage.dataset_stats('datasets/a.jsonl')
                self.assertTrue(stats['found'])
                self.assertEqual(stats['rows'], 2)
                self.assertEqual(stats['language'], 'ro')
                datasets = storage.list_datasets()
                self.assertEqual([d['name'] for d in datasets], ['a.jsonl'])

    def test_denied(self):
        ws = Socket()
        asyncio.run(handler._handle_training_request(ws, {'req_id': 'q', 'action': 'jobs_list'}, {'role': 'user'}))
        self.assertEqual(ws.sent[0]['status'], 403)
        self.assertEqual(ws.sent[0]['req_id'], 'q')

    def test_interleaved_relay_uploads(self):
        from app.providers.coolems.ws_brain_relay import training_relay_handler as relay

        async def exchange():
            ws, uploads = Socket(), {}
            for kind in ('training_upload_begin', 'training_chunk', 'training_upload_end'):
                for client in ('a', 'b'):
                    frame = {'type': kind, '_relay_from': client, 'req_id': 'same', 'filename': client,
                             'total_size': 1, 'data': base64.b64encode(client.encode()).decode()}
                    await relay._relay_training(ws, frame, None, uploads)
            self.assertFalse(uploads)
            self.assertEqual([m['target_client'] for m in ws.sent], ['a', 'b'])

        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder, patch.object(storage, 'TRAINING_ROOT', folder), patch.object(storage, 'TRAINING_UPLOADS_DIR', folder), patch.object(relay, '_resolve_relay_client_user_info', AsyncMock(return_value={'role': 'admin'})):
            asyncio.run(exchange())
            for client in ('a', 'b'):
                self.assertEqual((Path(folder) / client).read_bytes(), client.encode())

    def test_upload_is_atomic_and_correlated(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder, patch.object(storage, 'TRAINING_ROOT', folder), patch.object(storage, 'TRAINING_UPLOADS_DIR', folder):
            path = Path(folder) / 'dataset.jsonl'
            path.write_bytes(b'original')
            begin = {'req_id': 'x', 'filename': path.name, 'total_size': 3}
            chunk = {'req_id': 'x', 'type': 'training_chunk', 'data': base64.b64encode(b'new').decode()}
            for end_id in ('other', 'x'):
                ws = Socket([chunk, {'req_id': end_id, 'type': 'training_upload_end'}])
                asyncio.run(handler._handle_training_upload(ws, begin, {'role': 'admin'}))
                self.assertEqual(ws.sent[0]['type'], 'training_upload_done' if end_id == 'x' else 'training_error')
                self.assertEqual(path.read_bytes(), b'new' if end_id == 'x' else b'original')
                self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_runtime_status_shape(self):
        # Pin the interpreter so the probe is cheap and no auto-build can start.
        with patch.dict(os.environ, {'COOLEMS_TRAINING_PYTHON': sys.executable}):
            self.assertEqual(runtime.resolve_training_python(), sys.executable)
            status = runtime.status()
        self.assertEqual(status['python'], sys.executable)
        self.assertIn('available', status)
        self.assertIn('missing', status)
        self.assertIsInstance(status['missing'], list)
        self.assertIsInstance(status['setup'], dict)
        self.assertIsInstance(status['stages'], dict)
        self.assertEqual(runtime.REQUIRED_PACKAGES, ('torch', 'datasets', 'trl', 'peft', 'unsloth'))
        self.assertIn('unsloth', runtime.RUNTIME_MANIFEST['requirements'])

    def test_autostart_respects_pinned_interpreter(self):
        # An operator-pinned interpreter must never trigger a background build.
        calls = []
        with patch.dict(os.environ, {'COOLEMS_TRAINING_PYTHON': sys.executable}), \
                patch.object(runtime, 'ensure_setup', lambda auto=False: calls.append(auto)):
            runtime.maybe_autostart(['torch'])
        self.assertEqual(calls, [])

    def test_autostart_starts_once_when_missing(self):
        calls = []
        hold = threading.Event()

        def fake_setup(auto=False):
            calls.append(auto)
            # A thread that STAYS alive during the check (is_alive must be True),
            # mirroring the real multi-minute pip install.
            runtime._setup_state['thread'] = threading.Thread(target=lambda: hold.wait(10), daemon=True)
            runtime._setup_state['thread'].start()

        with patch.dict(os.environ, {}, clear=True), \
                patch.object(runtime, 'probe_missing', lambda *a: ['torch']), \
                patch.object(runtime, 'ensure_setup', fake_setup):
            runtime._setup_state.update(thread=None, error=None, finished_at=None)
            runtime.maybe_autostart(['torch'])
            runtime.maybe_autostart(['torch'])  # second poll must not double-start
        self.assertEqual(calls, [True])
        hold.set()
        runtime._setup_state.update(thread=None, error=None, finished_at=None)

    def test_health_reports_runtime_and_starts_build(self):
        sent = []

        class Q:
            @staticmethod
            async def recv():
                raise StopAsyncIteration

            @staticmethod
            async def send(text):
                sent.append(json.loads(text))

        with patch.object(runtime, 'status', return_value={
                'python': sys.executable, 'available': False, 'missing': ['torch'],
                'setup': {'running': False}, 'stages': {}, 'runtime_dir': '',
                'auto_venv': False, 'requirements': []}), \
                patch.object(runtime, 'maybe_autostart') as autostart, \
                patch.object(gpu_mod, 'get_gpu_status', return_value={'available': False}):
            asyncio.run(handler._handle_training_request(
                Q(), {'req_id': 'h', 'action': 'health'}, {'role': 'admin'}))
        autostart.assert_called_once_with(['torch'])
        self.assertEqual(sent[0]['result']['training']['missing'], ['torch'])

    def test_runtime_setup_action_forces_install(self):
        with patch.object(runtime, 'ensure_setup', return_value={'started': True, 'running': True}):
            result = handler._run_action('runtime_setup', {})
        self.assertTrue(result['started'])

    def test_train_start_blocked_until_runtime_ready(self):
        from utils.training import manager as manager_mod

        mgr = manager_mod.TrainingManager()
        started = []
        with patch.object(manager_mod.runtime, 'probe_missing', return_value=['torch']), \
                patch.object(manager_mod.runtime, 'maybe_autostart',
                             lambda missing=None: started.append(missing)):
            with self.assertRaises(ValueError) as ctx:
                mgr.start_job('train', {'base_model': 'x', 'dataset_path': 'datasets/a.jsonl'})
        self.assertIn('Training runtime not ready', str(ctx.exception))
        self.assertEqual(started, [['torch']])

    def test_generate_and_compare_need_no_runtime(self):
        from utils.training import manager as manager_mod

        mgr = manager_mod.TrainingManager()
        with patch.object(manager_mod.runtime, 'probe_missing',
                          side_effect=AssertionError('must not probe for generate')):
            # A blocked concurrent-job error (not a runtime error) proves the gate was skipped.
            with patch.object(manager_mod.jobs, 'list_jobs',
                              return_value=[{'state': 'running'}]):
                with self.assertRaises(ValueError) as ctx:
                    mgr.start_job('generate', {'teacher_endpoint': 'http://x/v1', 'topics': ['a']})
        self.assertIn('already running', str(ctx.exception))


    def test_training_root_is_temp_ai_training(self):
        from utils.training import config as cfg_mod
        if not os.environ.get('COOLEMS_TRAINING_ROOT'):
            self.assertEqual(cfg_mod.TRAINING_ROOT, os.path.join(str(ROOT), '.temp', 'ai_training'))
        self.assertEqual(cfg_mod.TRAINING_JOBS_DIR, os.path.join(cfg_mod.TRAINING_ROOT, 'jobs'))
        self.assertEqual(cfg_mod.TRAINING_DATASETS_DIR, os.path.join(cfg_mod.TRAINING_ROOT, 'datasets'))
        self.assertEqual(cfg_mod.TRAINING_VENV_DIR, os.path.join(cfg_mod.TRAINING_ROOT, 'venv'))
        self.assertEqual(cfg_mod.TRAINING_CACHE_DIR, os.path.join(cfg_mod.TRAINING_ROOT, 'cache'))
        self.assertEqual(cfg_mod.TRAINING_CACHE_ENV['huggingface'], 'HF_HOME')

    def test_job_id_has_date_name_identifier(self):
        self.assertRegex(jobs.new_job_id('Math SFT!'), r'^\d{8}_math-sft_[0-9a-f]{8}$')
        self.assertEqual(jobs.slugify_job_name(''), 'job')
        self.assertEqual(jobs.slugify_job_name('A' * 80), 'a' * 32)
        with self.assertRaises(ValueError):
            jobs.job_dir('job_1700000000_abcdef12')

    def test_create_job_writes_requirements_and_job_name(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(jobs, 'TRAINING_JOBS_DIR', folder), patch.object(jobs, 'ensure_dirs', lambda: None):
                job_id = jobs.create_job('train', {'base_model': 'x', 'requirements': ['flash-attn']}, job_name='Math SFT')
                self.assertRegex(job_id, r'^\d{8}_math-sft_[0-9a-f]{8}$')
                d = os.path.join(folder, job_id)
                reqs = Path(d, 'requirements.txt').read_text(encoding='utf-8').split()
                for base in runtime.RUNTIME_MANIFEST['requirements']:
                    self.assertIn(base, reqs)
                self.assertIn('flash-attn', reqs)
                cfg = json.loads(Path(d, 'config.json').read_text(encoding='utf-8'))
                self.assertEqual(cfg['job_name'], 'Math SFT')
                self.assertEqual(jobs.list_jobs()[0]['job_name'], 'Math SFT')
                before = sorted(os.listdir(folder))
                with self.assertRaises(ValueError):
                    jobs.create_job('train', {'requirements': ['bad\nline']})
                self.assertEqual(sorted(os.listdir(folder)), before)

    def test_resolve_path_rules(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder, tempfile.TemporaryDirectory() as other:
            with patch.object(storage, 'TRAINING_ROOT', folder):
                self.assertEqual(storage.resolve_path('datasets/a.jsonl'),
                                 os.path.join(folder, 'datasets', 'a.jsonl'))
                self.assertIsNone(storage.resolve_path('datasets/missing.jsonl', must_exist=True))
                self.assertIsNone(storage.resolve_path('../escape.jsonl'))
            target = os.path.join(other, 'big.jsonl')
            Path(target).write_text('{}\n', encoding='utf-8')
            self.assertEqual(storage.resolve_path(target, must_exist=True), os.path.abspath(target))
            self.assertEqual(storage.resolve_dataset_path(target), os.path.abspath(target))

    def test_manager_normalizes_job_config(self):
        from utils.training import manager as manager_mod
        mgr = manager_mod.TrainingManager()
        self.assertEqual(manager_mod._default_job_name('train', {'base_model': 'unsloth/Qwen3.5-9B'}),
                         'train-Qwen3.5-9B')
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(storage, 'TRAINING_ROOT', folder):
                data = Path(folder, 'datasets')
                data.mkdir()
                (data / 'a.jsonl').write_text('{}\n', encoding='utf-8')
                cfg = mgr._normalize_config({'dataset_path': 'datasets/a.jsonl',
                                             'output_file': 'datasets/out.jsonl'})
                self.assertEqual(cfg['dataset_path'], os.path.join(folder, 'datasets', 'a.jsonl'))
                self.assertEqual(cfg['output_file'], os.path.join(folder, 'datasets', 'out.jsonl'))
                with self.assertRaises(ValueError):
                    mgr._normalize_config({'dataset_path': 'datasets/missing.jsonl'})
        with tempfile.TemporaryDirectory() as other:
            external = os.path.join(other, 'data.jsonl')
            Path(external).write_text('{}\n', encoding='utf-8')
            self.assertEqual(mgr._normalize_config({'dataset_path': external})['dataset_path'],
                             os.path.abspath(external))
        with self.assertRaises(ValueError):
            mgr.start_job('haru', {})
        with patch.object(manager_mod.jobs, 'list_jobs', return_value=[]):
            with self.assertRaises(ValueError) as ctx:
                mgr.start_job('generate', {'teacher_endpoint': 'http://x/v1', 'topics': ['a'],
                                           'testset_path': 'datasets/missing.jsonl'})
        self.assertIn('Dataset not found', str(ctx.exception))

    def test_get_job_redacts_api_keys(self):
        from utils.training import manager as manager_mod
        mgr = manager_mod.TrainingManager()
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(jobs, 'TRAINING_JOBS_DIR', folder), patch.object(jobs, 'ensure_dirs', lambda: None):
                job_id = jobs.create_job('generate', {'teacher_api_key': 'sk-secret',
                                                      'models': [{'name': 'a', 'api_key': 'k1'}]})
                view = mgr.get_job(job_id)
                self.assertEqual(view['config']['teacher_api_key'], '***')
                self.assertEqual(view['config']['models'][0]['api_key'], '***')
                on_disk = json.loads(Path(folder, job_id, 'config.json').read_text(encoding='utf-8'))
                self.assertEqual(on_disk['teacher_api_key'], 'sk-secret')

    def test_runtime_shared_venv_and_requirement_markers(self):
        from utils.training import venv_build
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            venv = os.path.join(folder, 'venv')
            with patch.object(runtime, 'venv_dir', lambda: venv), patch.object(runtime, 'runtime_dir', lambda: folder):
                self.assertIsNone(runtime.venv_python())
                self.assertFalse(runtime.is_requirements_installed(['torch']))
                py = os.path.join(venv, 'Scripts' if os.name == 'nt' else 'bin',
                                  'python.exe' if os.name == 'nt' else 'python')
                os.makedirs(os.path.dirname(py), exist_ok=True)
                Path(py).write_text('', encoding='utf-8')
                self.assertEqual(runtime.venv_python(), py)
                runtime.mark_installed(['torch', 'trl'])
                self.assertTrue(runtime.is_requirements_installed(['torch', 'trl']))
                self.assertFalse(runtime.is_requirements_installed(['torch']))
                job_dir = os.path.join(folder, '20261216_x_abcdef12')
                os.makedirs(job_dir, exist_ok=True)
                Path(job_dir, 'requirements.txt').write_text('torch\ntrl\n', encoding='utf-8')
                with patch.object(venv_build, '_pip_install', side_effect=AssertionError('must not install')):
                    result = venv_build.ensure_job_requirements(job_dir)
                self.assertEqual(result['reason'], 'already-installed')
                os.remove(py)
                self.assertFalse(runtime.is_requirements_installed(['torch', 'trl']))
        with patch.dict(os.environ, {'COOLEMS_TRAINING_PYTHON': sys.executable}):
            self.assertEqual(venv_build.ensure_job_requirements('ignored-dir')['reason'],
                             'pinned-interpreter')


    # --- job history + readable log ----------------------------------------

    def test_read_events_tail_returns_latest(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(jobs, 'TRAINING_JOBS_DIR', folder), patch.object(jobs, 'ensure_dirs', lambda: None):
                job_id = jobs.create_job('train', {'base_model': 'x'})
                for i in range(300):
                    jobs.append_event(job_id, {'type': 'progress', 'message': f'Step {i}',
                                               'step': i, 'total_steps': 300})
                res = jobs.read_events(job_id, tail=200)
                self.assertEqual(res['total_events'], 300)
                self.assertEqual(res['next_after'], 300)
                self.assertEqual(len(res['events']), 200)
                self.assertEqual(res['events'][0]['step'], 100)
                self.assertEqual(res['events'][-1]['step'], 299)
                # Incremental read by index still works next to the tail reader.
                self.assertEqual(jobs.read_events(job_id, after=295)['events'][0]['step'], 295)

    def test_get_log_returns_tail_and_worker_log(self):
        from utils.training import manager as manager_mod
        mgr = manager_mod.TrainingManager()
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(jobs, 'TRAINING_JOBS_DIR', folder), patch.object(jobs, 'ensure_dirs', lambda: None):
                job_id = jobs.create_job('train', {'base_model': 'x'})
                for i in range(250):
                    jobs.append_event(job_id, {'type': 'progress', 'message': f'Step {i}',
                                               'step': i, 'total_steps': 250, 'percent': 99.6})
                Path(folder, job_id, 'logs', 'worker.log').write_text(
                    'line one\nlast crash line\n', encoding='utf-8')
                log = mgr.get_log(job_id)
                self.assertEqual(log['total_events'], 250)
                self.assertEqual(len(log['events']), 200)
                self.assertEqual(log['events'][-1]['step'], 249)
                self.assertIn('last crash line', log['worker_log'])
                self.assertEqual(log['summary']['progress']['step'], 249)
                with self.assertRaises(ValueError):
                    mgr.get_log('20261216_missing_abcdef12')
                bad = handler._run_action('jobs_log', {'job_id': '20261216_missing_abcdef12'})
                self.assertEqual(bad['status'], 404)
                ok = handler._run_action('jobs_log', {'job_id': job_id, 'tail': 5})
                self.assertEqual(len(ok['events']), 5)

    def test_list_jobs_enriched(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(jobs, 'TRAINING_JOBS_DIR', folder), patch.object(jobs, 'ensure_dirs', lambda: None):
                a = jobs.create_job('train', {'base_model': 'unsloth/Qwen3.5-9B', 'method': 'qlora'})
                jobs.append_event(a, {'type': 'queued', 'message': 'Job created: train · qlora'})
                jobs.append_event(a, {'type': 'progress', 'message': 'Step 5/10 (50%) · loss 0.9',
                                      'step': 5, 'total_steps': 10, 'percent': 50.0})
                jobs.update_status(a, state='done', created_at=1000.0, started_at=1000.0,
                                   finished_at=1060.0, exit_code=0)
                b = jobs.create_job('generate', {'teacher_model': 'qwen-teacher',
                                                 'teacher_endpoint': 'http://x/v1'})
                jobs.update_status(b, state='failed', created_at=2000.0, error='boom', exit_code=1)
                rows = jobs.list_jobs()
                self.assertEqual([r['job_id'] for r in rows], [b, a])   # newest created first
                ra = rows[1]
                self.assertEqual(ra['duration_s'], 60.0)
                self.assertEqual(ra['exit_code'], 0)
                self.assertEqual(ra['progress']['step'], 5)
                self.assertEqual(ra['progress']['total_steps'], 10)
                self.assertEqual(ra['last_event']['type'], 'progress')
                self.assertEqual(ra['subject'], 'unsloth/Qwen3.5-9B')
                self.assertEqual(ra['method'], 'qlora')
                self.assertEqual(ra['total_events'], 2)
                self.assertIsNotNone(ra['created_at'])
                self.assertEqual(rows[0]['subject'], 'qwen-teacher')
                self.assertIsNone(rows[0]['last_event'])

    def test_worker_common_sets_finished_at_and_exit_code(self):
        from utils.training.workers import common
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(jobs, 'TRAINING_JOBS_DIR', folder), patch.object(jobs, 'ensure_dirs', lambda: None):
                failed = jobs.create_job('generate', {})
                common.fail(failed, 'bad', code=3)
                st = jobs.read_status(failed)
                self.assertEqual(st['state'], 'failed')
                self.assertEqual(st['exit_code'], 3)
                self.assertIsNotNone(st['finished_at'])
                done = jobs.create_job('generate', {})
                common.mark_done(done, 'out')
                self.assertEqual(jobs.read_status(done)['exit_code'], 0)
                stopped = jobs.create_job('generate', {})
                common.mark_stopped(stopped)
                st = jobs.read_status(stopped)
                self.assertEqual(st['state'], 'stopped')
                self.assertEqual(st['exit_code'], common.STOPPED_EXIT)
                self.assertIsNotNone(st['finished_at'])

    def test_reap_marks_crashed_worker_failed_with_event(self):
        from utils.training import manager as manager_mod
        mgr = manager_mod.TrainingManager()
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(jobs, 'TRAINING_JOBS_DIR', folder), patch.object(jobs, 'ensure_dirs', lambda: None):
                job_id = jobs.create_job('train', {'base_model': 'x'})
                jobs.update_status(job_id, state='running', started_at=1.0)

                class DeadProc:
                    returncode = 3

                    def poll(self):
                        return 3

                mgr._procs[job_id] = DeadProc()
                mgr._reap()
                st = jobs.read_status(job_id)
                self.assertEqual(st['state'], 'failed')
                self.assertEqual(st['exit_code'], 3)
                self.assertIsNotNone(st['finished_at'])
                ev = jobs.read_events(job_id, tail=1)['events'][-1]
                self.assertEqual(ev['type'], 'error')
                self.assertIn('Worker exited (3)', ev['message'])
                self.assertNotIn(job_id, mgr._procs)

    def test_reap_stale_repairs_jobs_left_by_previous_server(self):
        from utils.training import manager as manager_mod
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(jobs, 'TRAINING_JOBS_DIR', folder), patch.object(jobs, 'ensure_dirs', lambda: None), \
                    patch.object(manager_mod, '_pid_alive', lambda pid: False):
                dead = jobs.create_job('train', {'base_model': 'x'})
                jobs.update_status(dead, state='running', pid=999999, started_at=1.0)
                fresh = jobs.create_job('generate', {'teacher_endpoint': 'http://x/v1'})
                old = jobs.create_job('generate', {'teacher_endpoint': 'http://x/v1'})
                jobs.update_status(old, state='queued', created_at=time.time() - 3600)
                mgr = manager_mod.TrainingManager()
                mgr.list_jobs()
                st = jobs.read_status(dead)
                self.assertEqual(st['state'], 'failed')
                self.assertIn('no longer running', st['error'])
                self.assertIsNotNone(st['finished_at'])
                self.assertEqual(jobs.read_events(dead, tail=1)['events'][-1]['type'], 'error')
                st = jobs.read_status(old)
                self.assertEqual(st['state'], 'failed')
                self.assertIn('never started', st['error'])
                self.assertEqual(jobs.read_status(fresh)['state'], 'queued')

    def test_start_job_appends_queued_event(self):
        from utils.training import manager as manager_mod
        mgr = manager_mod.TrainingManager()
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder, tempfile.TemporaryDirectory() as ext:
            data = Path(ext, 'd.jsonl')
            data.write_text('{}\n', encoding='utf-8')
            with patch.object(jobs, 'TRAINING_JOBS_DIR', folder), \
                    patch.object(jobs, 'ensure_dirs', lambda: None), \
                    patch.object(mgr, '_spawn', return_value=object()), \
                    patch.object(manager_mod.runtime, 'probe_missing', return_value=[]):
                job_id = mgr.start_job('train', {'base_model': 'x', 'method': 'qlora',
                                                 'dataset_path': str(data)})
                ev = jobs.read_events(job_id, tail=5)['events']
                self.assertEqual(ev[0]['type'], 'queued')
                self.assertIn('Job created: train · qlora', ev[0]['message'])


    # --- training folder tree + vision jobs ---------------------------------

    def test_tree_list_mkdir_delete(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(storage, 'TRAINING_ROOT', folder):
                for name in ('datasets', 'uploads', 'jobs', 'venv'):
                    (Path(folder) / name).mkdir()
                self.assertEqual(storage.make_folder('datasets/people/target'),
                                 'datasets/people/target')
                self.assertTrue(os.path.isdir(os.path.join(folder, 'datasets', 'people', 'target')))
                (Path(folder) / 'datasets' / 'people' / 'target' / 'photo.jpg').write_bytes(b'x')
                root = storage.list_tree('')
                self.assertEqual(root['path'], '')
                self.assertEqual([e['name'] for e in root['entries']][:2], ['datasets', 'jobs'])
                level = storage.list_tree('datasets/people')
                self.assertEqual([(e['name'], e['kind']) for e in level['entries']], [('target', 'dir')])
                deep = storage.list_tree('datasets/people/target')
                self.assertEqual(deep['entries'][0]['kind'], 'file')
                self.assertEqual(deep['entries'][0]['path'], 'datasets/people/target/photo.jpg')
                for bad in ('../x', '/abs', 'C:/x', 'datasets/../..'):
                    self.assertIsNone(storage.list_tree(bad))
                    with self.assertRaises(ValueError):
                        storage.make_folder(bad)
                with self.assertRaises(ValueError):
                    storage.make_folder('')
                storage.delete_entry('datasets/people')
                self.assertFalse(os.path.exists(os.path.join(folder, 'datasets', 'people')))
                for refused in ('jobs', 'venv', 'datasets/missing'):
                    with self.assertRaises(ValueError):
                        storage.delete_entry(refused)

    def test_tree_rename_and_protected_roots(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(storage, 'TRAINING_ROOT', folder):
                for name in ('datasets', 'uploads', 'jobs', 'venv', 'cache'):
                    (Path(folder) / name).mkdir()
                storage.make_folder('datasets/people/target')
                Path(folder, 'datasets', 'people', 'target', 'a.jpg').write_bytes(b'x')
                res = storage.rename_entry('datasets/people/target', 'subject')
                self.assertEqual(res['new_path'], 'datasets/people/subject')
                self.assertTrue(os.path.isfile(
                    os.path.join(folder, 'datasets', 'people', 'subject', 'a.jpg')))
                res = storage.rename_entry('datasets/people/subject/a.jpg', 'b.jpg')
                self.assertEqual(res['new_path'], 'datasets/people/subject/b.jpg')
                # same name -> no-op; a root-level user folder can be renamed and deleted
                self.assertEqual(storage.rename_entry('datasets/people', 'people')['new_path'],
                                 'datasets/people')
                storage.make_folder('photos')
                self.assertEqual(storage.rename_entry('photos', 'people2')['new_path'], 'people2')
                storage.delete_entry('people2')
                self.assertFalse(os.path.exists(os.path.join(folder, 'people2')))
                # conflicts, invalid names, protected and fixed roots
                storage.make_folder('datasets/other')
                with self.assertRaises(ValueError):
                    storage.rename_entry('datasets/people', 'other')
                for bad in ('', 'a/b', '../x', 'CON', 'a:b'):
                    with self.assertRaises(ValueError):
                        storage.rename_entry('datasets/people', bad)
                for refused in ('datasets', 'uploads', 'jobs', 'venv', 'cache', 'jobs/x'):
                    with self.assertRaises(ValueError):
                        storage.rename_entry(refused, 'new')
                    with self.assertRaises(ValueError):
                        storage.delete_entry(refused)
                self.assertTrue(os.path.isdir(os.path.join(folder, 'datasets')))
                out = handler._run_action('tree_rename',
                                          {'path': 'datasets/people', 'new_name': 'folks'})
                self.assertEqual(out['new_path'], 'datasets/folks')
                bad = handler._run_action('tree_rename', {'path': 'datasets', 'new_name': 'x'})
                self.assertEqual(bad['status'], 400)

    def test_tree_move(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(storage, 'TRAINING_ROOT', folder):
                for name in ('datasets', 'uploads', 'jobs', 'venv', 'cache'):
                    (Path(folder) / name).mkdir()
                storage.make_folder('uploads/people/target')
                Path(folder, 'uploads', 'IMG_1.jpg').write_bytes(b'x')
                res = storage.move_entry('uploads/IMG_1.jpg', 'uploads/people/target')
                self.assertEqual(res['new_path'], 'uploads/people/target/IMG_1.jpg')
                self.assertTrue(os.path.isfile(
                    os.path.join(folder, 'uploads', 'people', 'target', 'IMG_1.jpg')))
                res = storage.move_entry('uploads/people/target', 'uploads')
                self.assertEqual(res['new_path'], 'uploads/target')
                storage.make_folder('uploads/target/sub')
                storage.make_folder('datasets/people')
                for bad in (('uploads/target', 'uploads/target/sub'),   # into itself
                            ('uploads/target', 'uploads/missing'),       # missing dest
                            ('uploads/people', 'jobs'),                  # protected dest
                            ('uploads', 'uploads/people'),               # fixed root source
                            ('../outside', 'uploads'),                   # unsafe source
                            ('uploads/people', 'datasets')):             # name conflict
                    with self.assertRaises(ValueError):
                        storage.move_entry(*bad)
                self.assertEqual(storage.move_entry('uploads/target', 'uploads')['new_path'],
                                 'uploads/target')
                out = handler._run_action('tree_move', {'path': 'uploads/target',
                                                         'dest_folder': 'datasets'})
                self.assertEqual(out['new_path'], 'datasets/target')
                bad_action = handler._run_action('tree_move',
                                                 {'path': 'jobs', 'dest_folder': 'datasets'})
                self.assertEqual(bad_action['status'], 400)

    def test_tree_move_entries_batch(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(storage, 'TRAINING_ROOT', folder):
                for name in ('datasets', 'uploads', 'jobs', 'venv', 'cache'):
                    (Path(folder) / name).mkdir()
                storage.make_folder('uploads/people/target')
                storage.make_folder('uploads/people/sub')
                Path(folder, 'uploads', 'a.jpg').write_bytes(b'x')
                Path(folder, 'uploads', 'b.jpg').write_bytes(b'x')
                Path(folder, 'uploads', 'people', 'sub', 'c.jpg').write_bytes(b'x')
                Path(folder, 'uploads', 'people', 'target', 'a.jpg').write_bytes(b'x')
                res = storage.move_entries(
                    ['uploads/a.jpg', 'uploads/b.jpg', 'uploads/people/sub',
                     'uploads/people/sub/c.jpg', 'uploads/missing.jpg'],
                    'uploads/people/target')
                self.assertEqual([m['path'] for m in res['moved']],
                                 ['uploads/b.jpg', 'uploads/people/sub'])
                self.assertEqual(res['skipped'], ['uploads/people/sub/c.jpg'])
                self.assertEqual([f['path'] for f in res['failed']],
                                 ['uploads/a.jpg', 'uploads/missing.jpg'])
                self.assertTrue(os.path.isfile(
                    os.path.join(folder, 'uploads', 'people', 'target', 'b.jpg')))
                self.assertTrue(os.path.isfile(
                    os.path.join(folder, 'uploads', 'people', 'target', 'sub', 'c.jpg')))
                res = storage.move_entries(['uploads/people/target/b.jpg'],
                                           'uploads/people/target')
                self.assertEqual(res['moved'], [])
                self.assertEqual(res['skipped'], ['uploads/people/target/b.jpg'])
                for bad_paths, bad_dest in (([], 'datasets'),
                                            (['../outside'], 'datasets'),
                                            (['uploads/b.jpg'], 'uploads/missing'),
                                            (['uploads/people/target/b.jpg'], 'jobs')):
                    with self.assertRaises(ValueError):
                        storage.move_entries(bad_paths, bad_dest)
                out = handler._run_action('tree_move_many', {
                    'paths': ['uploads/people/target/b.jpg'], 'dest_folder': 'datasets'})
                self.assertEqual(out['moved'][0]['new_path'], 'datasets/b.jpg')
                bad_action = handler._run_action('tree_move_many', {
                    'paths': ['datasets/b.jpg'], 'dest_folder': 'jobs'})
                self.assertEqual(bad_action['status'], 400)

    def test_tree_mutations_refuse_hostile_requests(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder, \
                tempfile.TemporaryDirectory(dir=scratch) as outside:
            with patch.object(storage, 'TRAINING_ROOT', folder):
                for name in ('datasets', 'uploads', 'jobs', 'venv', 'cache'):
                    (Path(folder) / name).mkdir()
                storage.make_folder('uploads/people')
                Path(folder, 'uploads', 'a.jpg').write_bytes(b'x')
                Path(outside, 'secret.txt').write_text('keep', encoding='utf-8')
                before = sorted(os.listdir(os.path.join(folder, 'uploads')))

                refused = [
                    lambda: storage.move_entry('uploads/a.jpg', '../../outside'),
                    lambda: storage.move_entry('uploads/a.jpg', outside),
                    lambda: storage.move_entry('uploads/a.jpg', 'C:/Windows/Temp'),
                    lambda: storage.move_entry('uploads/a.jpg', '//server/share'),
                    lambda: storage.move_entry('uploads/../uploads/a.jpg', 'datasets'),
                    lambda: storage.move_entry(os.path.join(folder, 'uploads', 'a.jpg'), 'datasets'),
                    lambda: storage.move_entry('uploads/a.jpg', 'jobs'),
                    lambda: storage.move_entry('uploads/a.jpg', 'venv/x'),
                    lambda: storage.move_entry('uploads/a.jpg', 'cache/huggingface'),
                    lambda: storage.move_entry('jobs', 'datasets'),
                    lambda: storage.move_entry('uploads', 'datasets'),
                    lambda: storage.rename_entry('uploads/a.jpg', 'NUL'),
                    lambda: storage.rename_entry('uploads/a.jpg', 'a.jpg:stream'),
                    lambda: storage.rename_entry('uploads/a.jpg', 'a\x00.jpg'),
                    lambda: storage.rename_entry('uploads/a.jpg', 'x' * 256),
                    lambda: storage.rename_entry('uploads/a.jpg', '../escape.jpg'),
                    lambda: storage.make_folder('uploads/../../escape'),
                    lambda: storage.delete_entry('../outside/secret.txt'),
                    lambda: storage.delete_entry(outside),
                ]
                for call in refused:
                    with self.assertRaises(ValueError):
                        call()
                for paths, dest in (('uploads/a.jpg', 'datasets'), ({'x': 1}, 'datasets'),
                                    ([123], 'datasets'), (['uploads/a.jpg'] * 201, 'datasets'),
                                    (['uploads/a.jpg'], '../outside'), (['uploads/a.jpg'], outside),
                                    (['uploads/a.jpg'], 'venv'), (['../a.jpg'], 'datasets'),
                                    ([], 'datasets')):
                    with self.assertRaises(ValueError):
                        storage.move_entries(paths, dest)
                self.assertEqual(sorted(os.listdir(os.path.join(folder, 'uploads'))), before)
                self.assertEqual(os.listdir(outside), ['secret.txt'])
                # A malformed request is a 400 from the handler, never a 500 or a move.
                for action, params in (
                        ('tree_move', {'path': 'uploads/a.jpg', 'dest_folder': outside}),
                        ('tree_move', {'path': 'uploads/a.jpg', 'dest_folder': '../x'}),
                        ('tree_move', {'path': 'uploads/a.jpg', 'dest_folder': ['datasets']}),
                        ('tree_move_many', {'paths': ['uploads/a.jpg'], 'dest_folder': 'jobs'}),
                        ('tree_move_many', {'paths': 'uploads/a.jpg', 'dest_folder': 'datasets'}),
                        ('tree_rename', {'path': 'uploads/a.jpg', 'new_name': 'a/b'}),
                        ('tree_rename', {'path': 'uploads/a.jpg', 'new_name': 'y' * 256})):
                    out = handler._run_action(action, params)
                    self.assertEqual(out.get('status'), 400, (action, params, out))
                self.assertTrue(Path(folder, 'uploads', 'a.jpg').is_file())

    @unittest.skipUnless(os.name == 'nt', 'junction is Windows-only')
    def test_tree_move_refuses_junction_escape(self):
        import _winapi
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder, \
                tempfile.TemporaryDirectory(dir=scratch) as outside:
            link = os.path.join(folder, 'uploads', 'escape')
            try:
                with patch.object(storage, 'TRAINING_ROOT', folder):
                    (Path(folder) / 'uploads').mkdir()
                    Path(folder, 'uploads', 'a.jpg').write_bytes(b'x')
                    Path(outside, 'secret.txt').write_text('keep', encoding='utf-8')
                    _winapi.CreateJunction(outside, link)
                    with self.assertRaises(ValueError):
                        storage.move_entry('uploads/a.jpg', 'uploads/escape')
                    with self.assertRaises(ValueError):
                        storage.delete_entry('uploads/escape/secret.txt')
                    self.assertIsNone(storage.list_tree('uploads/escape'))
                    self.assertEqual(os.listdir(outside), ['secret.txt'])
                    self.assertEqual(sorted(os.listdir(os.path.join(folder, 'uploads'))),
                                     ['a.jpg', 'escape'])
            finally:
                if os.path.exists(link):
                    os.rmdir(link)

    def test_upload_into_folder(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(storage, 'TRAINING_ROOT', folder), \
                    patch.object(storage, 'TRAINING_UPLOADS_DIR', os.path.join(folder, 'uploads')):
                dest = storage.resolve_upload_path('photo.jpg', 'datasets/people')
                self.assertEqual(dest, os.path.join(folder, 'datasets', 'people', 'photo.jpg'))
                self.assertEqual(storage.resolve_upload_path('photo.jpg'),
                                 os.path.join(folder, 'uploads', 'photo.jpg'))
                self.assertIsNone(storage.resolve_upload_path('photo.jpg', '../escape'))
                self.assertIsNone(storage.resolve_upload_path('photo.jpg', 'C:/Windows'))
                upload = handler.Upload({'filename': 'photo.jpg', 'folder': 'datasets/people',
                                         'total_size': 1})
                try:
                    upload.consume({'type': 'training_chunk', 'req_id': 'q',
                                    'data': base64.b64encode(b'z').decode()})
                    res = upload.consume({'type': 'training_upload_end', 'req_id': 'q'})
                finally:
                    upload.close()
                self.assertEqual(res['path'], 'datasets/people/photo.jpg')
                self.assertTrue(os.path.isfile(dest))

    def test_media_overview_lists_images_and_videos(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(storage, 'TRAINING_ROOT', folder):
                people = Path(folder, 'datasets', 'people')
                people.mkdir(parents=True)
                (people / 'a.jpg').write_bytes(b'1')
                (people / 'b.png').write_bytes(b'2')
                (people / 'c.jfif').write_bytes(b'2')
                (Path(folder, 'uploads')).mkdir()
                (Path(folder, 'uploads', 'clip.mp4')).write_bytes(b'3')
                (Path(folder, 'jobs')).mkdir()
                (Path(folder, 'jobs', 'ignored.jpg')).write_bytes(b'4')
                # .jfif/.jpe are JPEG files: the counter and the vision workers must agree on them.
                from utils.training.workers import vision_common
                self.assertEqual(vision_common.IMAGE_EXT, storage.MEDIA_IMAGE_EXT)
                self.assertIn('.jfif', vision_common.IMAGE_EXT)
                media = storage.media_overview()
                self.assertEqual(media['folders'], [{'path': 'datasets/people', 'images': 3}])
                self.assertEqual([v['path'] for v in media['videos']], ['uploads/clip.mp4'])
                self.assertEqual(handler._run_action('tree_media', {})['videos'][0]['path'],
                                 'uploads/clip.mp4')

    def test_vision_kinds_wired(self):
        from utils.training import manager as manager_mod
        self.assertIn('vision_train', manager_mod._WORKER_MODULES)
        self.assertIn('vision_run', manager_mod._WORKER_MODULES)
        self.assertEqual(manager_mod._default_job_name(
            'vision_train', {'reference_dir': 'datasets/people/target'}), 'vision_train-target')
        self.assertEqual(jobs.job_subject('vision_train',
                                          {'reference_dir': 'datasets/people/target'}), 'target')
        self.assertEqual(jobs.job_subject('vision_run', {'vision_job': '20261216_a_abcdef12'}),
                         '20261216_a_abcdef12')

    def test_vision_inputs_and_runtime_gate(self):
        from utils.training import manager as manager_mod
        mgr = manager_mod.TrainingManager()
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            with patch.object(storage, 'TRAINING_ROOT', folder):
                with self.assertRaises(ValueError) as ctx:
                    mgr._normalize_config({'reference_dir': 'datasets/missing'})
                self.assertIn('Folder not found', str(ctx.exception))
                with self.assertRaises(ValueError) as ctx:
                    mgr._normalize_config({'video_path': 'uploads/none.mp4'})
                self.assertIn('Video not found', str(ctx.exception))
        with patch.object(manager_mod.runtime, 'probe_missing', return_value=['torch']), \
                patch.object(manager_mod.runtime, 'maybe_autostart', lambda missing=None: None):
            with self.assertRaises(ValueError) as ctx:
                mgr.start_job('vision_run', {})
        self.assertIn('Training runtime not ready', str(ctx.exception))

    def test_vision_start_adds_ultralytics_requirement(self):
        from utils.training import manager as manager_mod
        mgr = manager_mod.TrainingManager()
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            Path(folder, 'datasets', 'people').mkdir(parents=True)
            with patch.object(storage, 'TRAINING_ROOT', folder), \
                    patch.object(jobs, 'TRAINING_JOBS_DIR', os.path.join(folder, 'jobs')), \
                    patch.object(jobs, 'ensure_dirs', lambda: None), \
                    patch.object(mgr, '_spawn', return_value=object()), \
                    patch.object(manager_mod.runtime, 'probe_missing', return_value=[]):
                job_id = mgr.start_job('vision_train', {'reference_dir': 'datasets/people'})
                self.assertRegex(job_id, r'^\d{8}_vision-train-people_[0-9a-f]{8}$')
                reqs = Path(folder, 'jobs', job_id, 'requirements.txt').read_text(
                    encoding='utf-8').split()
                self.assertIn('ultralytics', reqs)
                for base in runtime.RUNTIME_MANIFEST['requirements']:
                    self.assertIn(base, reqs)
                cfg = jobs.read_config(job_id)
                self.assertTrue(cfg['reference_dir'].endswith(os.path.join('datasets', 'people')))


    def test_download_supports_byte_range(self):
        scratch = ROOT / '.temp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            Path(folder, 'uploads').mkdir()
            Path(folder, 'uploads', 'clip.mp4').write_bytes(b'0123456789')
            with patch.object(storage, 'TRAINING_ROOT', folder):
                ws = Socket()
                asyncio.run(handler._handle_training_download(
                    ws, {'req_id': 'd', 'folder': 'uploads', 'filename': 'clip.mp4',
                         'offset': 3, 'limit': 4}, {'role': 'admin'}))
                begin = ws.sent[0]
                self.assertEqual(begin['total_size'], 4)
                self.assertEqual(begin['file_size'], 10)
                data = b''.join(base64.b64decode(f['data']) for f in ws.sent
                                if f['type'] == 'training_chunk')
                self.assertEqual(data, b'3456')
                self.assertEqual(ws.sent[-1]['type'], 'training_download_end')

                ws = Socket()
                asyncio.run(handler._handle_training_download(
                    ws, {'req_id': 'd', 'folder': 'uploads', 'filename': 'clip.mp4',
                         'offset': 50}, {'role': 'admin'}))
                self.assertEqual(ws.sent[0]['type'], 'training_error')
                self.assertIn('Range not satisfiable', ws.sent[0]['message'])

    def test_router_range_header_parser(self):
        import importlib.util as iu
        import types as _types
        pkg_dir = ROOT / 'CLIENT' / 'app' / 'routers' / 'training'
        pkg = _types.ModuleType('_training_router_pkg')
        pkg.__path__ = [str(pkg_dir)]
        sys.modules['_training_router_pkg'] = pkg
        try:
            spec = iu.spec_from_file_location('_training_router_pkg.ws_transport',
                                              pkg_dir / 'ws_transport.py')
            ws_t = iu.module_from_spec(spec)
            sys.modules[spec.name] = ws_t
            spec.loader.exec_module(ws_t)
            spec = iu.spec_from_file_location(
                '_training_router_pkg', pkg_dir / '__init__.py',
                submodule_search_locations=[str(pkg_dir)])
            mod = iu.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
            parse = mod._parse_range_header
            self.assertEqual(parse('bytes=0-'), (0, None))
            self.assertEqual(parse('bytes=100-199'), (100, 100))
            self.assertIsNone(parse('bytes=-500'))
            self.assertIsNone(parse(''))
            self.assertIsNone(parse('bytes=9-3'))
        finally:
            for name in ('_training_router_pkg', '_training_router_pkg.ws_transport'):
                sys.modules.pop(name, None)


if __name__ == '__main__':
    unittest.main()
