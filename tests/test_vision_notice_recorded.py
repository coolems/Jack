"""The vision refusal notice must be RECORDED as the turn's answer (UI shows speech only).

The loop-history UI paints an agentic turn's answer only from `speech` rows (streamed
content chunks / cycle_speech frames). The vision notice is built after the provider call
is refused, so nothing streamed it: without a capture through the cycle recorder the turn
block settles with no AI text and the user never sees the notice (reported 2027-01-02).

Contract under test
  1. The react_loop vision branch captures the notice before announce_final, so a
     `cycle_speech` frame (kind answer, final) goes out before `cycle_final`.
  2. The settled turn_log payload carries the notice in `speech` (reload rebuild path).
  3. The notice is unchanged by the record (no scrub damage).
"""

import asyncio
import json
import unittest
from types import SimpleNamespace

from _client_imports import client_import_root


class _FakeWS:
    def __init__(self):
        self.frames = []

    async def send_text(self, data):
        self.frames.append(json.loads(data))


class VisionNoticeRecordedTests(unittest.TestCase):
    def _run(self):
        """Run the real react loop on a vision refusal with a real CycleRecorder."""
        with client_import_root():
            import logic.react_loop as react_loop
            from app.cycle_recorder import CycleRecorder
            from app.providers.coolems_client.errors import VisionNotAvailableError

            ws = _FakeWS()
            rec = CycleRecorder(ws, "conv-vision", turn_id="turn-vision")
            err = VisionNotAvailableError("vision is not available", model="Muse-Glimmer",
                                          reason="projector_not_enabled")

            saved = (react_loop.max_history_tokens, react_loop.get_context_window,
                     react_loop.call_provider_with_retry)
            react_loop.max_history_tokens = lambda: 100_000
            react_loop.get_context_window = lambda: 120_000

            async def provider(config, messages, enable_thinking_override=None):
                raise err

            react_loop.call_provider_with_retry = provider
            try:
                cfg = SimpleNamespace(provider=None, model="Muse-Glimmer", websocket=None,
                                      stop_event=None, conversation_id="conv-vision",
                                      ollama_tools=[], cycle=rec)
                outcome = asyncio.run(react_loop.run_react_loop(
                    cfg,
                    [{"role": "system", "content": "s"},
                     {"role": "user", "content": "look", "_protect": True}],
                    SimpleNamespace(), [], return_result=True))
                return outcome, ws, rec
            finally:
                (react_loop.max_history_tokens, react_loop.get_context_window,
                 react_loop.call_provider_with_retry) = saved

    def test_notice_is_flushed_as_final_speech_before_cycle_final(self):
        outcome, ws, _ = self._run()
        self.assertEqual(outcome.stop_reason, "vision_unavailable")
        notice = outcome.final_response
        self.assertIn("vision projector is not enabled on the server", notice)

        types = [f.get("type") for f in ws.frames]
        self.assertIn("cycle_speech", types, "the notice must reach the UI as a speech frame")
        self.assertIn("cycle_final", types)
        self.assertLess(types.index("cycle_speech"), types.index("cycle_final"))

        speech = [f for f in ws.frames if f.get("type") == "cycle_speech"]
        self.assertEqual(len(speech), 1)
        self.assertEqual(speech[0].get("kind"), "answer")
        self.assertTrue(speech[0].get("final"))
        self.assertEqual(speech[0].get("text"), notice)

    def test_settled_payload_carries_the_notice_in_speech(self):
        outcome, _, rec = self._run()
        payload = rec.settle_now(outcome.final_response)
        self.assertEqual(len(payload["speech"]), 1)
        row = payload["speech"][0]
        self.assertEqual(row["kind"], "answer")
        self.assertTrue(row["final"])
        self.assertEqual(row["text"], outcome.final_response)
        self.assertEqual(payload["final"]["text"], outcome.final_response)


if __name__ == "__main__":
    unittest.main()
