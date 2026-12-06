"""Structural truncation-fix helpers (context compaction + pre-flight payload budget)."""

# Autouse fixture: CLIENT modules are imported as `app` (see _client_imports for why).
from tools.test_tools._client_imports import client_app_scope  # noqa: F401


def test_compact_trim_injects_earlier_context_summary():
    from utils.history_trimmer import safe_trim_history

    messages = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U" * 400},
        {"role": "assistant", "content": "A" * 400},
        {"role": "user", "content": "CURRENT", "_protect": True},
    ]
    out = safe_trim_history(
        messages, max_tokens=30, protected_ids=None, loop_start=3, compact=True,
    )
    assert out[0]["role"] == "system"
    assert out[1]["role"] == "user"
    assert "[EARLIER CONTEXT SUMMARY]" in out[1]["content"]
    assert out[-1]["content"] == "CURRENT"
    assert not any(m.get("content") == "U" * 400 for m in out)


def test_compact_trim_skips_summary_when_not_a_net_reduction():
    from utils.history_trimmer import safe_trim_history

    messages = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "short turn"},
        {"role": "assistant", "content": "tiny"},
        {"role": "user", "content": "CURRENT", "_protect": True},
    ]
    out = safe_trim_history(
        messages, max_tokens=12, protected_ids=None, loop_start=3, compact=True,
    )
    assert not any("[EARLIER CONTEXT SUMMARY]" in m.get("content", "") for m in out)


def test_oversized_tool_calls_flags_large_arguments():
    from logic.react_loop import _oversized_tool_calls, _tool_call_args_chars

    calls = [
        {"function": {"name": "write_file", "arguments": "x" * 20000}},
        {"function": {"name": "list_files", "arguments": "{}"}},
    ]
    flagged = _oversized_tool_calls(calls, 12000)
    assert [c["function"]["name"] for c in flagged] == ["write_file"]
    assert _tool_call_args_chars(calls[0]) == 20000
    assert _tool_call_args_chars(calls[1]) == 2
