"""HAMCP-371 S11: ``name`` on search and overview rows, and ``ha_mcp_update``.

Research G rulings 2c and 2d. ``name`` was admitted on both reads in S10's
closed key sets (``upstream_reads_9_2_keys.ROWS``); S11 closes the overview's
``ha_mcp_update`` object to three keys. Paths are ha-mcp ``51e3aac7``
``src/ha_mcp/``.

* ``ha_search``: ``name`` is in the entity row of the reviewed contract. The
  read itself is native since HAMCP-501; the replay went with the read gateway
  (HAMCP-652).
* ``ha_get_overview``: ``name`` on an entity row is admitted and not counted.
  Upstream writes it only when the composed name differs from
  ``friendly_name`` (``tools/smart_search/_overview.py:361-363``); the lane
  seeded no such entity and every receipt's entity lists are empty, so the row
  here is synthetic and this occurrence is unobserved until SR. (``name`` is
  observed on other overview rows.)
* ``ha_mcp_update`` on the overview (``tools/tools_search.py:741-745``) keeps
  ``current``, ``latest`` and ``update_available`` (``update_check.py:386-390``).
  ``python_required`` and ``upgrade_command`` (``:391-393``) are policy drops:
  absent from the client result and counted in ``fields_dropped_by_policy``.
  Any other key inside it is withheld and counted. The lane cannot produce the
  object (no Supervisor and no PyPI, ``update_check.py:187-214``), so it is
  injected into in-memory copies of the overview receipts.
* ``ha_get_system_health`` (``tools/tools_system.py:747-751``): Engineering's
  closed health rebuild has no ``ha_mcp_update``; the same injection leaves the
  client result unchanged and raises ``fields_withheld``.
* HAMCP-437: only 9.2.0 is admitted (D1); the 9.1.2 pass-through case is
  retired.

Receipt payloads are hash-checked through the replay module; injected values
are synthetic. No endpoint is contacted.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering.providers import upstream_reads_9_2_keys as keys  # noqa: E402
import test_hamcp371_platform_9_2 as platform_tests  # noqa: E402
import test_hamcp371_real_core_replay as replay  # noqa: E402
from tests.support.process_isolation import Guard  # noqa: E402

READS = replay.READS
OVERVIEW, SEARCH, HEALTH = "ha_get_overview", "ha_search", "ha_get_system_health"
UPDATE = {"current": "9.2.0", "latest": "9.2.1", "update_available": True}
UPDATE_DROPS = {"python_required": "3.14.0", "upgrade_command": "uvx --python 3.14.0 ha-mcp@latest"}


# HAMCP-371 (ruling 2026-11-16 08:18, T1 item 3): every gateway this module builds
# publishes the capability catalog; each class and test restores what it changed,
# and the module proves the process-wide state after it equals the state before.
_BEFORE = None


def setUpModule():
    global _BEFORE
    _BEFORE = Guard().capture()


def tearDownModule():
    changes = Guard.changes(_BEFORE)
    if changes:
        raise AssertionError(f"{__name__} left process-wide state: " + "; ".join(changes))


def with_update(content, extra=None):
    copy = deepcopy(content)
    copy["ha_mcp_update"] = {**UPDATE, **UPDATE_DROPS, **(extra or {})}
    return copy


class Contract(unittest.TestCase):

    def test_overview_row(self):
        row = READS[OVERVIEW]
        for name in ("name", "ha_mcp_update", *UPDATE):
            with self.subTest(name=name):
                self.assertEqual(row["new_in_9_2_0"][name]["status"], "admitted")
                self.assertTrue(row["new_in_9_2_0"][name]["source"].startswith("research G ruling 2d"))
                self.assertIn(name, keys.ROWS[OVERVIEW].admitted)
        for name in UPDATE_DROPS:
            with self.subTest(name=name):
                self.assertIn(name, row["policy_drops"])
                self.assertIn(name, keys.ROWS[OVERVIEW].drops)
                self.assertNotIn(name, keys.ROWS[OVERVIEW].admitted)
        # No receipt carries the object or an overview entity-row name.
        for name in ("ha_mcp_update", *UPDATE):
            self.assertEqual(row["new_in_9_2_0"][name]["observed_9_2_0_profiles"], [])

    def test_search_row(self):
        self.assertIn("name", keys.ROWS[SEARCH].admitted)
        # Profile A carries ``name`` on other rows; the entity-row case is the test below.
        self.assertIn("B", READS[SEARCH]["new_in_9_2_0"]["name"]["observed_9_2_0_profiles"])


class Health(unittest.TestCase):

    def test_injection_leaves_the_result_unchanged_and_raises_the_count(self):
        cases = list(platform_tests.receipts("r20-system-health"))
        self.assertEqual(len(cases), 2)
        for set_name, call, content in cases:
            with self.subTest(set=set_name):
                base = platform_tests.project("9.2.0", HEALTH, content, call["public_arguments"])
                injected = with_update(content)
                out = platform_tests.project("9.2.0", HEALTH, injected, call["public_arguments"])
                self.assertNotIn("ha_mcp_update", json.dumps(out))
                rest = ("fields_withheld",)
                self.assertEqual({k: v for k, v in out.items() if k not in rest},
                                 {k: v for k, v in base.items() if k not in rest})
                p92 = platform_tests.platform_9_2
                new = (p92.names(injected, HEALTH) - p92.names(content, HEALTH)) - p92.KNOWN[HEALTH]
                self.assertGreaterEqual(len(new), 3)
                self.assertEqual(out["fields_withheld"], base["fields_withheld"] + len(new))


if __name__ == "__main__":
    unittest.main()
