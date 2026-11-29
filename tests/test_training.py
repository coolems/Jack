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


if __name__ == '__main__':
    unittest.main()
