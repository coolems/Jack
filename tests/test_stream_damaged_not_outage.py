"""A stream cut by the SSE output limit is INCOMPLETE, not a backend outage.

The empty-generation guard in the llama stream raised BackendUnavailableError when a
stream ended with no text and no finish_reason - including the case where
stream_completion had just marked it `damaged` (output exceeded MAX_STREAM_JSON_BYTES).
An outage is recoverable and makes the CLIENT resume/retry the turn; an oversized
answer is not, so it must exit as a truncated result instead.
"""

import asyncio
import json
from unittest.mock import patch

import httpx

from app.providers.llama import streaming
from app.providers.stream_completion import StreamCompletion


def _sse(delta, finish_reason=None, done=True):
    chunk = {"choices": [{"delta": delta, "finish_reason": finish_reason}]}
    return httpx.Response(200, text="data: " + json.dumps(chunk) + "\n\n"
                                   + ("data: [DONE]\n\n" if done else ""))


def _generate(*responses):
    async def run():
        pending = iter(responses)

        def handle(request):
            if request.url.path == "/health":
                return httpx.Response(200)
            return next(pending)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            with patch.object(streaming._chat_stream, "get_async_client", return_value=client):
                return await streaming.chat_stream(
                    "http://mock-backend", 10, "test-model",
                    [{"role": "user", "content": "test"}], None,
                )

    return asyncio.run(run())


def test_oversize_stream_is_truncated_not_backend_unavailable():
    with patch("app.providers.stream_completion.MAX_STREAM_JSON_BYTES", 100):
        text, stats = _generate(_sse({"content": "a" * 101}, "stop"))
    assert text == ""
    assert stats.truncated is True


def test_genuinely_empty_stream_is_still_a_backend_outage():
    from app.providers.llama.errors import BackendUnavailableError

    with patch("app.providers.stream_completion.MAX_STREAM_JSON_BYTES", 10 ** 6):
        try:
            _generate(_sse({}, None, done=False))
        except BackendUnavailableError:
            pass
        else:
            raise AssertionError("an empty, undamaged stream must stay a recoverable outage")


def test_damaged_flag_comes_from_the_size_cap():
    completion = StreamCompletion()
    assert completion.accept_event("x" * 50) is True
    with patch("app.providers.stream_completion.MAX_STREAM_JSON_BYTES", 10):
        assert StreamCompletion().accept_event("x" * 50) is False
