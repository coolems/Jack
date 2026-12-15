"""H1: one persistent authenticated direct-WS socket per conversation.

Every model call used to open a fresh TLS + WebSocket connection with a full auth
handshake (30 iterations = 30 handshakes). chat_channel keeps ONE authenticated direct
socket per (provider, conversation) and sends the next request on it.

Pinned here:
  - sequential requests reuse ONE socket (connect + auth happen once);
  - a failure during a request drops the socket, the next request reconnects;
  - a busy conversation (request in flight) falls back to the one-shot transport;
  - a SERVER that refuses the persistent connection (auth error / limit) falls back to
    the one-shot transport (profile max_connections behaves exactly as before);
  - stop on a persistent socket sends "stop" WITHOUT closing; the SERVER's terminal
    frame keeps the socket reusable; no terminal frame within the grace -> socket dropped;
  - pool pruning: idle TTL, LRU cap, retire (settings change), close (shutdown);
  - wrapper error mapping mirrors direct_mode (BackendUnavailableError never flattened);
  - the frame loop lives once in stream_core (direct_mode / relay_mode delegate to it).
"""

import asyncio
import json
import sys
import types
import unittest
from pathlib import Path

from _client_imports import client_import_root

CLIENT = Path(__file__).resolve().parents[1] / "CLIENT"


class _FakeTokenStats:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _FakeWS:
    """Scripted server socket: each request pops its scripted frames; recv() awaits."""

    def __init__(self):
        self.sent = []
        self.closed = False
        self.scripts = []          # list of frame lists, one per request
        self.auth_frames = []      # auth_ok frames (one per connection)
        self.on_client_frame = None
        self._queue = asyncio.Queue()

    def queue_request(self, frames):
        self.scripts.append(list(frames))

    def push(self, frame):
        self._queue.put_nowait(json.dumps(frame))

    async def send(self, text):
        frame = json.loads(text)
        self.sent.append(frame)
        if frame.get("type") == "auth":
            auth = self.auth_frames.pop(0) if self.auth_frames else {
                "type": "auth_ok", "protocol_version": 5, "context_window": 131072}
            self.push(auth)
        elif frame.get("type") == "request":
            for f in self.scripts.pop(0):
                self.push(f)
        if self.on_client_frame is not None:
            self.on_client_frame(frame)

    async def recv(self):
        return await self._queue.get()

    async def close(self):
        self.closed = True


class _UIWS:
    def __init__(self):
        self.sent = []

    async def send_text(self, text):
        self.sent.append(json.loads(text))


class _Provider:
    max_msg_size = 16 * 1024 * 1024
    heartbeat_interval = 30
    ping_timeout = 20
    handshake_timeout = 5
    _timeout = 5

    def __init__(self):
        self.connects = 0
        self.ws = _FakeWS()

    def _get_ws_candidates(self):
        return [("wss://x", None)]

    def _load_api_key(self):
        return "key"


def _ok_frames(text="hello"):
    return [{"type": "content", "content": text},
            {"type": "response", "content": text},
            {"type": "token_stats", "prompt_tokens": 3, "generated_tokens": 2},
            {"type": "done"}]


class _ClientCase(unittest.TestCase):
    """Imports the CLIENT tree inside client_import_root() and patches the transport."""

    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        # TokenStats is delivered from the SERVER at runtime; stand in for it here.
        ts = types.ModuleType("app.providers.token_stats")
        ts.TokenStats = _FakeTokenStats
        sys.modules["app.providers.token_stats"] = ts

        from app.providers.coolems_client import chat_channel, stream_core
        self.cc = chat_channel
        self.sc = stream_core
        self.provider = _Provider()
        self._orig_open = chat_channel.open_with_failover
        self._orig_check = chat_channel._check_protocol
        self._orig_apply = chat_channel.apply_auth_info

        async def fake_open(candidates, **kwargs):
            self.provider.connects += 1
            return self.provider.ws, "wss://x"

        chat_channel.open_with_failover = fake_open
        chat_channel._check_protocol = lambda *a, **k: None
        chat_channel.apply_auth_info = lambda *a, **k: None

    def tearDown(self):
        self.cc.open_with_failover = self._orig_open
        self.cc._check_protocol = self._orig_check
        self.cc.apply_auth_info = self._orig_apply
        self.cc._channels.clear()
        self._scope.__exit__(None, None, None)

    def run_async(self, coro):
        return asyncio.run(coro)


