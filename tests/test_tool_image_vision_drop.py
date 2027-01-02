"""Fix 1+2: tool-viewed pixels must never kill a turn on a text-only model.

Contract under test
  1. Provenance: build_messages() records _user_images (user-uploaded pixels);
     attach_images_to_current_user_message() appends tool pixels to "images"
     without touching _user_images.
  2. drop_tool_images() removes ONLY non-user pixels; with user pixels present
     (or provenance unknown) it drops nothing. has_user_images() reflects it.
  3. provider_call: a vision refusal with ONLY tool pixels drops them and
     retries once text-only (turn continues); with user pixels it raises on
     the first refusal (loop answers honestly); a second refusal after the
     drop also raises.
  4. ToolExecutor gate: a provider that synchronously reports no vision for
     the model -> tool pixels are NOT attached (tool still runs, text stands);
     a provider without a capability answer -> attach as before.

base_mode / provider_call import the CLIENT tree, so tests run inside
client_import_root() like test_stream_watchdog.py.
"""

import asyncio
import sys
import types
import unittest

from _client_imports import client_import_root


VISION_MSG = ("I'm sorry, but vision is not available with the strata backend right now: "
              "this Strata endpoint reports images:false in /health, so it cannot see images.")


def _b64(seed):
    return (seed * 40) + "x" * 80  # >= 100 chars, unique per seed


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        from logic import base_mode as bm
        self.bm = bm

    def tearDown(self):
        self._scope.__exit__(None, None, None)

    def test_build_messages_records_user_images(self):
        user = [_b64("U")]
        msgs = self.bm.build_messages("sys", [], "hello", image_data=user)
        target = msgs[-1]
        self.assertEqual(target["images"], user)
        self.assertEqual(target["_user_images"], user)
        self.assertTrue(self.bm.has_user_images(msgs))

    def test_no_user_images_when_turn_has_none(self):
        msgs = self.bm.build_messages("sys", [], "hello")
        self.assertNotIn("images", msgs[-1])
        self.assertFalse(self.bm.has_user_images(msgs))

    def test_attach_adds_tool_pixels_without_touching_user_set(self):
        msgs = self.bm.build_messages("sys", [], "hello", image_data=[_b64("U")])
        added = self.bm.attach_images_to_current_user_message(msgs, [_b64("T")])
        self.assertEqual(added, 1)
        target = msgs[-1]
        self.assertEqual(len(target["images"]), 2)
        self.assertEqual(target["_user_images"], [_b64("U")])

    def test_drop_tool_images_keeps_user_pixels(self):
        msgs = self.bm.build_messages("sys", [], "hello", image_data=[_b64("U")])
        self.bm.attach_images_to_current_user_message(msgs, [_b64("T1"), _b64("T2")])
        self.assertEqual(self.bm.drop_tool_images(msgs), 2)
        self.assertEqual(msgs[-1]["images"], [_b64("U")])
        self.assertEqual(self.bm.drop_tool_images(msgs), 0)

    def test_drop_tool_images_only_tool_pixels_removes_key(self):
        msgs = self.bm.build_messages("sys", [], "hello")
        self.bm.attach_images_to_current_user_message(msgs, [_b64("T")])
        self.assertEqual(self.bm.drop_tool_images(msgs), 1)
        self.assertNotIn("images", msgs[-1])

    def test_drop_tool_images_unknown_provenance_drops_nothing(self):
        # Hand-built protected message without _user_images: treat as user-owned.
        msgs = [{"role": "user", "content": "hi", "_protect": True, "images": [_b64("X")]}]
        self.assertEqual(self.bm.drop_tool_images(msgs), 0)
        self.assertEqual(msgs[0]["images"], [_b64("X")])

    def test_drop_tool_images_no_protected_message(self):
        self.assertEqual(self.bm.drop_tool_images([{"role": "user", "content": "hi"}]), 0)


class _WS:
    def __init__(self):
        self.sent = []

    async def send_text(self, t):
        self.sent.append(t)


class _VisionGateProvider:
    """Refuses any call carrying images; succeeds text-only. Counts calls."""

    name = "fake"

    def __init__(self, refuse_times=1):
        self.calls = 0
        self.refuse_times = refuse_times

    async def chat_stream(self, model, messages, websocket, **kwargs):
        self.calls += 1
        has_images = any(isinstance(m, dict) and m.get("images") for m in messages)
        if has_images and self.calls <= self.refuse_times:
            raise RuntimeError(VISION_MSG)
        return "answer", None


class _Cfg:
    def __init__(self, provider):
        self.model = "m"
        self.temperature = 0.7
        self.enable_thinking = False
        self.conversation_id = "c1"
        self.ollama_tools = None
        self.stop_event = None
        self.provider = provider
        self.websocket = _WS()
        self.image_paths = []


