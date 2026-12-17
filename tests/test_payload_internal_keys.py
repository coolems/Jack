"""Internal CLIENT metadata must never ride a message into a provider payload.

The CLIENT caches token counts on the message dicts (`_est_tokens` from the chars/4 pass,
`_exact_tokens` from the server tokenizer) and tags messages with `_protect`,
`_image_paths`, `_file_contents`. Every payload builder strips those keys before the
request leaves the process - `_exact_tokens` was added to `token_counter.py` later and was
missing from all three builders, so it leaked to llama.cpp / DeepSeek / OpenAI.
"""

from app.providers.deepseek.payload import (
    build_deepseek_payload,
    transform_llama_payload as deepseek_from_llama,
)
from app.providers.llama.payload import build_llama_payload
from app.providers.openai.payload import (
    build_openai_payload,
    transform_llama_payload as openai_from_llama,
)

INTERNAL = {
    "_est_tokens": 1234,
    "_exact_tokens": 2345,
    "_protect": True,
    "_image_paths": ["x.png"],
    "_file_contents": ["hello"],
}


def _messages():
    """A plain user turn plus an assistant tool_calls turn, each carrying every internal key."""
    user = {"role": "user", "content": "read the log", **INTERNAL}
    assistant = {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"}}],
        **INTERNAL,
    }
    tool = {"role": "tool", "tool_call_id": "c1", "content": "log body", **INTERNAL}
    return [user, assistant, tool]


def _assert_clean(messages):
    assert len(messages) == 3
    for m in messages:
        leaked = INTERNAL.keys() & m.keys()
        assert not leaked, f"internal keys leaked into payload message: {sorted(leaked)}"
        # The real payload fields survived the strip.
        assert m["role"] in ("user", "assistant", "tool")


def test_llama_payload_strips_exact_tokens():
    msgs = _messages()
    out = build_llama_payload("m.gguf", msgs, stream=True)
    _assert_clean(out["messages"])


def test_openai_payload_strips_exact_tokens():
    out = build_openai_payload("gpt-4o", _messages(), stream=True)
    _assert_clean(out["messages"])


def test_deepseek_payload_strips_exact_tokens():
    out = build_deepseek_payload("deepseek-chat", _messages(), stream=True)
    _assert_clean(out["messages"])


def test_relay_preview_transforms_strip_exact_tokens():
    """The build_payload() preview path goes llama -> transform; it must clean the same keys."""
    llama = build_llama_payload("gpt-4o", _messages(), stream=True)
    _assert_clean(openai_from_llama(llama)["messages"])
    _assert_clean(deepseek_from_llama(llama)["messages"])


def test_stripping_does_not_mutate_the_caller_messages():
    """The live history dicts keep their caches - only the outgoing copy is cleaned."""
    msgs = _messages()
    build_llama_payload("m.gguf", msgs)
    build_openai_payload("gpt-4o", msgs)
    build_deepseek_payload("deepseek-chat", msgs)
    for m in msgs:
        assert m["_exact_tokens"] == 2345
        assert m["_est_tokens"] == 1234
