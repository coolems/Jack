"""The [LANG:xx] answer header is protocol: stripped by the transport, sent as a frame.

Pinned here:
  - the model's leading [LANG:xx] header is removed from the text (stream + final result)
  - the language is emitted as {"type": "lang", "lang": xx} BEFORE the first answer text
  - the header is recognised across chunk splits; a plain reply passes through untouched
  - a tool-call envelope is unaffected (no header, no lang frame)
  - the prompt rule is small and asks for the header; the UI opens speech on the frame
  - NO language detection exists anywhere: the fallback language is English
"""

import asyncio
import json
import sys
import types
import unittest
from pathlib import Path

from _client_imports import client_import_root

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "CLIENT"


class _FakeTokenStats:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _ScriptedWS:
    """Chat socket fed by the test (push) - records what the client sent."""

    def __init__(self, frames=()):
        self.sent = []
        self._q = asyncio.Queue()
        for f in frames:
            self.push(f)

    def push(self, frame):
        self._q.put_nowait(json.dumps(frame))

    async def send(self, text):
        self.sent.append(json.loads(text))

    async def recv(self):
        return await self._q.get()

    async def close(self):
        pass


class _UIWS:
    """The UI websocket stream_core forwards frames to."""

    def __init__(self):
        self.frames = []

    async def send_text(self, text):
        self.frames.append(json.loads(text))


class _Provider:
    def __init__(self, total=60.0):
        self._timeout = total
        self.stream_wait_timeout = 5.0
        self.stream_idle_timeout = 5.0


class LangTagUnitTests(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        from app.providers.coolems_client import lang_tag
        self.lt = lang_tag

    def tearDown(self):
        self._scope.__exit__(None, None, None)

    def test_strip_cases(self):
        strip = self.lt.strip_lang_tag
        self.assertEqual(strip("[LANG:en]\nHello"), ("en", "Hello"))
        self.assertEqual(strip("[LANG:DE] Hallo"), ("de", "Hallo"))
        self.assertEqual(strip("  \n[lang:ro]\r\nSalut"), ("ro", "Salut"))
        self.assertEqual(strip("Hello [LANG:en]"), (None, "Hello [LANG:en]"))
        self.assertEqual(strip("[LANG:english] x"), (None, "[LANG:english] x"))
        self.assertEqual(strip("[LANG:e] x"), (None, "[LANG:e] x"))
        self.assertEqual(strip("plain answer"), (None, "plain answer"))
        self.assertEqual(strip(""), (None, ""))
        self.assertEqual(self.lt.DEFAULT_LANG, "en")

    def test_gate_splits_the_header_across_chunks(self):
        g = self.lt.LangTagGate()
        self.assertEqual(g.feed("[LA"), [])
        self.assertIsNone(g.lang)
        self.assertEqual(g.feed("NG:de]\n"), [])
        self.assertEqual(g.lang, "de")            # language known at the header's end
        self.assertEqual(g.feed("Hallo"), ["Hallo"])
        self.assertEqual(g.feed(" Welt"), [" Welt"])

    def test_gate_passes_plain_text_through(self):
        g = self.lt.LangTagGate()
        self.assertEqual(g.feed("Hello"), ["Hello"])
        self.assertIsNone(g.lang)
        self.assertEqual(g.feed(" world"), [" world"])

    def test_gate_does_not_mistake_other_brackets_for_a_header(self):
        g = self.lt.LangTagGate()
        self.assertEqual(g.feed("[link"), ["[link"])
        self.assertEqual(g.feed("](url)"), ["](url)"])
        self.assertIsNone(g.lang)

    def test_finish_flushes_an_unfinished_prefix(self):
        g = self.lt.LangTagGate()
        self.assertEqual(g.feed("[LA"), [])
        self.assertEqual(g.finish(), ["[LA"])
        self.assertEqual(g.finish(), [])


class StreamCoreLangFrameTests(unittest.TestCase):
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

    def _run(self, frames):
        ws = _ScriptedWS(frames)
        ui = _UIWS()
        result, _ = asyncio.run(self.sc.stream_chat_request(
            _Provider(), ws, model="m", messages=[{"role": "user", "content": "hi"}],
            ui_websocket=ui, conv_id="c1"))
        return result, ui.frames

    def test_lang_frame_precedes_the_answer_text(self):
        result, frames = self._run([
            {"type": "content", "content": "[LA"},
            {"type": "content", "content": "NG:de]\nHal"},
            {"type": "content", "content": "lo"},
            {"type": "response", "content": "[LANG:de]\nHallo"},
            {"type": "done"},
        ])
        self.assertEqual(result, "Hallo")
        self.assertEqual(frames, [
            {"type": "lang", "lang": "de"},
            {"type": "content", "content": "Hal"},
            {"type": "content", "content": "lo"},
        ])

    def test_plain_reply_has_no_lang_frame_and_is_untouched(self):
        result, frames = self._run([
            {"type": "content", "content": "Hello"},
            {"type": "content", "content": " world"},
            {"type": "response", "content": "Hello world"},
            {"type": "done"},
        ])
        self.assertEqual(result, "Hello world")
        self.assertEqual(frames, [
            {"type": "content", "content": "Hello"},
            {"type": "content", "content": " world"},
        ])

    def test_response_only_reply_still_reports_and_strips_the_header(self):
        result, frames = self._run([
            {"type": "response", "content": "[LANG:fr]\nBonjour"},
            {"type": "done"},
        ])
        self.assertEqual(result, "Bonjour")
        self.assertEqual(frames, [{"type": "lang", "lang": "fr"}])

    def test_tool_call_envelope_is_not_touched(self):
        envelope = json.dumps({"type": "tool_calls", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "read_file", "arguments": "{}"}}]})
        result, frames = self._run([
            {"type": "response", "content": envelope},
            {"type": "done"},
        ])
        self.assertEqual(result, envelope)
        self.assertEqual(frames, [])

    def test_lang_frame_is_emitted_once(self):
        result, frames = self._run([
            {"type": "content", "content": "[LANG:en]\nHi"},
            {"type": "response", "content": "[LANG:en]\nHi"},
            {"type": "done"},
        ])
        self.assertEqual(result, "Hi")
        self.assertEqual([f for f in frames if f["type"] == "lang"], [{"type": "lang", "lang": "en"}])


