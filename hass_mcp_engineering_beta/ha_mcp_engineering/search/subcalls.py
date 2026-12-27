"""Two bounds native ``ha_search`` keeps from its former sub-calls.

HAMCP-877: the sub-call that paged ha-mcp for flow helpers is gone. Native
search reads every bucket itself (HAMCP-481, HAMCP-537, HAMCP-447, HAMCP-643)
and needs two things from this module: the whole-scan deadline, and the rule
for a query that must not match a body (HAMCP-501 W6 F1).
"""

from __future__ import annotations

from . import scoring

# The whole-scan deadline of one bucket, in seconds (HAMCP-481 design section
# 2.6).
SCAN_DEADLINE_SECONDS = 60.0


# The A'+ trigger (decided by Josh as relayed by the architect, 2026-11-26).
# ha-mcp 9.2.0 scores a numeric body leaf by its ``str()`` with no scrub
# (``search_score.py`` ``_leaf_exact_score`` and ``_collect_string_leaves``),
# and ``str()`` of a YAML number, date or time uses these characters (after
# ``lower()``); the "inf" and "nan" forms are narrowed out (disclosed).
_NUMERIC_CHARS = frozenset("0123456789.+-e:t ")


def body_match_unsafe(query: str, exact_match: bool) -> bool:
    """Whether a route body match could confirm an unscrubbed numeric secret.

    Exact mode: the stripped, lowercased query is non-empty and every
    character is a number's. Fuzzy mode: that, or any query token holds a
    digit (the ratio of a digit-free token to a number's tokens stays under
    the fuzzy threshold, "inf" and "nan" aside).
    """

    q = query.strip().lower()
    if not q:
        return False
    if all(char in _NUMERIC_CHARS for char in q):
        return True
    return not exact_match and any(
        any("0" <= char <= "9" for char in token) for token in scoring.tokenize(q)
    )
