"""`xhigh` is a first-class canonical thinking level (Muse Glimmer).

Before this: MODES stopped at 'high', normalize_mode() collapsed 'xhigh' to
'high', and levels() never offered it - so a model declaring low/medium/high/xhigh
(Muse Glimmer 1.5, Qwen4) showed only three rungs, and 'high' silently sent
the model's xhigh on the wire. Now 'xhigh' is offered only when it names a wire
value distinct from 'high', and 'high' names its own spelling when the model
declares one.
"""

import unittest

from app.providers.llama.thinking import MODES, ThinkingPolicy, normalize_mode
from app.providers.deepseek.thinking import DeepSeekThinkingPolicy
from app.providers.openai.thinking import OpenAIThinkingPolicy

# Muse Glimmer 1.5's effort guard: only low/medium/high/xhigh are accepted.
GLIMMER_TEMPLATE = (
    "{{- set reasoning_effort_map = {'low': 8, 'medium': 32, 'high': 256, 'xhigh': 512} -}}"
    "{%- if not (reasoning_effort is string and reasoning_effort in reasoning_effort_map) -%}"
    "{{- raise_exception('Unsupported reasoning_effort: ' ~ reasoning_effort ~ "
    "'. Expected one of: low, medium, high, xhigh.') -}}{%- endif -%}"
)


def glimmer():
    return ThinkingPolicy.from_template(GLIMMER_TEMPLATE, model_name="muse-glimmer-1.5-30b")


class TestGlimmerXhigh(unittest.TestCase):
    def test_xhigh_is_canonical(self):
        self.assertIn("xhigh", MODES)
        self.assertEqual(normalize_mode("xhigh"), "xhigh")
        self.assertEqual(normalize_mode(" XHigh "), "xhigh")
        # Synonyms still land on the top rung, as before.
        self.assertEqual(normalize_mode("highest"), "high")
        self.assertEqual(normalize_mode("max"), "high")

    def test_template_discovers_all_four_efforts(self):
        policy = glimmer()
        self.assertEqual(policy.efforts, ["low", "medium", "high", "xhigh"])
        self.assertEqual(policy.levels(), ["low", "medium", "high", "xhigh"])
        self.assertFalse(policy.can_disable)  # Glimmer always reasons

    def test_wire_values(self):
        policy = glimmer()
        # 'high' names its own spelling when the model declares one; 'xhigh' is
        # the distinct top rung above it.
        self.assertEqual(policy.map("high"), "high")
        self.assertEqual(policy.map("xhigh"), "xhigh")
        self.assertEqual(policy.kwargs("high"), {"reasoning_effort": "high"})
        self.assertEqual(policy.kwargs("xhigh"), {"reasoning_effort": "xhigh"})
        self.assertEqual(policy.kwargs("medium"), {"reasoning_effort": "medium"})
        # Still cannot be told not to think.
        self.assertEqual(policy.kwargs("none"), {})

    def test_describe_carries_xhigh_level_and_budget(self):
        described = glimmer().describe()
        self.assertEqual(described["levels"], ["low", "medium", "high", "xhigh"])
        self.assertIn("xhigh", described["budgets"])

    def test_merge_of_two_glimmer_policies_keeps_xhigh(self):
        merged = ThinkingPolicy.merge([glimmer(), glimmer()])
        self.assertEqual(merged.levels(), ["low", "medium", "high", "xhigh"])


class TestThreeTierModelHasNoDuplicateXhigh(unittest.TestCase):
    def test_high_is_already_the_top_rung(self):
        policy = ThinkingPolicy(efforts=["low", "medium", "high"])
        self.assertEqual(policy.levels(), ["low", "medium", "high"])
        # The wire value is still reachable; it is just not offered twice.
        self.assertEqual(policy.map("xhigh"), "high")

    def test_only_two_tiers(self):
        # A low/high ladder: 'medium' falls back to its closest rank ('high', as before).
        policy = ThinkingPolicy(efforts=["low", "high"])
        self.assertEqual(policy.levels(), ["low", "medium", "high"])
        self.assertEqual(policy.map("xhigh"), "high")


class TestOtherDiscoveryPaths(unittest.TestCase):
    def test_from_reasoning_offers_xhigh(self):
        policy = ThinkingPolicy.from_reasoning(
            {"supported_efforts": ["low", "medium", "high", "xhigh"],
             "default_effort": "high"})
        self.assertEqual(policy.levels(), ["low", "medium", "high", "xhigh"])

    def test_from_override_offers_xhigh(self):
        policy = ThinkingPolicy.from_override(["low", "medium", "high", "xhigh"])
        self.assertEqual(policy.levels(), ["low", "medium", "high", "xhigh"])
        self.assertEqual(policy.kwargs("xhigh"), {"reasoning_effort": "xhigh"})


class TestHostedPolicies(unittest.TestCase):
    def test_deepseek_max_still_reachable(self):
        # DeepSeek reports ["low","high","max"]: its table maps canonical high ->
        # 'max'; 'xhigh' resolves to the same strongest word, so the picker keeps
        # its three rungs (no duplicate top tier).
        policy = DeepSeekThinkingPolicy.from_model(
            {"effort": {"supported_levels": ["low", "high", "max"],
                        "default_level": "high"}})
        self.assertEqual(policy.levels(), ["none", "low", "medium", "high"])
        self.assertEqual(policy.map("high"), "max")
        self.assertEqual(policy.map("xhigh"), "max")

    def test_deepseek_xhigh_effort_is_offered(self):
        policy = DeepSeekThinkingPolicy.from_model(
            {"effort": {"supported_levels": ["low", "medium", "high", "xhigh"],
                        "default_level": "high"}})
        self.assertIn("xhigh", policy.levels())
        self.assertEqual(policy.map("xhigh"), "xhigh")

    def test_openai_three_tiers_have_no_xhigh(self):
        policy = OpenAIThinkingPolicy.from_model({"efforts": ["low", "medium", "high"]})
        self.assertEqual(policy.levels(), ["low", "medium", "high"])
        self.assertEqual(policy.map("xhigh"), "high")

    def test_openai_xhigh_effort_is_offered(self):
        policy = OpenAIThinkingPolicy.from_model(
            {"efforts": ["low", "medium", "high", "xhigh"]})
        self.assertIn("xhigh", policy.levels())
        self.assertEqual(policy.map("xhigh"), "xhigh")


if __name__ == "__main__":
    unittest.main()
