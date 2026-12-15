"""M3: coherent timeouts - the chat stream has a real watchdog, not one 9300 s ws.recv().

Pinned here:
  - silence while WAITING for the SERVER to start answering -> StreamStalledError(phase='wait')
  - silence BETWEEN frames after the answer started -> StreamStalledError(phase='idle')
  - a queue_status frame does NOT end the wait phase; queue_start / content do
  - every frame resets the idle timer (steady streaming never trips the watchdog)
  - provider._timeout stays the hard ceiling for the whole call
  - the transports re-raise StreamStalledError BEFORE their connect-timeout mapping
  - the persistent channel drops its socket on a stall
  - call_provider_with_retry retries the SAME request once on a stall, then raises
  - CLIENT config: AGENTIC_ITERATION_TIMEOUT_SEC is gone, PROVIDER_STREAM_* exist
  - python_exec: timeout is capped by FILE_EXEC_MAX_TIMEOUT (server SoT + client mirror)
"""

import ast
import asyncio
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path

from _client_imports import client_import_root

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "CLIENT"
COOLEMS = CLIENT / "app" / "providers" / "coolems_client"


class _FakeTokenStats:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _SilentWS:
    """Accepts sends, never delivers a frame."""

    def __init__(self):
        self.sent = []
        self.closed = False

    async def send(self, text):
        self.sent.append(json.loads(text))

    async def recv(self):
        await asyncio.Event().wait()      # never completes

    async def close(self):
        self.closed = True


class _AuthSilentWS(_SilentWS):
    """Answers the auth frame (auth_ok), then stays silent for the request."""

    def __init__(self):
        super().__init__()
        self._q = asyncio.Queue()

    async def send(self, text):
        frame = json.loads(text)
        self.sent.append(frame)
        if frame.get("type") == "auth":
            self._q.put_nowait(json.dumps({"type": "auth_ok", "protocol_version": 5}))

    async def recv(self):
        return await self._q.get()


class _ScriptedWS(_SilentWS):
    """Socket fed by the test via push(frame)."""

    def __init__(self):
        super().__init__()
        self._q = asyncio.Queue()

    def push(self, frame):
        self._q.put_nowait(json.dumps(frame))

    async def recv(self):
        return await self._q.get()


class _Provider:
    handshake_timeout = 5
    max_msg_size = 16 * 1024 * 1024
    heartbeat_interval = 30
    ping_timeout = 10

    def __init__(self, *, total=60.0, wait=5.0, idle=5.0):
        self._timeout = total
        self.stream_wait_timeout = wait
        self.stream_idle_timeout = idle

    def _get_ws_candidates(self):
        return [("wss://x", None)]

    def _load_api_key(self):
        return "key"