class ReuseTests(_ClientCase):
    def test_sequential_requests_reuse_one_socket(self):
        p, ui = self.provider, _UIWS()
        p.ws.queue_request(_ok_frames("a"))
        p.ws.queue_request(_ok_frames("b"))

        async def scenario():
            r1 = await self.cc.chat_stream_direct_persistent(p, "m", [{"role": "user", "content": "1"}], ui, conv_id="c1")
            r2 = await self.cc.chat_stream_direct_persistent(p, "m", [{"role": "user", "content": "2"}], ui, conv_id="c1")
            return r1, r2

        (t1, _), (t2, _) = self.run_async(scenario())
        self.assertEqual((t1, t2), ("a", "b"))
        self.assertEqual(p.connects, 1)                      # ONE connect + auth for both
        auths = [f for f in p.ws.sent if f.get("type") == "auth"]
        reqs = [f for f in p.ws.sent if f.get("type") == "request"]
        self.assertEqual((len(auths), len(reqs)), (1, 2))
        self.assertEqual(reqs[1]["conv_id"], "c1")
        self.assertEqual([f["content"] for f in ui.sent if f["type"] == "content"], ["a", "b"])

    def test_failure_drops_socket_and_next_request_reconnects(self):
        p, ui = self.provider, _UIWS()
        p.ws.queue_request([{"type": "error", "message": "boom"}])   # RuntimeError
        p.ws.queue_request(_ok_frames("ok"))

        async def scenario():
            with self.assertRaises(RuntimeError):
                await self.cc.chat_stream_direct_persistent(p, "m", [{"role": "user", "content": "1"}], ui, conv_id="c1")
            self.assertTrue(p.ws.closed)
            return await self.cc.chat_stream_direct_persistent(p, "m", [{"role": "user", "content": "2"}], ui, conv_id="c1")

        text, _ = self.run_async(scenario())
        self.assertEqual(text, "ok")
        self.assertEqual(p.connects, 2)

    def test_conversations_get_their_own_sockets(self):
        p, ui = self.provider, _UIWS()
        p.ws.queue_request(_ok_frames("a"))
        p.ws.queue_request(_ok_frames("b"))

        async def scenario():
            await self.cc.chat_stream_direct_persistent(p, "m", [{"role": "user", "content": "1"}], ui, conv_id="c1")
            await self.cc.chat_stream_direct_persistent(p, "m", [{"role": "user", "content": "2"}], ui, conv_id="c2")

        self.run_async(scenario())
        self.assertEqual(p.connects, 2)
        self.assertEqual(len(self.cc._channels), 2)


class FallbackTests(_ClientCase):
    def _patch_one_shot(self, calls):
        import app.providers.coolems_client.direct_mode as dm

        async def fake_one_shot(provider, model, messages, websocket, temperature, enable_thinking,
                                conv_id, tools, stop_event):
            calls.append(conv_id)
            return "one-shot", None

        self._orig_one_shot = dm.chat_stream_direct_websocket
        dm.chat_stream_direct_websocket = fake_one_shot
        self.addCleanup(lambda: setattr(dm, "chat_stream_direct_websocket", self._orig_one_shot))

    def test_idle_channel_is_reused_not_one_shot(self):
        p, ui = self.provider, _UIWS()
        p.ws.queue_request(_ok_frames("first"))
        p.ws.queue_request(_ok_frames("second"))
        calls = []
        self._patch_one_shot(calls)

        async def scenario():
            ch = await self.cc.acquire_chat_channel(p, "c1")
            await ch.stream("m", [{"role": "user", "content": "1"}], ui)
            return await self.cc.chat_stream_direct_persistent(
                p, "m", [{"role": "user", "content": "2"}], ui, conv_id="c1")

        text, _ = self.run_async(scenario())
        self.assertEqual(text, "second")
        self.assertEqual(calls, [])
        self.assertEqual(p.connects, 1)

    def test_busy_channel_raises_channel_busy_and_wrapper_uses_one_shot(self):
        p, ui = self.provider, _UIWS()
        calls = []
        self._patch_one_shot(calls)

        async def scenario():
            ch = await self.cc.acquire_chat_channel(p, "c1")
            await ch._lock.acquire()          # simulate a request in flight on c1
            try:
                with self.assertRaises(self.cc.ChannelBusy):
                    await ch.stream("m", [{"role": "user", "content": "1"}], ui)
                return await self.cc.chat_stream_direct_persistent(
                    p, "m", [{"role": "user", "content": "2"}], ui, conv_id="c1")
            finally:
                ch._lock.release()

        text, _ = self.run_async(scenario())
        self.assertEqual(text, "one-shot")
        self.assertEqual(calls, ["c1"])

    def test_auth_rejected_falls_back_to_one_shot(self):
        p, ui = self.provider, _UIWS()
        p.ws.auth_frames = [{"type": "error", "message": "Connection limit reached (2/2)."}]
        calls = []
        self._patch_one_shot(calls)

        text, _ = self.run_async(self.cc.chat_stream_direct_persistent(
            p, "m", [{"role": "user", "content": "1"}], ui, conv_id="c1"))
        self.assertEqual(text, "one-shot")
        self.assertEqual(calls, ["c1"])
        self.assertTrue(p.ws.closed)          # refused socket was closed


