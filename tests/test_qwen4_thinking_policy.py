"""ThinkingPolicy against the Qwen4/Basalt 'off' effort vocabulary.

The Basalt Qwen4 encoder accepts reasoning_effort xhigh/high/low/off and REFUSES a request
that pairs enable_thinking with an effort ('conflict thinking settings', HTTP 400). The policy
must translate the canonical UI levels onto that vocabulary without ever producing such a pair.
"""

import importlib.util
import sys
import types
from pathlib import Path

_PROVIDERS_DIR = Path(__file__).resolve().parents[1] / "app" / "providers"
_LLAMA_DIR = _PROVIDERS_DIR / "llama"
_BASALT_DIR = _PROVIDERS_DIR / "basalt"
_THINKING_PY = _LLAMA_DIR / "thinking.py"

# Load llama/thinking.py + basalt/thinking_effort/ directly: importing app.providers.*
# pulls httpx/ctypes, which the sandbox may block; these modules are pure parsing by design.
# Stub package mirrors app.providers so `...llama.thinking` from a family module resolves.
_prov = types.ModuleType("_thinking_under_test")
_prov.__path__ = [str(_PROVIDERS_DIR)]
sys.modules.setdefault("_thinking_under_test", _prov)

_llama = types.ModuleType("_thinking_under_test.llama")
_llama.__path__ = [str(_LLAMA_DIR)]
sys.modules["_thinking_under_test.llama"] = _llama
# No submodule_search_locations here: thinking.py is a MODULE, not a package - giving
# it search locations would make its __package__ itself, breaking '..' relative imports.
_spec = importlib.util.spec_from_file_location("_thinking_under_test.llama.thinking", _THINKING_PY)
_mod = importlib.util.module_from_spec(_spec)
sys.modules["_thinking_under_test.llama.thinking"] = _mod
_spec.loader.exec_module(_mod)
ThinkingPolicy = _mod.ThinkingPolicy
normalize_mode = _mod.normalize_mode

_basalt = types.ModuleType("_thinking_under_test.basalt")
_basalt.__path__ = [str(_BASALT_DIR)]
sys.modules["_thinking_under_test.basalt"] = _basalt

# The per-model mechanism package under test (same stub-package trick as above).
_te_dir = _BASALT_DIR / "thinking_effort"
_te_init_spec = importlib.util.spec_from_file_location(
    "_thinking_under_test.basalt.thinking_effort",
    _te_dir / "__init__.py", submodule_search_locations=[str(_te_dir)])
_te_init = importlib.util.module_from_spec(_te_init_spec)
sys.modules["_thinking_under_test.basalt.thinking_effort"] = _te_init
_te_init_spec.loader.exec_module(_te_init)
detect_family = _te_init.detect

# A template shaped like the Qwen4 node's: toggle + efforts low/high/xhigh/off.
QWEN4_TEMPLATE = """{%- if enable_thinking is undefined or enable_thinking is true %}
    {%- set resolved_reasoning_effort = reasoning_effort|default('high') %}
    {%- if resolved_reasoning_effort not in ('xhigh','high','low','off') %}
        {{- raise_exception('Unexpected reasoning effort ' ~ reasoning_effort) }}
    {%- endif %}
{%- endif %}"""


def _policy():
    return ThinkingPolicy.from_template(QWEN4_TEMPLATE, model_name="qwen4")


def test_off_is_a_level_not_an_effort_spelling():
    p = _policy()
    assert "off" in p.efforts
    # No canonical level may map to 'off': that would conflict with enable_thinking:true.
    for mode in ("low", "medium", "high"):
        assert p.map(mode) != "off"


def test_none_sends_only_the_off_word():
    p = _policy()
    kw = p.kwargs("none")
    assert kw == {"reasoning_effort": "off"}
    assert "enable_thinking" not in kw   # pairing them is the encoder's 400


def test_levels_still_offered_and_mapped():
    p = _policy()
    assert p.levels()[:1] == ["none"]     # disabling is real via 'off'
    assert p.map("low") == "low"
    assert p.map("high") == "high"        # 'high' IS a template value here
    assert p.map("medium") in ("low", "high")   # nearest ranked level, never 'off'