class _ClientCase(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        ts = types.ModuleType("app.providers.token_stats")
        ts.TokenStats = _FakeTokenStats
        sys.modules["app.providers.token_stats"] = ts
        from app.providers.coolems_client import stream_core
        self.sc = stream_core

    def tearDown(self):
        self._scope.__exit__(None, None, None)

    def _run(self, provider, ws, conv="c1"):
        return asyncio.run(self.sc.stream_chat_request(
            provider, ws, model="m", messages=[{"role": "user", "content": "hi"}],
            ui_websocket=None, conv_id=conv))


class WatchdogPhaseTests(_ClientCase):
    def test_wait_phase_stall(self):
        ws = _SilentWS()
        with self.assertRaises(self.sc.StreamStalledError) as ctx:
            self._run(_Provider(total=60, wait=0.05, idle=5), ws)
        err = ctx.exception
        self.assertIsInstance(err, TimeoutError)
        self.assertEqual(err.phase, "wait")
        self.assertIn("never started answering", str(err))
        self.assertEqual(len([f for f in ws.sent if f.get("type") == "request"]), 1)

    def test_idle_phase_stall_after_answer_started(self):
        ws = _ScriptedWS()
        ws.push({"type": "queue_start"})
        with self.assertRaises(self.sc.StreamStalledError) as ctx:
            self._run(_Provider(total=60, wait=5, idle=0.05), ws)
        self.assertEqual(ctx.exception.phase, "idle")
        self.assertIn("stopped answering mid-stream", str(ctx.exception))

    def test_queue_status_does_not_end_the_wait_phase(self):
        ws = _ScriptedWS()
        ws.push({"type": "queue_status", "position": 2})
        with self.assertRaises(self.sc.StreamStalledError) as ctx:
            self._run(_Provider(total=60, wait=0.05, idle=5), ws)
        self.assertEqual(ctx.exception.phase, "wait")

    def test_frames_reset_the_idle_timer(self):
        ws = _ScriptedWS()

        async def scenario():
            async def feeder():
                for chunk in ("a", "b"):
                    await asyncio.sleep(0.08)
                    ws.push({"type": "content", "content": chunk})
                await asyncio.sleep(0.08)
                ws.push({"type": "response", "content": "ab"})
                ws.push({"type": "done"})

            task = asyncio.create_task(feeder())
            try:
                return await self.sc.stream_chat_request(
                    _Provider(total=60, wait=5, idle=0.15), ws, model="m",
                    messages=[{"role": "user", "content": "hi"}], ui_websocket=None, conv_id="c1")
            finally:
                await task

        text, _ = asyncio.run(scenario())
        self.assertEqual(text, "ab")     # 3 gaps of 0.08s, total 0.24s > 0.15s: no stall

    def test_overall_budget_is_the_hard_ceiling(self):
        with self.assertRaises(self.sc.StreamStalledError) as ctx:
            self._run(_Provider(total=0.05, wait=5, idle=5), _SilentWS())
        self.assertIn("overall budget", str(ctx.exception))


class PersistentChannelStallTests(_ClientCase):
    def test_channel_drops_its_socket_on_a_stall(self):
        from app.providers.coolems_client import chat_channel
        provider, ws = _Provider(total=60, wait=0.05, idle=0.05), _AuthSilentWS()

        async def fake_open(candidates, **kwargs):
            return ws, "wss://x"

        orig = (chat_channel.open_with_failover, chat_channel._check_protocol,
                chat_channel.apply_auth_info)
        chat_channel.open_with_failover = fake_open
        chat_channel._check_protocol = lambda *a, **k: None
        chat_channel.apply_auth_info = lambda *a, **k: None
        try:
            with self.assertRaises(self.sc.StreamStalledError) as ctx:
                asyncio.run(chat_channel.chat_stream_direct_persistent(
                    provider, "m", [{"role": "user", "content": "1"}], None, conv_id="c1"))
            self.assertEqual(ctx.exception.phase, "wait")     # NOT mapped to "connect timeout"
            ch = chat_channel._channels[(id(provider), "c1")]
            self.assertIsNone(ch._ws)                          # next request reconnects fresh
            self.assertTrue(ws.closed)
        finally:
            (chat_channel.open_with_failover, chat_channel._check_protocol,
             chat_channel.apply_auth_info) = orig
            chat_channel._channels.clear()


class ProviderCallStallRetryTests(_ClientCase):
    def test_stall_is_retried_once_then_raises(self):
        import logic.provider_call as pc
        from app.providers.coolems_client.errors import StreamStalledError

        class _WS:
            def __init__(self):
                self.sent = []

            async def send_text(self, t):
                self.sent.append(json.loads(t))

        class _Prov:
            name = "coolems_client"

            def __init__(self, fail_times):
                self.calls = 0
                self.fail_times = fail_times

            async def chat_stream(self, *a, **k):
                self.calls += 1
                if self.calls <= self.fail_times:
                    raise StreamStalledError("stalled", phase="idle", seconds=1.0)
                return "answer", None

        class _Cfg:
            model = "m"
            temperature = 0.7
            enable_thinking = False
            conversation_id = "c1"
            ollama_tools = None
            stop_event = None

            def __init__(self, fail_times):
                self.websocket = _WS()
                self.provider = _Prov(fail_times)

        cfg = _Cfg(fail_times=1)
        result, _ = asyncio.run(pc.call_provider_with_retry(cfg, [{"role": "user", "content": "x"}]))
        self.assertEqual(result, "answer")
        self.assertEqual(cfg.provider.calls, 2)
        self.assertTrue(any("retrying" in f.get("content", "").lower() for f in cfg.websocket.sent))

        cfg2 = _Cfg(fail_times=5)
        with self.assertRaises(StreamStalledError):
            asyncio.run(pc.call_provider_with_retry(cfg2, [{"role": "user", "content": "x"}]))
        self.assertEqual(cfg2.provider.calls, 2)


def _dfs(node):
    yield node
    for child in ast.iter_child_nodes(node):
        yield from _dfs(child)


class WrapperOrderTests(unittest.TestCase):
    """The stall error must survive the transports' connect-timeout mapping."""

    def _handlers(self, path, fn_name):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.AsyncFunctionDef) and n.name == fn_name)
        return [ast.unparse(h.type) for h in _dfs(fn)
                if isinstance(h, ast.ExceptHandler) and h.type is not None]

    def test_stream_wrappers_keep_the_stall_error(self):
        for path, fn in (
            (COOLEMS / "direct_mode.py", "chat_stream_direct_websocket"),
            (COOLEMS / "relay_mode.py", "chat_stream_websocket"),
            (COOLEMS / "chat_channel.py", "chat_stream_direct_persistent"),
        ):
            names = self._handlers(path, fn)
            self.assertIn("StreamStalledError", names, f"{fn} must handle StreamStalledError")
            self.assertLess(names.index("StreamStalledError"), names.index("asyncio.TimeoutError"),
                            f"{fn}: the stall must be handled before the connect-timeout mapping")


