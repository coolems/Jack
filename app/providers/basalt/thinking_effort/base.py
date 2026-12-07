"""Shared vocabulary for the per-model thinking-effort modules in this folder.

Every model family gets its OWN file here (qwen4.py, qwen3x.py, ...) because the
serving stacks disagree on how reasoning is controlled; nothing is merged into one
default. This module holds only the pieces they genuinely share:

* OFF_EFFORT   - the wire word that turns thinking off by itself ('off'). A family
                 whose encoder knows it must send it ALONE: pairing any toggle bool
                 with an effort word is refused ("conflict thinking settings").
* EFFORT_RANK  - canonical ordering of known effort spellings, cheapest first, used
                 when a policy has to pick the nearest level from an odd ladder.

Pure data: no imports, no network, no config.
"""

from __future__ import annotations

# The model's 'off' effort spelling (Qwen4/Basalt encoder vocabulary).
OFF_EFFORT = "off"

# Ranking of known effort spellings, cheapest first. Unknown spellings keep template order.
EFFORT_RANK = ("none", "off", "low", "medium", "high", "xhigh")


def rank_efforts(efforts) -> list:
    """Order effort spellings by EFFORT_RANK; unknown ones keep their relative order."""
    ordered = [e for e in EFFORT_RANK if e in efforts]
    ordered += [e for e in efforts if e not in ordered]
    return ordered