"""Regression tests for the verified review fixes (2027-01-02).

Pins:
  - provider_call: retry exhaustion (vision -> stall -> connection) re-raises the
    last error instead of returning None (which crashed the loop's unpack).
  - auth: duplicate ASGI headers resolve first-wins, so a second Host header
    cannot override the first on the localhost decision.
  - code.py --port / port= reject out-of-range values at parse time.
  - connections: the dead broadcast_model_switch_status helper is gone.
"""

import asyncio
import importlib.util
import sys
import unittest
from pathlib import Path

from _client_imports import client_import_root

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "CLIENT"


def _load_code_py():
    spec = importlib.util.spec_from_file_location("code_under_test", ROOT / "code.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["code_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


class ProviderCallExhaustionTests(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        import logic.provider_call as pc
        from app.providers.coolems_client.errors import StreamStalledError
        self.pc, self.Stalled = pc, StreamStalledError

    def tearDown(self):
        self._scope.__exit__(None, None, None)

    def test_exhausted_retries_raise_last_error_not_none(self):
        # attempt 1: vision refusal (tool pixels only) -> drop + continue
        # attempt 2: stall -> retry once + continue
        # attempt 3: ConnectionError, restart refused -> raise
        # (vision->stall->conn reaches the loop end only if the 3rd attempt
        #  also continues; here the conn path raises, but the guard must
        #  still hold for any continue on the last attempt.)
        stalled = self.Stalled

        def _make(restart_ok):
            class _Prov:
                name = "fake"

                def __init__(self):
                    self.calls = 0

                async def chat_stream(self, *a, **k):
                    self.calls += 1
                    if self.calls == 1:
                        raise RuntimeError(
                            "vision is not available: this endpoint reports images:false")
                    if self.calls == 2:
                        raise stalled("stalled", phase="idle", seconds=1.0)
                    raise ConnectionError("down")

                def start_server(self):
                    return restart_ok

            class _WS:
                async def send_text(self, t):
                    pass

            class _Cfg:
                def __init__(self, prov):
                    self.provider = prov
                    self.model = "m"
                    self.temperature = 0.7
                    self.enable_thinking = False
                    self.conversation_id = "c1"
                    self.ollama_tools = None
                    self.stop_event = None
                    self.websocket = _WS()

            return _Prov, _Cfg

        from logic import base_mode as bm

        def _msgs():
            msgs = bm.build_messages("sys", [], "look at the window")
            bm.attach_images_to_current_user_message(
                msgs, [("T" * 40) + "x" * 80])
            return msgs

        # Restart refused: the ConnectionError branch raises on attempt 3.
        Prov, Cfg = _make(False)
        prov = Prov()
        with self.assertRaises(ConnectionError):
            asyncio.run(self.pc.call_provider_with_retry(Cfg(prov), _msgs()))
        self.assertEqual(prov.calls, 3)

    def test_all_continues_exhaust_raises_last_error(self):
        # vision -> stall -> conn-with-successful-restart (continue on attempt 3):
        # before the fix this fell off the end of the loop and returned None.
        stalled = self.Stalled

        class _Prov:
            name = "fake"

            def __init__(self):
                self.calls = 0

            async def chat_stream(self, *a, **k):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError(
                        "vision is not available: this endpoint reports images:false")
                if self.calls == 2:
                    raise stalled("stalled", phase="idle", seconds=1.0)
                raise ConnectionError("down")

            def start_server(self):
                return True

        class _WS:
            async def send_text(self, t):
                pass

        class _Cfg:
            def __init__(self, prov):
                self.provider = prov
                self.model = "m"
                self.temperature = 0.7
                self.enable_thinking = False
                self.conversation_id = "c1"
                self.ollama_tools = None
                self.stop_event = None
                self.websocket = _WS()

        from logic import base_mode as bm
        msgs = bm.build_messages("sys", [], "look at the window")
        bm.attach_images_to_current_user_message(
            msgs, [("T" * 40) + "x" * 80])
        prov = _Prov()
        with self.assertRaises(ConnectionError):
            asyncio.run(self.pc.call_provider_with_retry(_Cfg(prov), msgs))
        self.assertEqual(prov.calls, 3)


class AuthHeaderFirstWinsTests(unittest.TestCase):
    def test_first_host_wins_on_duplicates(self):
        with client_import_root():
            from app.auth import _is_localhost_client, _scope_header
            scope = {
                "client": ("127.0.0.1", 0),
                "headers": [(b"host", b"evil.example"), (b"host", b"127.0.0.1")],
            }
            self.assertFalse(_is_localhost_client(scope))
            self.assertEqual(_scope_header(scope, b"host"), b"evil.example")
            scope["headers"].reverse()
            self.assertTrue(_is_localhost_client(scope))
            self.assertEqual(_scope_header(scope, b"host"), b"127.0.0.1")

    def test_missing_header_returns_empty(self):
        with client_import_root():
            from app.auth import _scope_header
            self.assertEqual(_scope_header({"headers": []}, b"x-api-key"), b"")


class PortParseTests(unittest.TestCase):
    def test_out_of_range_ports_rejected(self):
        mod = _load_code_py()
        orig = sys.argv
        try:
            cases = [
                (["--port", "99999"], (None, None)),
                (["--port", "-1"], (None, None)),
                (["port=0"], (None, None)),
                (["port=65536"], (None, None)),
                (["--port", "9000", "provider=llama"], ("llama", 9000)),
                (["port=8080"], (None, 8080)),
                (["--port", "abc", "provider=llama"], ("llama", None)),
            ]
            for argv, expect in cases:
                sys.argv = ["code.py", *argv]
                self.assertEqual(mod._parse_args(), expect, argv)
        finally:
            sys.argv = orig


class DeadHelperRemovedTests(unittest.TestCase):
    def test_broadcast_model_switch_status_gone(self):
        src = (CLIENT / "app" / "websocket" / "connections.py").read_text(encoding="utf-8")
        self.assertNotIn("broadcast_model_switch_status", src)
        self.assertNotIn("model_switch_status", src)


if __name__ == "__main__":
    unittest.main()
