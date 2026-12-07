"""Regression tests: per-family/per-generation thinking modules under each provider.

Covers the split into openai/thinking_effort/ (gpt vs o_series) and
deepseek/thinking_effort/ (v3 vs v4): family detection routes model ids to the right
module, wire bodies keep their documented shapes, and an unmatched id never gets a
guessed mechanism - it falls back to the generic builder instead.
"""

from app.providers.deepseek.thinking import DeepSeekThinkingPolicy, thinking_body
from app.providers.deepseek.thinking_effort import detect as ds_detect
from app.providers.openai.thinking import OpenAIThinkingPolicy, thinking_body as oa_body
from app.providers.openai.thinking_effort import detect as oa_detect


# ---- OpenAI: family routing -------------------------------------------------

def test_openai_gpt_family_routes_to_gpt_module():
    assert oa_detect("gpt-5.2").__name__.endswith("gpt")
    assert oa_detect("o3-mini").__name__.endswith("o_series")
    assert oa_detect("some-unknown-model") is None


def test_openai_reasoning_model_sends_top_level_effort():
    policy = OpenAIThinkingPolicy.from_model(
        {"efforts": ["low", "medium", "high"], "default": "medium"}, model_id="gpt-5.2")
    assert policy.source == "openai-gpt"
    assert oa_body(policy, "high") == {"reasoning_effort": "high"}
    # 'none' sends no key at all - OpenAI has no off word on this ladder.
    assert oa_body(policy, "none") == {}


def test_openai_o_series_none_never_becomes_an_explicit_key():
    policy = OpenAIThinkingPolicy.from_model(
        {"efforts": ["low", "medium", "high"]}, model_id="o3")
    assert policy.source == "openai-o-series"
    assert oa_body(policy, "medium") == {"reasoning_effort": "medium"}
    assert oa_body(policy, "none") == {}  # reasoning_effort='none' would be rejected


def test_openai_classic_model_gets_no_reasoning_keys():
    policy = OpenAIThinkingPolicy.from_model({}, model_id="gpt-4o")
    assert not policy.efforts
    assert oa_body(policy, "high") == {}


# ---- DeepSeek: generation routing -------------------------------------------

def test_deepseek_v4_ids_route_before_v3_catchall():
    # detect() returns each generation's builder; its built policy names the generation.
    v4_meta = {"effort": {"supported_levels": ["low", "high", "max"]}}
    assert DeepSeekThinkingPolicy.from_model(v4_meta, model_id="deepseek-v4-pro").source == \
        "deepseek-v4"
    assert DeepSeekThinkingPolicy.from_model(v4_meta, model_id="deepseek-flash").source == \
        "deepseek-v4"
    assert DeepSeekThinkingPolicy.from_model(v4_meta, model_id="deepseek-chat").source == \
        "deepseek-v3"
    assert ds_detect("") is None


def test_deepseek_v4_reads_its_own_reported_levels_and_default():
    policy = DeepSeekThinkingPolicy.from_model(
        {"effort": {"supported_levels": ["low", "high", "max"], "default_level": "high"}},
        model_id="deepseek-v4-pro")
    assert policy.source == "deepseek-v4"
    assert policy.default == "high"
    body = thinking_body(policy, "high")
    assert body == {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}
    assert thinking_body(policy, "none") == {"thinking": {"type": "disabled"}}


def test_deepseek_v3_mapping_is_low_high_max_not_identity():
    policy = DeepSeekThinkingPolicy.from_model(
        {"effort": {"supported_levels": ["low", "high", "max"]}}, model_id="deepseek-chat")
    assert policy.source == "deepseek-v3"
    assert thinking_body(policy, "medium")["reasoning_effort"] == "high"
    assert thinking_body(policy, "high")["reasoning_effort"] == "max"


def test_deepseek_unmatched_id_falls_back_to_generic_v3_shape():
    policy = DeepSeekThinkingPolicy.from_model({})
    assert policy.source == "deepseek-v3"
    assert thinking_body(policy, "none") == {"thinking": {"type": "disabled"}}