class StopTests(_ClientCase):
    def test_stop_sends_stop_frame_without_closing_and_keeps_socket(self):
        p, ui = self.provider, _UIWS()
        stop_event = asyncio.Event()
        # The terminal frame arrives only once the SERVER sees the "stop" frame.
        p.ws.queue_request([])

        def on_frame(frame):
            if frame.get("type") == "stop":
                p.ws.push({"type": "done"})
        p.ws.on_client_frame = on_frame

        async def scenario():
            async def press_stop():
                await asyncio.sleep(0.05)
                stop_event.set()
            asyncio.get_running_loop().create_task(press_stop())
            with self.assertRaises(self.sc.UserCancelled) as ctx:
                await self.cc.chat_stream_direct_persistent(
                    p, "m", [{"role": "user", "content": "1"}], ui, conv_id="c1", stop_event=stop_event)
            return ctx.exception

        err = self.run_async(scenario())
        self.assertTrue(err.socket_clean)
        self.assertFalse(p.ws.closed)                                  # NOT closed
        self.assertIn({"type": "stop", "conv_id": "c1"}, p.ws.sent)   # stop frame sent
        # the socket is still the channel's socket -> next request reuses it
        ch = self.cc._channels[(id(p), "c1")]
        self.assertIs(ch._ws, p.ws)

    def test_stop_without_terminal_frame_drops_socket(self):
        p, ui = self.provider, _UIWS()
        stop_event = asyncio.Event()
        p.ws.queue_request([])     # server stays silent forever

        async def scenario():
            async def press_stop():
                await asyncio.sleep(0.05)
                stop_event.set()
            asyncio.get_running_loop().create_task(press_stop())
            orig = self.sc.STOP_GRACE_SEC
            self.sc.STOP_GRACE_SEC = 0.15
            try:
                with self.assertRaises(self.sc.UserCancelled) as ctx:
                    await self.cc.chat_stream_direct_persistent(
                        p, "m", [{"role": "user", "content": "1"}], ui, conv_id="c1", stop_event=stop_event)
            finally:
                self.sc.STOP_GRACE_SEC = orig
            return ctx.exception

        err = self.run_async(scenario())
        self.assertFalse(err.socket_clean)
        self.assertTrue(p.ws.closed)


class PoolTests(_ClientCase):
    def test_idle_ttl_prunes_the_channel(self):
        p, ui = self.provider, _UIWS()
        p.ws.queue_request(_ok_frames("a"))

        async def scenario():
            await self.cc.chat_stream_direct_persistent(p, "m", [{"role": "user", "content": "1"}], ui, conv_id="c1")
            ch = self.cc._channels[(id(p), "c1")]
            ch._last_used -= (self.cc.CHAT_CHANNEL_IDLE_SEC + 1)
            await self.cc.acquire_chat_channel(p, "c2")
            return ch

        self.run_async(scenario())
        self.assertNotIn((id(p), "c1"), self.cc._channels)
        self.assertTrue(p.ws.closed)

    def test_cap_retires_least_recently_used_idle_channel(self):
        p = self.provider
        orig_cap = self.cc.CHAT_CHANNEL_MAX
        self.cc.CHAT_CHANNEL_MAX = 2

        async def scenario():
            for cid in ("c1", "c2", "c3"):
                await self.cc.acquire_chat_channel(p, cid)
            return list(self.cc._channels)

        try:
            keys = self.run_async(scenario())
        finally:
            self.cc.CHAT_CHANNEL_MAX = orig_cap
        self.assertEqual([k[1] for k in keys], ["c2", "c3"])

    def test_retire_closes_idle_channel_and_close_empties_the_pool(self):
        p, ui = self.provider, _UIWS()
        p.ws.queue_request(_ok_frames("a"))

        async def scenario():
            await self.cc.chat_stream_direct_persistent(p, "m", [{"role": "user", "content": "1"}], ui, conv_id="c1")
            await self.cc.retire_chat_channels(p)
            after_retire = dict(self.cc._channels)
            await self.cc.acquire_chat_channel(p, "c2")
            await self.cc.close_chat_channels(p)
            return after_retire, dict(self.cc._channels)

        after_retire, after_close = self.run_async(scenario())
        self.assertEqual(after_retire, {})
        self.assertEqual(after_close, {})
        self.assertTrue(p.ws.closed)

    def test_retired_busy_channel_is_dropped_after_its_request(self):
        p = self.provider

        async def scenario():
            ch = await self.cc.acquire_chat_channel(p, "c1")
            await ch._lock.acquire()          # busy: a request is in flight
            await self.cc.retire_chat_channels(p)
            self.assertFalse(p.ws.closed)     # busy channel is not cut mid-request
            ch._lock.release()
            await ch._teardown()              # what stream()'s finally does when retired
            await self.cc.acquire_chat_channel(p, "c2")   # next acquire prunes the retired one
            return list(self.cc._channels)

        left = self.run_async(scenario())
        self.assertEqual([k[1] for k in left], ["c2"])


