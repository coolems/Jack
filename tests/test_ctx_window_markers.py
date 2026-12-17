"""Regression checks for llama.cpp context-window overflow detection (2026-12-09).

The crash behind this: a llama.cpp node answered HTTP 400 with
    request (5429 tokens) exceeds the available context size (4096 tokens)
but _is_context_window_exceeded / _parse_context_window_400 only knew the older
"request exceeds the context window: prompt (N/M tokens) > Z" wording, so the typed
ContextWindowExceededError (and its prompt_tokens / context_window) was never produced,
_strata_error relabelled it as a bare RuntimeError, and the CLIENT got a non-recoverable
fatal. These tests pin BOTH wordings and the field-preservation through the Strata reword.

The SERVER modules cannot be imported wholesale here (importing ``config`` pulls a heavy
dependency graph), so the pure helpers are extracted from their source files with exec() —
the SAME text the server runs — and exercised directly.

Second round (same day): the fix must not REFUSE on a chars/4 guess. The engine hard-rejects an
oversized prompt (HTTP 400 with the real counts) and never truncates input, so the request is
retried by the CLIENT with less history; the estimate is only used to size the OUTPUT clamp, and
only above _TOKENIZE_PROBE_WINDOW_FRACTION does the engine's own /tokenize supply the exact
count. These tests pin that behaviour and the estimate-free probe helpers.
"""
import asyncio
import importlib.util
import json
import logging
import re
import textwrap
import unittest
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]

# --- load errors.py (dependency-free) to get the real ContextWindowExceededError ---
_errors_spec = importlib.util.spec_from_file_location(
    "llama_errors_under_test", ROOT / "app" / "providers" / "llama" / "errors.py")
_errors_mod = importlib.util.module_from_spec(_errors_spec)
_errors_spec.loader.exec_module(_errors_mod)
ContextWindowExceededError = _errors_mod.ContextWindowExceededError
BackendUnavailableError = _errors_mod.BackendUnavailableError


def _exec_streaming_helpers():
    """Extract and exec the pure context-window helpers from the split streaming package.

    streaming.py was split into streaming/_errors.py (markers + detection) and
    streaming/_context_guard.py (tokenize probe). Both stay config-free, so exec-ing their
    source still avoids the heavy ``config`` graph. The context-guard module's own imports
    are stripped and re-provided via ``ns`` (same as the old single-file extraction).
    """
    ns = {"re": re, "json": json, "Optional": Optional,
          "logger": logging.getLogger("test.streaming")}

    err_src = (ROOT / "app" / "providers" / "llama" / "streaming" / "_errors.py").read_text(encoding="utf-8")
    exec(compile(err_src, "<streaming-errors>", "exec"), ns)

    cg_path = ROOT / "app" / "providers" / "llama" / "streaming" / "_context_guard.py"
    cg_src = cg_path.read_text(encoding="utf-8")
    cg_lines = [ln for ln in cg_src.splitlines()
                if not ln.lstrip().startswith(("import ", "from ", "logger ="))]
    exec(compile("\n".join(cg_lines), "<streaming-context-guard>", "exec"), ns)
    return ns


def _exec_strata_strata_error():
    """Extract and exec the _strata_error method from strata/provider.py."""
    src = (ROOT / "app" / "providers" / "strata" / "provider.py").read_text(encoding="utf-8")
    start = src.index("    def _strata_error(self, exc: Exception) -> Exception:")
    end = src.index("    # ---- chat_stream")
    ns = {
        "BackendUnavailableError": BackendUnavailableError,
        "ContextWindowExceededError": ContextWindowExceededError,
    }
    exec(compile(textwrap.dedent(src[start:end]), "<strata-strata_error>", "exec"), ns)
    return ns


LLAMA_BODY = ('{"error":{"message":"request (5429 tokens) exceeds the available '
              'context size (4096 tokens), try increasing it",'
              '"type":"exceed_context_size_error","n_prompt_tokens":5429,"n_ctx":4096}}')
OLD_BODY = "request exceeds the context window: prompt (305082/321877 tokens) > 262144"
BASALT_ROOM_BODY = ("request exceeds the context window: prompt (68020 tokens) leaves no room "
                    "to answer in the context (65536); requests are never truncated")
BASALT_OVERFLOW_BODY = ("request exceeds the context window: prompt (60000 tokens) + max tokens "
                        "(10000) exceeds the context (65536); requests are never truncated. "
                        "Send a smaller max_tokens (at most 5528 here)")


class ContextWindowMarkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.h = _exec_streaming_helpers()

    def test_llamacpp_wording_is_recognized(self):
        self.assertTrue(self.h["_is_context_window_exceeded"](400, LLAMA_BODY))

    def test_llamacpp_wording_parses_numbers(self):
        self.assertEqual(self.h["_parse_context_window_400"](LLAMA_BODY), (5429, 4096))

    def test_old_wording_still_parses(self):
        self.assertEqual(self.h["_parse_context_window_400"](OLD_BODY), (305082, 262144))

    def test_basalt_room_wording_parses(self):
        self.assertTrue(self.h["_is_context_window_exceeded"](400, BASALT_ROOM_BODY))
        self.assertEqual(self.h["_parse_context_window_400"](BASALT_ROOM_BODY), (68020, 65536))

    def test_basalt_overflow_wording_parses(self):
        self.assertTrue(self.h["_is_context_window_exceeded"](400, BASALT_OVERFLOW_BODY))
        self.assertEqual(self.h["_parse_context_window_400"](BASALT_OVERFLOW_BODY), (60000, 65536))

    def test_unrelated_body_is_not_exceeded(self):
        self.assertFalse(self.h["_is_context_window_exceeded"](400, '{"error":"bad field"}'))
        self.assertEqual(self.h["_parse_context_window_400"]('{"error":"bad field"}'), (None, None))

    def test_non_400_status_is_not_exceeded(self):
        self.assertFalse(self.h["_is_context_window_exceeded"](500, LLAMA_BODY))


class StrataErrorPreservationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fn = staticmethod(_exec_strata_strata_error()["_strata_error"])

    def test_context_window_fields_survive_reword(self):
        err = ContextWindowExceededError(
            "llama.cpp returned HTTP 400: " + LLAMA_BODY,
            model="inkling-2-mini", prompt_tokens=5429, context_window=4096,
            reason=LLAMA_BODY,
        )
        class _Fake:  # _strata_error only touches _api_url on the ConnectionError branch
            _api_url = "http://127.0.0.1:1"
        out = self.fn(_Fake(), err)
        self.assertIsInstance(out, ContextWindowExceededError)
        self.assertIn("Strata", str(out))
        self.assertNotIn("llama.cpp", str(out))
        self.assertEqual(out.prompt_tokens, 5429)
        self.assertEqual(out.context_window, 4096)


class _FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class _FakeClient:
    """Records the probe and answers one scripted response."""

    def __init__(self, response):
        self.response = response
        self.calls = []

    async def post(self, url, json=None, timeout=None):
        self.calls.append((url, json, timeout))
        return self.response


def _install_client(ns, response):
    client = _FakeClient(response)

    async def _get_client():
        return client

    ns["get_async_client"] = _get_client
    return client


class TokenizerProbeTests(unittest.TestCase):
    """The exact-count probe must be advisory: never fail, never invent a number."""

    @classmethod
    def setUpClass(cls):
        cls.h = _exec_streaming_helpers()

    def _count(self, api_url, text):
        return asyncio.run(self.h["_count_prompt_tokens"](api_url, text))

    def test_empty_text_returns_none(self):
        self.assertIsNone(self._count("http://127.0.0.1:1", ""))

    def test_unsupported_node_is_remembered_and_skipped(self):
        api_url = "http://127.0.0.1:9/unsupported"
        client = _install_client(self.h, _FakeResponse(404))
        self.assertIsNone(self._count(api_url, "hello"))
        self.assertEqual(len(client.calls), 1)
        # second call must not touch the network again
        self.assertIsNone(self._count(api_url, "hello"))
        self.assertEqual(len(client.calls), 1)

    def test_token_list_is_counted(self):
        _install_client(self.h, _FakeResponse(200, {"tokens": [1, 2, 3, 4, 5]}))
        self.assertEqual(self._count("http://127.0.0.1:8", "hello world"), 5)

    def test_odd_body_falls_back_to_none(self):
        _install_client(self.h, _FakeResponse(200, {"nope": 1}))
        self.assertIsNone(self._count("http://127.0.0.1:7", "hello"))

    def test_transport_error_falls_back_to_none(self):
        async def _boom():
            raise RuntimeError("connect failed")
        self.h["get_async_client"] = _boom
        self.assertIsNone(self._count("http://127.0.0.1:6", "hello"))

    def test_probe_text_includes_text_tool_calls_and_tool_schema(self):
        messages = [
            {"role": "system", "content": "SYS"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "f": "read_file"}]},
            {"role": "user", "content": [{"type": "text", "text": "HI"},
                                         {"type": "image_url", "image_url": {"url": "data:x"}}]},
        ]
        text, images = self.h["_prompt_text_for_tokenize"](messages, [{"name": "read_file"}])
        self.assertIn("SYS", text)
        self.assertIn("read_file", text)      # tool_calls arguments are tokenized too
        self.assertIn("HI", text)
        self.assertEqual(images, 1)           # image charged flat, base64 NOT in the text


class NoPreFlightRefusalTests(unittest.TestCase):
    """Regression pin: the server must NOT refuse a request on its chars/4 estimate."""

    def test_streaming_has_no_preflight_refusal(self):
        src = (ROOT / "app" / "providers" / "llama" / "streaming" / "_chat_stream.py").read_text(encoding="utf-8")
        self.assertNotIn("pre-flight context guard", src)
        self.assertIn("_TOKENIZE_PROBE_WINDOW_FRACTION", src)


class BasaltDeepNestingTests(unittest.TestCase):
    """A pathologically deep body must answer 400, never kill the connection with no reply."""

    def test_handler_catches_recursion_error(self):
        src = (ROOT / "providers" / "basalt" / "serve" / "handler.py").read_text(encoding="utf-8")
        self.assertIn("except RecursionError", src)
        self.assertIn("request body is too deeply nested", src)

    def test_monitor_pretty_print_survives_deep_body(self):
        # indent=2 uses the pure-Python encoder: without this the monitor raises before the reply.
        src = (ROOT / "providers" / "basalt" / "serve" / "monitor.py").read_text(encoding="utf-8")
        self.assertIn("except (TypeError, ValueError, RecursionError)", src)
        self.assertIn("<request body too deeply nested to display>", src)


if __name__ == "__main__":
    unittest.main()
