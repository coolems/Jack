"""Agent DNA - the agent's identity (name, personality, values, rules, goals).

CLIENT-owned package: ``identity.json`` lives next to this file. DNA is read-only:
the learning/lessons pipeline was removed, identity text is the only thing this
package produces.
"""

from .core import AgentDNA, dna_data, set_dna_data, set_dna_dir
from .get_agent import get_agent
from .name import AGENT_NAME, get_name, set_name

__all__ = [
    "AgentDNA",
    "get_agent",
    "get_name",
    "set_name",
    "AGENT_NAME",
    "set_dna_data",
    "set_dna_dir",
    "dna_data",
]
