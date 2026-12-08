"""HAMCP-643: flow-helper search rows come from native Core reads (RED until implemented).

Release 2.16.0 (build-reads block, Builder B). Today the flow-helper bucket of
native ``ha_search`` is read through the internal-only delegated ``ha_search``
route (``search/subcalls.py`` page reader, wired in ``application.py`` to
``UPSTREAM_READ_GATEWAY.search_subcall_reader``). The row must come from a
native Core read instead, so no request reaches ha-mcp, while the row keeps
what it carries today: ``helper_type``, ``entry_id``, match flags, and the
withholding of a flow helper's options and an entry's data.

Everything below that names a new module, function or class name is a
PROPOSAL held in ``PROPOSED`` (one place, cheap to change after a ruling).
Synthetic values only; nothing is contacted.
"""

from __future__ import annotations

import importlib
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"

# Proposals (not decisions): where the native reader lives and how the Core
# read is named. Change here only.
PROPOSED = {
    "reader_module": "ha_mcp_engineering.search.flow_helpers",
    "reader_factory": "page_reader",
    "core_read": "config_entries",  # entry rows for flow-helper domains
}
ENTRY_SECRET = "synthetic-643-entry-secret-needle"
OPTIONS_NEEDLE = "synthetic-643-options-needle"


def source(relative):
    return (PACKAGE / relative).read_text(encoding="utf-8")


class NoDelegatedRoute(unittest.TestCase):
    """Negative reachability: nothing in the helper sub-call reaches ha-mcp."""

    def test_ha_search_is_not_an_internal_delegated_route(self):
        from ha_mcp_engineering.ha_core_readmission import routes
        self.assertNotIn("ha_search", routes.INTERNAL_ONLY_DELEGATED_READ_TOOLS)
        self.assertNotIn("ha_search", routes.DELEGATED_CORE_REQUIREMENTS)

    def test_the_application_does_not_wire_the_gateway_page_reader(self):
        self.assertNotIn("search_subcall_reader", source("application.py"))

    def test_the_gateway_no_longer_builds_a_search_page_reader(self):
        from ha_mcp_engineering.providers import upstream_read_gateway as gateway
        self.assertFalse(hasattr(gateway.UpstreamReadGateway, "search_subcall_reader"))
        self.assertFalse(hasattr(gateway, "SearchSubcallReader"))

    def test_the_sub_call_module_names_no_delegated_route(self):
        self.assertNotIn("delegated", source("search/subcalls.py").lower().split('"""')[1])


class NativeReader(unittest.TestCase):
    """The native reader exists and keeps today's row contract."""

    def test_the_proposed_reader_module_is_importable_and_offers_the_factory(self):
        module = importlib.import_module(PROPOSED["reader_module"])
        self.assertTrue(callable(getattr(module, PROPOSED["reader_factory"])))

    def test_the_core_read_is_declared_for_native_search(self):
        from ha_mcp_engineering.search import core_contracts as core
        self.assertIn(PROPOSED["core_read"], core.READS)

    def test_a_flow_helper_row_carries_its_entry_id_and_withholds_options_and_data(self):
        # Contract the rows must satisfy, from subcalls._ROW_KEYS and the
        # configs.py withholding: no options, no entry data, ever.
        from ha_mcp_engineering.search import subcalls
        allowed = subcalls._ROW_KEYS["helper"]
        self.assertIn("entry_id", allowed)
        self.assertTrue({"options", "data", "options_withheld"}.isdisjoint(allowed))
        module = importlib.import_module(PROPOSED["reader_module"])
        row = module.project_entry(
            {"entry_id": "synthetic-entry-1", "domain": "template", "title": "Synthetic flow helper",
             "options": {"state": OPTIONS_NEEDLE}, "data": {"token": ENTRY_SECRET}},
            query="synthetic")
        self.assertLessEqual(set(row), allowed)
        self.assertEqual((row["entry_id"], row["helper_type"]), ("synthetic-entry-1", "template"))
        self.assertNotIn(OPTIONS_NEEDLE, repr(row))
        self.assertNotIn(ENTRY_SECRET, repr(row))


if __name__ == "__main__":
    unittest.main()
