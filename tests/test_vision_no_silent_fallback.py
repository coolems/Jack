"""The silent vision fallback is GONE: no image stripping, no text-only retry.

Contract under test
  1. A vision refusal ends the turn with an honest "I can't see the image" answer, which never
     offers OCR/transcription as a substitute for seeing.
  2. The two provider call paths (agentic provider_call.py, normal.py) and the React loop no
     longer strip images and re-ask text-only, and base_mode no longer even provides the
     stripping helper.
  3. The agentic image rules no longer tell the model to fall back to transcribe_image.

``vision_notice.py`` is dependency-free on purpose, so it is loaded straight from its source
(importing the ``logic`` package pulls the heavy CLIENT graph).
"""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOGIC = ROOT / "CLIENT" / "logic"

_spec = importlib.util.spec_from_file_location(
    "vision_notice_under_test", LOGIC / "vision_notice.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
is_vision_unavailable_error = _mod.is_vision_unavailable_error
vision_unavailable_reply = _mod.vision_unavailable_reply

# The four real refusals the SERVER can produce (llama / deepseek / openai / strata).
SERVER_MESSAGES = [
    "I'm sorry, but vision is not available for this model right now. The AI server was "
    "started without a multimodal projector (mmproj), so I can't see images.",
    "I'm sorry, but vision is not available for this DeepSeek model: its /models entry lists "
    "no image input modality, so it cannot see images.",
    "I'm sorry, but vision is not available for this OpenAI model: its metadata lists no image "
    "input, so it cannot see images.",
    "I'm sorry, but vision is not available with the strata backend right now: this Strata "
    "endpoint reports images:false in /health, so it cannot see images.",
]


def _source(name: str) -> str:
    return (LOGIC / name).read_text(encoding="utf-8")


class VisionErrorDetectionTests(unittest.TestCase):
    def test_every_backend_refusal_is_recognized(self):
        for message in SERVER_MESSAGES:
            with self.subTest(message=message[:40]):
                self.assertTrue(is_vision_unavailable_error(RuntimeError(message)))

    def test_unrelated_errors_are_not_vision_refusals(self):
        for message in ("request exceeds the context window", "connection reset",
                        "No backend is serving x right now", ""):
            with self.subTest(message=message):
                self.assertFalse(is_vision_unavailable_error(RuntimeError(message)))


class VisionReplyTests(unittest.TestCase):
    def test_says_plainly_that_the_image_cannot_be_seen(self):
        reply = vision_unavailable_reply("deepseek-v4-pro", image_count=1,
                                         filenames=["image.png"])
        self.assertIn("I can't see the attached image", reply)
        self.assertIn("image.png", reply)
        self.assertIn("deepseek-v4-pro", reply)

    def test_plural_and_missing_model_are_handled(self):
        reply = vision_unavailable_reply("", image_count=3)
        self.assertIn("the 3 attached images", reply)
        self.assertIn("the current model", reply)

    def test_never_offers_ocr_or_transcription_as_a_substitute(self):
        reply = vision_unavailable_reply("m", image_count=1, filenames=["a.png"])
        low = reply.lower()
        self.assertNotIn("transcribe", low)
        self.assertNotIn("ocr", low)

    def test_leaves_the_next_step_to_the_user(self):
        reply = vision_unavailable_reply("m", image_count=1)
        self.assertIn("is your call", reply)
        # No tool is proposed as the way to "look" at the image.
        self.assertNotIn("view_image", reply)


class NoSilentFallbackSourceTests(unittest.TestCase):
    """The stripping fallback must not come back through either provider call path."""

    def test_provider_call_has_no_vision_retry(self):
        src = _source("provider_call.py")
        self.assertNotIn("strip_images", src)
        self.assertNotIn("vision_fallback_used", src)
        self.assertNotIn("transcribe", src)
        self.assertIn("is_vision_unavailable_error(err)", src)

    def test_normal_mode_has_no_vision_retry(self):
        src = _source("normal.py")
        self.assertNotIn("strip_images", src)
        self.assertNotIn("Retrying text-only", src)
        self.assertIn("vision_unavailable_reply(", src)

    def test_base_mode_no_longer_ships_the_stripper(self):
        src = _source("base_mode.py")
        self.assertNotIn("def strip_images_from_messages", src)
        self.assertNotIn("def is_vision_unavailable_error", src)

    def test_react_loop_answers_honestly_and_stops(self):
        src = _source("react_loop/loop.py")
        self.assertIn("is_vision_unavailable_error(_prov_err)", src)
        self.assertIn("final_response = vision_unavailable_reply(", src)

    def test_agentic_prompt_drops_the_transcribe_last_resort(self):
        src = _source("agentic.py")
        self.assertNotIn("last resort", src.lower())
        self.assertNotIn("cannot see the pixels", src)


if __name__ == "__main__":
    unittest.main()
