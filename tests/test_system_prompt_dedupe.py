"""L5 (2026-12-15): the tool-turn system prompt states each rule ONCE.

The prompt (identity + tool contract + planning protocol) is CLIENT-owned
(CLIENT/app/prompts + CLIENT/app/dna). Before the dedupe: 11 068 chars (~2 770 tokens at
chars/4) sent on every provider call of a tool turn, with the loop-stop rule restated in
three sections, the plan protocol restated in five (structure / update / results /
behavioural-rules yaml / example workflow), and the workspace-root rule shipped twice
(SERVER 'YOUR ROOT FOLDER' section + the CLIENT per-turn 'WORKSPACE FOR THIS TURN' block).

After: the duplicate sections are gone; every unique rule is still present, worded the
same. The prompt was 9 664 chars (-1 404, -12.7%); 2026-12-15 added the shared HOW TO
WORK workflow rules for every model (10 414 chars).
"""

import os

from _client_imports import REPO, client_import_root


def _full_prompt():
    with client_import_root():
        from app.dna import get_agent
        from app.prompts import build_system_prompt

        return build_system_prompt(get_agent().get_identity(include_working_root=False))


def test_loop_stop_rule_is_stated_in_one_section():
    full = _full_prompt()
    assert "## IMPORTANT - WHEN TO STOP" not in full
    assert full.count("## AGENTIC LOOP CONTROL - CRITICAL RULE") == 1
    # the one sentence from the removed section that was not already in the loop section
    assert "If you already have all the information needed, respond directly without using tools." in full
    assert "a reply without a tool call IS the final answer and ends the loop" in full


def test_planning_protocol_has_no_restatement_sections():
    full = _full_prompt()
    assert "### Behavioral Rules" not in full
    assert "### Example Workflow" not in full
    assert "always_create_plan" not in full
    for heading in ("### FAST-TRACK RULE", "### Mandatory Plan Creation", "### Plan File Structure",
                    "### Update Protocol", "### Results Comparison & Self-Correction Loop"):
        assert heading in full, heading


def test_root_folder_rule_is_not_duplicated_in_the_prompt():
    full = _full_prompt()
    assert "## IMPORTANT - YOUR ROOT FOLDER" not in full
    assert not os.path.exists(os.path.join(REPO, "CLIENT", "app", "prompts", "persistent_plan_prompt.py"))
    with client_import_root():
        import app.prompts as prompts

        assert not hasattr(prompts, "PERSISTENT_PLAN_PROMPT")


def test_every_unique_rule_is_still_present():
    full = _full_prompt()
    for needle in ("## PATH ARGUMENTS", "## CONSENT DIALOGS", "## REMEMBER",
                   "## TOOL RESULTS - READ THEM CAREFULLY", "## PLANNING PROTOCOL",
                   "## RESPONSE RULES", "## You CANNOT change your working_root directory yourself.",
                   "## EXTERNAL PATH ACCESS", "Never commit without user consent",
                   "FAST-TRACK RULE", "plan_<YYYYMMDD_HHMM>.md"):
        assert needle in full, needle


def test_prompt_size_went_down():
    full = _full_prompt()
    # 2026-12-15: the general HOW TO WORK rules (read first / quote to prove / exact
    # arguments / one step at a time) apply to every model, not a per-engine section.
    # 2026-12-17: +1 REMEMBER bullet (Downloads: use the download_file tool, 232 chars);
    # measured 10 701 (was 10 469). Still under the pre-dedupe 11 068.
    assert len(full) < 10_800, len(full)  # was 11 068 before dedupe


def test_general_work_rules_are_in_the_shared_contract():
    full = _full_prompt()
    for needle in ("## HOW TO WORK - READ, THEN PROVE", "READ FIRST", "QUOTE TO PROVE",
                   "A BUG NEEDS PROOF", "EXACT TOOL ARGUMENTS", "ONE STEP AT A TIME"):
        assert needle in full, needle
    assert "BASALT" not in full
    assert not os.path.exists(os.path.join(REPO, "CLIENT", "app", "prompts", "basalt_model_prompt.py"))
