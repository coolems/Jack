"""Shared vocabulary for the per-model thinking-effort modules in this folder.

Every OpenAI model family gets its OWN file here (gpt.py, o_series.py, ...) because the
families disagree on how reasoning is controlled; nothing is merged into one default.
This module holds only the pieces they genuinely share:

* EFFORT_RANK   - canonical ordering of known effort spellings, cheapest first, used
                  when a policy has to pick the nearest level from an odd ladder.
* order_efforts - sort any list of effort spellings by EFFORT_RANK (unknown ones keep
                  their relative order at the end).

Pure data: no imports beyond stdlib typing, no network, no config.
"""

from __future__ import annotations

from typing import Iterable, List

# Ranking of known effort spellings, cheapest first. Unknown spellings keep template order.
EFFORT_RANK = ("none", "off", "low", "medium", "high", "xhigh")


def rank_efforts(efforts: Iterable[str]) -> List[str]:
    """Order effort spellings by EFFORT_RANK; unknown ones keep their relative order."""
    ordered = [e for e in EFFORT_RANK if e in efforts]
    ordered += [e for e in efforts if e not in ordered]
    return ordered