class ErrorMappingTests(_ClientCase):
    def test_backend_unavailable_is_not_flattened(self):
        from app.providers.coolems_client.errors import BackendUnavailableError
        p, ui = self.provider, _UIWS()
        p.ws.queue_request([{"type": "error", "error_type": "backend_unavailable",
                             "message": "down", "model": "m", "recoverable": True}])

        async def scenario():
            with self.assertRaises(BackendUnavailableError):
                await self.cc.chat_stream_direct_persistent(
                    p, "m", [{"role": "user", "content": "1"}], ui, conv_id="c1")

        self.run_async(scenario())

    def test_connect_failure_maps_to_server_unreachable(self):
        from app.providers.coolems_client.errors import ServerUnreachableError
        p, ui = self.provider, _UIWS()

        async def boom(candidates, **kwargs):
            raise self.cc.NoServerReachable("none answered")

        self.cc.open_with_failover = boom
        with self.assertRaises(ServerUnreachableError):
            self.run_async(self.cc.chat_stream_direct_persistent(
                p, "m", [{"role": "user", "content": "1"}], ui, conv_id="c1"))

    def test_socket_lost_mid_stream_is_server_unreachable(self):
        from app.providers.coolems_client.errors import ServerUnreachableError
        import websockets.exceptions as ws_exc
        p, ui = self.provider, _UIWS()

        class _Drop(_FakeWS):
            async def recv(self):
                # auth is answered normally; the socket dies once the request is sent
                if not self.sent or self.sent[-1].get("type") == "auth":
                    return await super().recv()
                raise ws_exc.ConnectionClosedError(None, None)

        p.ws = _Drop()
        p.ws.queue_request([])
        with self.assertRaises(ServerUnreachableError):
            self.run_async(self.cc.chat_stream_direct_persistent(
                p, "m", [{"role": "user", "content": "1"}], ui, conv_id="c1"))


class SingleLoopTests(unittest.TestCase):
    """The per-request frame loop exists once (stream_core); transports delegate to it."""

    def test_direct_relay_and_channel_delegate_to_stream_core(self):
        for rel in ("app/providers/coolems_client/direct_mode.py",
                    "app/providers/coolems_client/relay_mode.py",
                    "app/providers/coolems_client/chat_channel.py"):
            src = (CLIENT / rel).read_text(encoding="utf-8")
            self.assertIn("stream_chat_request", src, rel)
            self.assertNotIn('msg.get("type", "")', src, rel)   # no second frame loop

    def test_stream_core_owns_the_frame_loop(self):
        src = (CLIENT / "app/providers/coolems_client/stream_core.py").read_text(encoding="utf-8")
        self.assertIn('msg.get("type", "")', src)
        self.assertIn("def stream_chat_request", src)
        self.assertIn("socket_clean", src)

    def test_direct_and_relay_still_expose_user_cancelled(self):
        with client_import_root():
            from app.providers.coolems_client import direct_mode, relay_mode, stream_core
            self.assertIs(direct_mode.UserCancelled, stream_core.UserCancelled)
            self.assertIs(relay_mode.UserCancelled, stream_core.UserCancelled)

    def test_provider_chat_stream_uses_the_persistent_entry(self):
        src = (CLIENT / "app/providers/coolems_client/client_provider/provider_class.py").read_text(encoding="utf-8")
        self.assertIn("chat_stream_direct_persistent", src)
        self.assertIn("async def retire_chat_channels", src)
        self.assertIn("async def close_chat_channels", src)

    def test_shutdown_and_settings_hooks_exist(self):
        ep = (CLIENT / "app/endpoints.py").read_text(encoding="utf-8")
        self.assertIn("close_chat_channels()", ep)
        st = (CLIENT / "app/routers/agent/settings.py").read_text(encoding="utf-8")
        self.assertIn("retire_chat_channels()", st)


if __name__ == "__main__":
    unittest.main()
