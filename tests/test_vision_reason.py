"""vision_not_available must say WHY: projector not enabled / model has no image input.

Contract under test
  1. Server VisionNotAvailableError carries reason/detail/mmproj_path; make_vision_error
     sets projector_not_enabled when a mmproj exists on disk, model_no_image_modality otherwise.
  2. Strata _vision_error: explicit images:false -> projector_not_enabled; probe failure -> probe_failed.
  3. Client raise_for_error_frame maps error_type vision_not_available to the typed
     VisionNotAvailableError (fields preserved); other frames unaffected.
  4. vision_notice: typed detection works without the text marker; replies name the cause
     (projector not enabled / no image input) and stay honest; unknown reason keeps generic text.
"""

import asyncio
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "vision_notice_reason", ROOT / "CLIENT" / "logic" / "vision_notice.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
is_vision_unavailable_error = _mod.is_vision_unavailable_error
vision_unavailable_reply = _mod.vision_unavailable_reply


class ServerVisionErrorTests(unittest.TestCase):
    def test_defaults_are_unknown(self):
        from app.providers.llama.vision_support import VisionNotAvailableError
        err = VisionNotAvailableError("vision is not available")
        self.assertEqual(err.reason, "unknown")
        self.assertEqual(err.detail, "")
        self.assertIsNone(err.mmproj_path)

    def test_make_vision_error_projector_found(self):
        import app.providers.llama.vision_support as vs
        with patch.object(vs, "check_model_vision",
                          return_value={"mmproj_found": True, "mmproj_path": "C:/m.gguf"}), \
             patch.object(vs, "build_vision_error_message",
                          return_value=("vision is not available", "C:/m.gguf")):
            err = vs.make_vision_error("model.gguf")
        self.assertEqual(err.reason, "projector_not_enabled")
        self.assertEqual(err.mmproj_path, "C:/m.gguf")
        self.assertIn("projector", err.detail.lower())

    def test_make_vision_error_no_projector(self):
        import app.providers.llama.vision_support as vs
        with patch.object(vs, "check_model_vision",
                          return_value={"mmproj_found": False, "mmproj_path": ""}), \
             patch.object(vs, "build_vision_error_message",
                          return_value=("vision is not available", None)):
            err = vs.make_vision_error("model.gguf")
        self.assertEqual(err.reason, "model_no_image_modality")
        self.assertIsNone(err.mmproj_path)

    def test_strata_explicit_false_is_projector_not_enabled(self):
        from app.providers.strata.provider import StrataProvider
        prov = StrataProvider.__new__(StrataProvider)
        prov._images_probe_state = "explicit"
        err = prov._vision_error("m")
        self.assertEqual(err.reason, "projector_not_enabled")
        self.assertIn("images:false", err.detail)
        self.assertIn("--vision", str(err))

    def test_strata_probe_failure_is_probe_failed(self):
        from app.providers.strata.provider import StrataProvider
        prov = StrataProvider.__new__(StrataProvider)
        prov._images_probe_state = "probe_failed"
        err = prov._vision_error("m")
        self.assertEqual(err.reason, "probe_failed")
        self.assertNotIn("images:false", str(err))

    def test_hosted_providers_no_image_modality(self):
        from app.providers.deepseek.provider import DeepSeekProvider
        from app.providers.openai.provider import OpenAIProvider
        self.assertEqual(DeepSeekProvider.__new__(DeepSeekProvider)._vision_error("m").reason,
                         "model_no_image_modality")
        self.assertEqual(OpenAIProvider.__new__(OpenAIProvider)._vision_error("m").reason,
                         "model_no_image_modality")


class ClientRaiseTests(unittest.TestCase):
    """CLIENT tree: import via client_import_root (the repo ships two `app` packages)."""

    def setUp(self):
        from _client_imports import client_import_root
        self._scope = client_import_root()
        self._scope.__enter__()
        from app.providers.coolems_client.errors import (
            VisionNotAvailableError, raise_for_error_frame)
        self.VisionNotAvailableError = VisionNotAvailableError
        self.raise_for_error_frame = raise_for_error_frame

    def tearDown(self):
        self._scope.__exit__(None, None, None)

    def test_vision_frame_raises_typed_with_fields(self):
        with self.assertRaises(self.VisionNotAvailableError) as ctx:
            self.raise_for_error_frame({
                "type": "error", "message": "vision is not available",
                "error_type": "vision_not_available", "reason": "projector_not_enabled",
                "detail": "projector not enabled", "model": "m1",
                "mmproj_path": "C:/m.gguf"})
        err = ctx.exception
        self.assertIsInstance(err, RuntimeError)
        self.assertEqual((err.reason, err.detail, err.model, err.mmproj_path),
                         ("projector_not_enabled", "projector not enabled", "m1", "C:/m.gguf"))

    def test_vision_frame_without_fields_defaults_unknown(self):
        with self.assertRaises(self.VisionNotAvailableError) as ctx:
            self.raise_for_error_frame({"type": "error", "message": "vision is not available",
                                        "error_type": "vision_not_available"})
        self.assertEqual(ctx.exception.reason, "unknown")

    def test_plain_error_frame_still_runtime_error(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.raise_for_error_frame({"type": "error", "message": "boom"})
        self.assertNotIn("vision_not_available", type(ctx.exception).__name__)


class VisionNoticeReasonTests(unittest.TestCase):
    def test_typed_error_detected_without_marker_text(self):
        class Typed(RuntimeError):
            error_type = "vision_not_available"
        self.assertTrue(is_vision_unavailable_error(Typed("no marker phrase here")))

    def test_projector_reply_names_the_fix(self):
        reply = vision_unavailable_reply("m", 1, reason="projector_not_enabled",
                                         detail="x", mmproj_path="C:/mmproj.gguf")
        self.assertIn("vision projector is not enabled on the server", reply)
        self.assertIn("C:/mmproj.gguf", reply)
        self.assertIn("I can't see", reply)

    def test_model_no_image_reply(self):
        reply = vision_unavailable_reply("m", 1, reason="model_no_image_modality")
        self.assertIn("no image input", reply)
        self.assertNotIn("projector", reply.lower())

    def test_unknown_reason_keeps_generic_honest_reply(self):
        reply = vision_unavailable_reply("m", 1)
        self.assertIn("Vision is not available for model 'm'", reply)
        self.assertIn("is your call", reply)


if __name__ == "__main__":
    unittest.main()
