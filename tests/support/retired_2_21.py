"""The delegated reads retired in 2.21."""

from __future__ import annotations


# HAMCP-860 (A1): native ha_get_app reads Supervisor's add-on list directly.
RETIRED_2_21 = frozenset({"ha_get_app"})
# HAMCP-897 (H1): the last delegated reads.
RETIRED_2_21_LAST = frozenset({
    "ha_get_blueprint", "ha_get_system_health", "ha_manage_blueprints", "ha_search"})
