"""TokenStats window contract: 'unknown' is None, never a guessed number (review fix).

The old dataclass default (131072) matched nothing in the fleet (SERVER config is
185000; per-node windows come from ctx_per_slot / effective_context_window()). A stats
frame without a window used to adopt that stale literal into the live client trim
budget. These tests pin the new contract end to end:

  SERVER side (in-process, repo root owns `app`):
    - TokenStats() defaults context_window to None;
    - tokens_remaining is 0 while the window is unknown (never a made-up number);
    - a known window still computes remaining exactly as before;
    - to_dict() carries None through JSON unchanged (the wire shape is stable).

  CLIENT side (subprocess with CLIENT/ first on sys.path - both trees ship an `app`):
    - set_context_window(None) is a no-op: the live window keeps its previous value;
    - a positive window still adopts normally.
"""

import json
import os
import subprocess
import sys

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

_CLIENT = os.path.join(_REPO, "CLIENT")


def test_unknown_window_is_none_and_remaining_is_zero():
    from app.providers.token_stats import TokenStats

    stats = TokenStats(prompt_tokens=1000, generated_tokens=500)
    assert stats.context_window is None
    assert stats.tokens_remaining == 0
    payload = json.loads(json.dumps(stats.to_dict()))   # wire round-trip stays valid
    assert payload["context_window"] is None
    assert payload["tokens_remaining"] == 0


def test_known_window_still_computes_remaining():
    from app.providers.token_stats import TokenStats

    stats = TokenStats(prompt_tokens=1000, generated_tokens=500, context_window=4096)
    assert stats.tokens_remaining == 4096 - 1000 - 500
    assert json.loads(json.dumps(stats.to_dict()))["context_window"] == 4096


def test_client_ignores_a_missing_window_instead_of_adopting_a_literal():
    """push_token_stats feeds set_context_window(stats.context_window) on every frame.

    With the fix, a frame whose key is absent yields None -> the setter must keep the
    previously adopted window untouched (no silent shrink to a hardcoded number).
    """
    code = (
        "import sys\n"
        f"sys.path.insert(0, r'{_CLIENT}')\n"
        "from client_config.config import set_context_window, get_context_window\n"
        "# simulate a window already learned from auth_ok / an earlier stats frame\n"
        "assert set_context_window(262144, 'test') == 262144\n"
        "# a stats frame WITHOUT context_window now builds TokenStats(context_window=None)\n"
        "assert set_context_window(None, 'provider stats') == 262144\n"
        "assert get_context_window() == 262144\n"
        "# a real window still adopts\n"
        "assert set_context_window(185000, 'provider stats') == 185000\n"
        "print('CLIENT_OK')\n"
    )
    env = {**os.environ}
    env.pop("PYTHONPATH", None)
    result = subprocess.run([sys.executable, "-c", code], cwd=_REPO, capture_output=True,
                            text=True, timeout=90, env=env)
    assert result.returncode == 0, result.stderr[-1500:]
    assert "CLIENT_OK" in result.stdout


if __name__ == "__main__":
    for _name, _fn in sorted(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            _fn()
            print(f"{_name} passed")
    print("token-stats unknown-window checks passed")