# ---------------------------------------------------------------------------
# Config / constant checks (AST only, no imports)
# ---------------------------------------------------------------------------

def _annotated_constant(path, name):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.iter_child_nodes(tree):
        if (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                and node.target.id == name and node.value is not None):
            return ast.literal_eval(node.value)
    return None


class TimeoutConfigTests(unittest.TestCase):
    CFG = CLIENT / "client_config" / "config.py"

    def test_dead_iteration_timeout_is_gone(self):
        self.assertIsNone(_annotated_constant(self.CFG, "AGENTIC_ITERATION_TIMEOUT_SEC"))
        self.assertNotIn("AGENTIC_ITERATION_TIMEOUT_SEC",
                         (CLIENT / "client_config" / "__init__.py").read_text(encoding="utf-8"))

    def test_watchdog_constants_exist_and_are_ordered(self):
        wait = _annotated_constant(self.CFG, "PROVIDER_STREAM_WAIT_TIMEOUT_SEC")
        idle = _annotated_constant(self.CFG, "PROVIDER_STREAM_IDLE_TIMEOUT_SEC")
        total = _annotated_constant(self.CFG, "PROVIDER_DEFAULT_TIMEOUT")
        self.assertEqual(wait, 1800)
        self.assertEqual(idle, 900)
        self.assertLess(idle, wait)
        self.assertLess(wait, total)

    def test_stream_core_no_longer_waits_the_whole_provider_budget(self):
        src = (COOLEMS / "stream_core.py").read_text(encoding="utf-8")
        self.assertNotIn("wait_timeout = provider._timeout", src)
        self.assertIn("StreamStalledError", src)

    def test_file_exec_max_timeout_is_a_mirrored_constant(self):
        server = _annotated_constant(ROOT / "config" / "config.py", "FILE_EXEC_MAX_TIMEOUT")
        client = _annotated_constant(self.CFG, "FILE_EXEC_MAX_TIMEOUT")
        self.assertIsNotNone(server)
        self.assertEqual(server, client)
        self.assertLess(server, 86400)


class PythonExecTimeoutCapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "pyexec_watchdog_under_test", ROOT / "tools" / "exec_tools" / "python_exec.py")
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_over_cap_is_rejected(self):
        value, err = self.mod._coerce_timeout(self.mod.FILE_EXEC_MAX_TIMEOUT + 1)
        self.assertIsNone(value)
        self.assertIn("too large", err)
        self.assertIn(str(int(self.mod.FILE_EXEC_MAX_TIMEOUT)), err)

    def test_cap_value_and_default_are_accepted(self):
        self.assertEqual(self.mod._coerce_timeout(self.mod.FILE_EXEC_MAX_TIMEOUT)[0],
                         float(self.mod.FILE_EXEC_MAX_TIMEOUT))
        self.assertEqual(self.mod._coerce_timeout(None)[0], float(self.mod.FILE_EXEC_TIMEOUT))

    def test_shipped_to_client_tools(self):
        src = (ROOT / "app" / "providers" / "coolems" / "tool_scanner" /
               "config_constants.py").read_text(encoding="utf-8")
        self.assertIn("'FILE_EXEC_MAX_TIMEOUT'", src)

    def test_schema_description_states_the_cap(self):
        desc = self.mod.__tool_description__["function"]["parameters"]["properties"]["timeout"]["description"]
        self.assertIn(str(int(self.mod.FILE_EXEC_MAX_TIMEOUT)), desc)


if __name__ == "__main__":
    unittest.main()
