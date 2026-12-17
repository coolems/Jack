"""Regression guard: the hosted providers must not refuse images a model accepts.

WHAT WENT WRONG (2026-12-12)
Under the dynamic fleet a chat runs on a per-model child backend created by
LlmBackend.provider(). That handle never fills its own /models cache - the endpoint probe
stores the parsed entries on the BACKEND (endpoint_models) - so _model_supports_images()
read an empty list, returned False, and chat_stream() raised VisionNotAvailableError for
deepseek-flash, which really does report input_modalities ["text","image"]. The CLIENT then
stripped the pixels and retried text-only, so the model only ever saw the sanitized
"[image: ...]" tool text.

These tests pin the contract: the LIVE registry's discovery decides, the provider's own
cache stays the fallback, and an unknown model still refuses (no silent guessing).
"""

import asyncio
import unittest
from unittest import mock

from app.providers.deepseek.provider import DeepSeekProvider
from app.providers.openai.provider import OpenAIProvider
from app.providers.llama.vision_support import VisionNotAvailableError, registry_vision_flag

HEADERS = {"Authorization": "Bearer test"}
ENTRIES = [
    {"key": "deepseek-flash", "id": "deepseek-flash", "vision": True},
    {"key": "deepseek-v4-pro", "id": "deepseek-v4-pro", "vision": False},
]


class _Backend:
    """Stand-in for LlmBackend: a child carries its endpoint's models on .parent."""

    def __init__(self, parent=None, endpoint_models=None):
        self.parent = parent
        self.endpoint_models = endpoint_models or []


class _Registry:
    def __init__(self, backends):
        self._backends = backends

    def backends_for_model(self, model):
        return [b for b in self._backends if model in ("deepseek-flash", "deepseek-v4-pro")]


def _patch_registry(reg):
    return mock.patch("app.providers.llama.backend_registry.get_registry", return_value=reg)


def _dynamic_child():
    """A registry child backend exactly as the dynamic fleet builds one, plus its endpoint."""
    endpoint = _Backend(endpoint_models=ENTRIES)
    return [_Backend(parent=endpoint)]


class RegistryVisionFlagTest(unittest.TestCase):
    def test_reads_the_endpoint_entries_of_a_child_backend(self):
        with _patch_registry(_Registry(_dynamic_child())):
            self.assertIs(registry_vision_flag("deepseek-flash"), True)
            self.assertIs(registry_vision_flag("deepseek-v4-pro"), False)

    def test_unknown_model_and_missing_registry_answer_none(self):
        with _patch_registry(_Registry([])):
            self.assertIsNone(registry_vision_flag("deepseek-flash"))
        with _patch_registry(None):
            self.assertIsNone(registry_vision_flag("deepseek-flash"))

    def test_a_broken_registry_never_raises(self):
        broken = mock.Mock()
        broken.backends_for_model.side_effect = RuntimeError("boom")
        with _patch_registry(broken):
            self.assertIsNone(registry_vision_flag("deepseek-flash"))


class HostedProviderVisionGateTest(unittest.TestCase):
    def test_deepseek_child_handle_accepts_images_for_a_vision_model(self):
        provider = DeepSeekProvider("https://api.deepseek.com", 30, headers=HEADERS)
        self.assertEqual(provider._models, [], "precondition: own cache is empty")
        with _patch_registry(_Registry(_dynamic_child())):
            self.assertTrue(provider._model_supports_images("deepseek-flash"))

    def test_deepseek_text_only_model_still_refused(self):
        provider = DeepSeekProvider("https://api.deepseek.com", 30, headers=HEADERS)
        with _patch_registry(_Registry(_dynamic_child())):
            self.assertFalse(provider._model_supports_images("deepseek-v4-pro"))

    def test_deepseek_unknown_keeps_the_old_answer(self):
        provider = DeepSeekProvider("https://api.deepseek.com", 30, headers=HEADERS)
        with _patch_registry(None):
            self.assertFalse(provider._model_supports_images("deepseek-flash"))

    def test_deepseek_chat_stream_raises_only_for_the_text_only_model(self):
        messages = [{"role": "user", "content": "look", "images": ["x" * 200]}]

        def _gate(model):
            provider = DeepSeekProvider("https://api.deepseek.com", 30, headers=HEADERS)
            with _patch_registry(_Registry(_dynamic_child())):
                if provider._has_image_content(messages) and not provider._model_supports_images(model):
                    raise provider._vision_error(model)

        with self.assertRaises(VisionNotAvailableError):
            _gate("deepseek-v4-pro")
        _gate("deepseek-flash")  # vision-capable -> no refusal

    def test_openai_provider_uses_the_same_gate(self):
        provider = OpenAIProvider("https://api.openai.com/v1", 30, headers=HEADERS)
        with _patch_registry(_Registry(_dynamic_child())):
            self.assertTrue(provider._model_supports_images("deepseek-flash"))


if __name__ == "__main__":
    unittest.main()
