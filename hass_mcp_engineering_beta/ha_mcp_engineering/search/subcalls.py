"""What remains of the configuration sub-call of native ``ha_search``
(HAMCP-481 W3; retired by HAMCP-643, release 2.16.0).

Flow helpers used to come from an internal ``ha_search`` page scan through
ha-mcp, with a page-size ladder, scrub states and a body-match guard. They now
come from the config entries the engine reads (:mod:`.flow_helpers`), so no page
is sent and this module keeps only the one bound :mod:`.dashboards` shares.
"""

from __future__ import annotations

# The whole-scan deadline of one scan, in seconds (design section 2.6): the
# dashboards scan's (:mod:`.dashboards`).
SCAN_DEADLINE_SECONDS = 60.0
