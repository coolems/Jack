"""DNA + system prompt on the CLIENT (CLIENT-owned app.dna + app.prompts).

The agent identity (identity.json) and the prompt contract (generic_tool_prompt.py,
planning_prompt.py, builder.py) are CLIENT-owned code now: nothing about them is
delivered over the wire. These tests pin the package layout and the two prompt
variants the loop builds (tool turn vs plain chat).

Run:  python -m pytest tests/tool_tests/test_dna_and_prompt.py -v
"""

import json
import os

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CLIENT_APP = os.path.join(_REPO_ROOT, "CLIENT", "app")
CLIENT_DNA = os.path.join(CLIENT_APP, "dna")
CLIENT_PROMPTS = os.path.join(CLIENT_APP, "prompts")
CLIENT_TOOLS = os.path.join(_REPO_ROOT, "CLIENT", "tools")


def _p(rel):
    return os.path.join(_REPO_ROOT, rel)


def test_dna_package_imports():
    import app.dna as dna

    assert callable(dna.get_agent)
    agent = dna.get_agent()
    text = agent.get_identity(include_working_root=False)
    assert text.startswith("Your name is ")
    assert "## Personality" in text and "## My Goals" in text


def test_dna_is_not_a_tool_folder():
    assert not os.path.exists(os.path.join(CLIENT_TOOLS, "builtin", "dna")), \
        "DNA is agent identity, not a tool category"
    assert not os.path.exists(os.path.join(CLIENT_TOOLS, "dna"))
    assert not os.path.exists(os.path.join(CLIENT_TOOLS, "builtin", "agent_prompt"))


def test_no_learning_pipeline_left():
    for path in (os.path.join(CLIENT_DNA, "learning.py"),
                 os.path.join(CLIENT_TOOLS, "builtin", "dna"),
                 os.path.join(CLIENT_DNA, "lessons.json"),
                 os.path.join(CLIENT_DNA, "intelligence.json")):
        assert not os.path.exists(path), f"{path} should be gone"
    src = open(_p("CLIENT/logic/tool_executor.py"), encoding="utf-8").read()
    assert "lesson_manager" not in src and "_LESSONS_INJECTION_ENABLED" not in src


def test_dna_identity_lives_next_to_the_package():
    """DNA is CLIENT-owned: identity.json sits inside CLIENT/app/dna and is the source
    used when no in-memory payload is installed."""
    identity = os.path.join(CLIENT_DNA, "identity.json")
    assert os.path.isfile(identity)
    with open(identity, encoding="utf-8") as fh:
        data = json.load(fh)
    assert "core_identity" in data
    import app.dna as dna

    text = dna.get_agent().get_identity(include_working_root=False)
    assert data["core_identity"]["origin"] in text


def test_identity_reads_memory_payload_first():
    import app.dna as dna

    payload = {"identity.json": json.dumps({
        "core_identity": {"origin": "delivered"},
        "personality_traits": ["t"], "value_scale": {"honesty": 60},
        "behavior_rules": ["r"], "evolution_protocol": [], "constant_goals": ["g"],
    })}
    dna.set_dna_data(payload)
    try:
        assert "delivered" in dna.AgentDNA().get_identity(include_working_root=False)
    finally:
        dna.set_dna_data({})
    assert "delivered" not in dna.AgentDNA().get_identity(include_working_root=False)


def test_no_dna_or_prompt_code_is_delivered_as_shared_sources():
    """No code flows to the CLIENT: the shared tool sources are the local builtin
    modules only - there are no app.* delivery entries (app.dna / app.prompts are
    plain CLIENT packages on disk)."""
    from tools.remote_tools import local_sources

    sources = local_sources.get_shared_sources()
    assert sources
    assert not [k for k in sources if k.startswith("app.")]


def test_client_builds_both_prompt_variants():
    from app.dna import get_agent
    from app.prompts import build_chat_prompt, build_system_prompt

    dna_text = get_agent().get_identity(include_working_root=False)
    full = build_system_prompt(dna_text)
    chat = build_chat_prompt(dna_text)

    assert full.startswith(dna_text)
    assert "## AGENTIC LOOP CONTROL" in full          # tool contract
    assert "## PLANNING PROTOCOL" in full             # planning rules
    assert "## RESPONSE RULES" in full                # identity lock
    assert chat.startswith(dna_text)
    assert "## AGENTIC LOOP CONTROL" not in chat      # plain chat pays no tool contract
    assert "## RESPONSE RULES" in chat
    assert "{{TOOL_DESCRIPTIONS}}" not in full


def test_prompt_text_is_code_not_read_from_disk():
    """The prompt contract is CLIENT-owned Python constants; no prompt file is read
    at prompt time (only the DNA identity comes from identity.json)."""
    for fname in ("__init__.py", "builder.py", "generic_tool_prompt.py", "planning_prompt.py"):
        src = open(os.path.join(CLIENT_PROMPTS, fname), encoding="utf-8").read()
        assert "open(" not in src, f"{fname} must not read prompt text from disk"