class ProviderCallDropTests(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        import logic.provider_call as pc
        from logic import base_mode as bm
        self.pc, self.bm = pc, bm

    def tearDown(self):
        self._scope.__exit__(None, None, None)

    def _tool_only_messages(self):
        msgs = self.bm.build_messages("sys", [], "look at the window")
        self.bm.attach_images_to_current_user_message(msgs, [_b64("T")])
        return msgs

    def test_tool_only_refusal_drops_and_retries(self):
        prov = _VisionGateProvider(refuse_times=1)
        msgs = self._tool_only_messages()
        result, _ = asyncio.run(self.pc.call_provider_with_retry(_Cfg(prov), msgs))
        self.assertEqual(result, "answer")
        self.assertEqual(prov.calls, 2)
        self.assertNotIn("images", msgs[-1])  # pixels dropped, user text intact

    def test_user_image_refusal_raises_without_retry(self):
        prov = _VisionGateProvider(refuse_times=99)
        msgs = self.bm.build_messages("sys", [], "look", image_data=[_b64("U")])
        with self.assertRaises(RuntimeError):
            asyncio.run(self.pc.call_provider_with_retry(_Cfg(prov), msgs))
        self.assertEqual(prov.calls, 1)
        self.assertEqual(msgs[-1]["images"], [_b64("U")])  # user pixels untouched

    def test_user_plus_tool_refusal_raises_without_retry(self):
        prov = _VisionGateProvider(refuse_times=99)
        msgs = self.bm.build_messages("sys", [], "look", image_data=[_b64("U")])
        self.bm.attach_images_to_current_user_message(msgs, [_b64("T")])
        with self.assertRaises(RuntimeError):
            asyncio.run(self.pc.call_provider_with_retry(_Cfg(prov), msgs))
        self.assertEqual(prov.calls, 1)
        self.assertEqual(len(msgs[-1]["images"]), 2)  # nothing dropped

    def test_second_refusal_after_drop_raises(self):
        # Refuse only while pixels are present; after the drop the call is
        # text-only, so make it refuse again unconditionally via a wrapper.
        class _AlwaysRefuse(_VisionGateProvider):
            async def chat_stream(self, model, messages, websocket, **kwargs):
                self.calls += 1
                raise RuntimeError(VISION_MSG)

        prov = _AlwaysRefuse(refuse_times=99)
        msgs = self._tool_only_messages()
        with self.assertRaises(RuntimeError):
            asyncio.run(self.pc.call_provider_with_retry(_Cfg(prov), msgs))
        self.assertEqual(prov.calls, 2)  # one retry only, then the refusal stands
        self.assertNotIn("images", msgs[-1])


class ToolExecutorVisionGateTests(unittest.TestCase):
    """Fix 1: sync-known no-vision -> no attach; unknown -> attach as before."""

    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        from logic.tool_executor import ToolExecutor
        self.ToolExecutor = ToolExecutor

    def tearDown(self):
        self._scope.__exit__(None, None, None)

    def _run(self, provider, messages):
        # Use view_image (not cua_screenshot): the desktop-consent gate would
        # block cua_screenshot in tests (no tools._consent installed), and the
        # vision gate under test sits after dispatch, shared by every tool.
        class _Orch:
            def execute_tool(self, tool_name, tool_args, **kwargs):
                return {"status": "ok", "image_base64": _b64("S"),
                        "screenshot_path": "C:/t/shot.png"}

        ex = self.ToolExecutor(orchestrator=_Orch(), provider=provider,
                               current_model="m")
        out = asyncio.run(ex.execute("view_image", {"filename": "shot.png"}, [],
                                     _WS(), live_messages=messages))
        return out

    def test_known_no_vision_skips_attach(self):
        class _NoVision:
            def _model_supports_images(self, model):
                return False

        msgs = [{"role": "user", "content": "hi", "_protect": True}]
        self._run(_NoVision(), msgs)
        self.assertNotIn("images", msgs[0])

    def test_known_vision_attaches(self):
        class _Vision:
            def _model_supports_images(self, model):
                return True

        msgs = [{"role": "user", "content": "hi", "_protect": True, "_user_images": []}]
        self._run(_Vision(), msgs)
        self.assertIn("images", msgs[0])
        self.assertEqual(len(msgs[0]["images"]), 1)

    def test_unknown_capability_attaches_as_before(self):
        msgs = [{"role": "user", "content": "hi", "_protect": True, "_user_images": []}]
        self._run(None, msgs)  # CoolemsClientProvider-like: no _model_supports_images
        self.assertIn("images", msgs[0])


if __name__ == "__main__":
    unittest.main()