def test_xhigh_is_its_own_ui_level_above_high():
    """A model declaring xhigh gets it as a distinct picker level; 'high' stays 'high'."""
    p = _policy()
    levels = p.levels()
    assert "xhigh" in levels
    assert levels.index("xhigh") > levels.index("high")   # above high, cheapest first
    assert p.map("xhigh") == "xhigh"
    assert p.kwargs("xhigh")["reasoning_effort"] == "xhigh"
    assert p.map("high") == "high"          # exact spelling wins over the top tier
    assert normalize_mode("max") == "xhigh" # alias points at the new top level


def test_models_without_off_keep_old_behaviour():
    tpl = """{%- if enable_thinking is undefined or enable_thinking is true %}
        {%- set e = reasoning_effort|default('medium') %}
        {%- if e not in ('low','medium','high') %}{{- raise_exception('bad effort') }}{% endif %}
    {%- endif %}"""
    p = ThinkingPolicy.from_template(tpl, model_name="qwen3")
    assert p.kwargs("none") == {"enable_thinking": False}
    assert p.kwargs("low") == {"enable_thinking": True, "reasoning_effort": "low"}


# --- the two Basalt families stay separate policies -------------------------
# Basalt /props reports chat_template as the DIALECT source string (never Jinja text) plus a
# `basalt` key, so discovery must route on that - one policy per family mechanism.

QWEN4_PROPS = {
    "model_alias": "qwen4-35b-a3b-basalt-nvfp4",
    "chat_template": "qwen4 encoder (serve/models/qwen4_encoding.py)",
    "build_info": "basalt 0.7.0",
    "basalt": {"version": "0.7.0", "capabilities": []},
}
QWEN38_PROPS = {
    "model_alias": "qwen3.8-27b",
    "chat_template": "frontend.ChatTemplate(chat_template.jinja)",
    "build_info": "basalt 0.7.0",
    "basalt": {"version": "0.7.0", "capabilities": []},
}


def test_basalt_props_route_to_family_policies():
    q4 = ThinkingPolicy.from_props(QWEN4_PROPS)
    q38 = ThinkingPolicy.from_props(QWEN38_PROPS)
    assert q4.source == "basalt-qwen4"
    assert q38.source == "basalt-jinja"


def test_basalt_qwen4_encoder_vocabulary_only():
    p = ThinkingPolicy.from_props(QWEN4_PROPS)
    # The encoder's real words: xhigh/high/low/off - never 'medium' on the wire.
    assert set(p.efforts) == {"xhigh", "high", "low", "off"}
    assert p.map("medium") == "high"          # dialect maps medium->high; Jack sends 'high'
    assert p.map("high") == "high"            # exact spelling wins over the top tier
    assert p.map("xhigh") == "xhigh"
    assert p.kwargs("none") == {"reasoning_effort": "off"}   # toggle NEVER paired with effort
    kw = p.kwargs("high")
    assert kw == {"reasoning_effort": "high"} and "enable_thinking" not in kw


def test_basalt_qwen38_jinja_toggle_never_paired():
    p = ThinkingPolicy.from_props(QWEN38_PROPS)
    assert p.toggle is True
    assert "off" not in p.efforts             # no 'off' word exists in this dialect
    assert p.kwargs("none") == {"enable_thinking": False}
    kw = p.kwargs("high")                     # base Dialect rewrites high/max -> xhigh
    assert kw.get("enable_thinking") is True
    assert kw["reasoning_effort"] == "high"   # Basalt itself resolves it to xhigh server-side
    assert p.kwargs("low") == {"enable_thinking": True, "reasoning_effort": "low"}


def test_non_basalt_nodes_keep_template_discovery():
    props = dict(QWEN4_PROPS)
    del props["basalt"]
    # Without the `basalt` key the old GGUF route runs; a non-template string learns nothing.
    assert ThinkingPolicy.from_props(props).source == "none"


def test_unknown_model_gets_no_default_mechanism():
    """A Basalt payload matching no family module returns None -> template fallback."""
    unknown = {"chat_template": "some.other.dialect", "model_alias": "llama-70b",
               "basalt": {"version": "0.7.0"}}
    assert detect_family(unknown, model_name="llama-70b") is None
    # and from_props then falls back to GGUF discovery instead of guessing a policy
    assert ThinkingPolicy.from_props(unknown).source == "none"