class PromptAndUiContractTests(unittest.TestCase):
    def test_prompt_rule_is_small_and_asks_for_the_header(self):
        with client_import_root():
            from app.prompts import RESPONSE_LANG_RULE
        self.assertIn("[LANG:xx]", RESPONSE_LANG_RULE)
        self.assertIn("control header", RESPONSE_LANG_RULE)
        self.assertLess(len(RESPONSE_LANG_RULE), 500)

    def test_websocket_routes_the_lang_frame_to_voice_ui(self):
        src = (CLIENT / "static" / "ui" / "websocket.js").read_text(encoding="utf-8")
        self.assertIn("data.type === 'lang'", src)
        self.assertIn("VoiceUI.onStreamLang(convId, data.lang || '')", src)

    def test_voice_ui_opens_speech_on_the_lang_frame(self):
        src = (CLIENT / "static" / "ui" / "voice-ui.js").read_text(encoding="utf-8")
        self.assertIn("function onStreamLang(convId, lang)", src)
        self.assertIn("onStreamLang", src.split("return {")[-1])
        chunk = src[src.index("function onStreamChunk"):src.index("function onStreamReset")]
        self.assertIn("if (isAgentic) return;", chunk)    # wait for the lang frame
        self.assertNotRegex(src, r"\\\[LANG:")

    def test_no_language_detection_anywhere(self):
        voice = (CLIENT / "static" / "ui" / "voice-ui.js").read_text(encoding="utf-8")
        self.assertNotIn("_detectAnswerLang", voice)
        self.assertNotIn("_extractLangTag", voice)

        engine = (CLIENT / "app" / "addons" / "tts" / "supertonic" / "engine.py").read_text(encoding="utf-8")
        self.assertNotIn("detect_language", engine)
        self.assertIn('lang = lang or "en"', engine)

        text_utils = (CLIENT / "app" / "addons" / "tts" / "supertonic" / "text_utils.py").read_text(encoding="utf-8")
        self.assertNotIn("def detect_language", text_utils)

        for rel in ("CLIENT/client_config/addons.json", "CLIENT/client_config/addons.example.json"):
            self.assertNotIn("detect_language", (ROOT / rel).read_text(encoding="utf-8"), rel)

        settings = (CLIENT / "static" / "ui" / "addons-settings.js").read_text(encoding="utf-8")
        self.assertNotIn("ttsDetect", settings)
        self.assertNotIn("detect_language", settings)

        html = (CLIENT / "static" / "main_page" / "10-settings-addons-tts.html").read_text(encoding="utf-8")
        self.assertNotIn("ttsDetect", html)

        with client_import_root():
            from app.addons.tts.supertonic import text_utils as tu
            self.assertFalse(hasattr(tu, "detect_language"))
            from app.addons.config import TtsConfig
            self.assertNotIn("detect_language", TtsConfig.__dataclass_fields__)


if __name__ == "__main__":
    unittest.main()
