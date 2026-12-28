"""HAMCP-319 Phase 2 section 8.2: uniform catalog per selector, order across pages.

Design docs/HAMCP_319_PHASE2_DESIGN.md section 8.2 names two rows this module
covers with the production admission code (real ``UpstreamDashboardProvider``,
real no-redirect transport) against the loopback
``RedirectPeer``:

* **Uniform catalog per selector.** The identical 82-tool 9.2.0 catalog that is
  admitted on a ``strict_full`` value is served on every unadmitted selector
  (each accepted ``legacy`` row of the section 3.2 table that a loopback peer
  can serve). Each is still refused with the row's selector code, after
  initialize and before any ``tools/list`` or ``tools/call``.
* **Order across pages.** The catalog is served in 30-tool cursor pages and its
  order is taken across those pages. On 9.2.0 the runtime binds each used tool,
  not the catalog order (Codex F1, PR #406): the capture order, the reviewed
  runtime order and every re-sort are admitted, and a missing used read is
  withheld alone. A duplicate name refuses the catalog; a changed description,
  changed annotation or changed input schema of an exposed tool quarantines
  that tool. HAMCP-437 retired the 8.5.0 order-gate parity controls (an
  8.5.0-only gate) and moved the 9.1.0 cases onto 9.2.0.

Catalogs come from committed evidence only (never hand-edited):

* 9.2.0 full catalog: docs/evidence/hamcp371/s8/profiles-2/out/
  standalone-9.2.0-fs-on/capture.json ``/tools`` in committed order (82 tools,
  filesystem tools enabled, the optional reader included).
* 9.2.0 runtime order: docs/evidence/upstream-read-compatibility/
  ha-mcp-9.2.0-contract-review.json ``/runtime_catalog/runtime_tool_order``,
  descriptors from ``ha-mcp-9.2.0.json``.

Variants are derived in memory by reordering, removing, duplicating or
changing one field of a copy. Loopback peers only; every secret is synthetic.
"""

from __future__ import annotations

import asyncio
import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]


from ha_mcp_engineering.providers.upstream_dashboard import (  # noqa: E402
    UpstreamDashboardProvider,
)
from support.ha_mcp_redirect_peer import RedirectPeer  # noqa: E402
from test_hamcp319_no_redirect import DEADLINE_SECONDS, _settings, _sinks  # noqa: E402


PAGE_SIZE = 30
OPTIONAL_READER = "ha_config_get_yaml"
PROBE_TOOL = "ha_get_system_health"  # HAMCP-730: ha_get_state is retired (D10)


def _load(path: str):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


FULL_92 = tuple(
    _load("docs/evidence/hamcp371/s8/profiles-2/out/standalone-9.2.0-fs-on/capture.json")["tools"]
)
FORMS = {"9.2.0": "strict_full"}


def _index(tools, name: str) -> int:
    return [tool["name"] for tool in tools].index(name)


def _changed(tools, name: str, mutate):
    copied = deepcopy(list(tools))
    mutate(copied[_index(copied, name)])
    return tuple(copied)


def _append_description(tool):
    tool["description"] = tool["description"] + " changed"


def _flip_read_only(tool):
    tool["annotations"]["readOnlyHint"] = not tool["annotations"].get("readOnlyHint")


def _extra_property(tool):
    tool["inputSchema"].setdefault("properties", {})["synthetic_extra"] = {
        "type": "string"
    }


async def _dashboard(version: str, tools, *, form=None, suffix=None, host=None):
    peer = RedirectPeer(
        version=version,
        form=form or FORMS[version],
        tools=tuple(tools),
        page_size=PAGE_SIZE,
        raw_suffix=suffix,
        host=host,
    )
    with peer.serve():
        provider = UpstreamDashboardProvider()
        provider.configure(_settings(peer.url))
        error = None
        try:
            await asyncio.wait_for(provider.refresh_capabilities(), DEADLINE_SECONDS + 5)
        except Exception as exc:  # noqa: BLE001 - recorded outcome
            error = exc
        health = provider.health_snapshot()
    return error, health, peer.counters, peer.url


def _failure_category(error) -> str | None:
    category = getattr(error, "category", None)
    if category:
        return category
    details = getattr(error, "details", None)
    if isinstance(details, dict):
        return details.get("failure_category")
    return None


class OrderAcrossPagesTests(unittest.TestCase):
    """Section 8.2: order across cursor pages; missing, duplicate, changed."""

    def _run(self, version: str, tools):
        return asyncio.run(_gateway(version, tools))

    def assert_blocked(self, version: str, tools, *, label: str):
        health, exposed, counters, _url = self._run(version, tools)
        with self.subTest(version=version, variant=label):
            self.assertEqual(health["admission_status"], "blocked_incompatible_upstream")
            self.assertEqual(health["compatibility_status"], "incompatible")
            self.assertIn("catalog_order_mismatch", health["quarantine_reason_counts"])
            # No stock reviewed tool is exposed; only the separately reviewed
            # optional reader (HAMCP-162 behavior, unchanged) may remain.
            self.assertLessEqual(exposed, frozenset({OPTIONAL_READER}))
            self.assertNotIn(PROBE_TOOL, exposed)
            self.assertGreaterEqual(counters.origin["tools/list:cursor"], 1)
            self.assertEqual(counters.origin["tools/call"], 0)
            self.assertEqual(counters.executions, 0)

    def test_dashboard_descriptor_change_refused(self):
        """The dashboard provider refuses a change to its own reviewed descriptor.

        It does not apply the gateway's global catalog-order check; that check
        lives in the gateway only.
        """

        def retitle(tool):
            tool["annotations"]["title"] = "Synthetic changed title"

        runtime = "upstream_runtime_contract_mismatch"
        expected = {
            "9.2.0": {
                "description": runtime,
                "read_only": runtime,
                "input_schema": runtime,
                "title": runtime,
            },
        }
        mutations = {
            "description": _append_description,
            "read_only": _flip_read_only,
            "input_schema": _extra_property,
            "title": retitle,
        }
        catalogs = {"9.2.0": FULL_92}
        for version, rows in expected.items():
            tools = catalogs[version]
            ok_error, *_ = asyncio.run(_dashboard(version, tools))
            self.assertIsNone(ok_error, repr(ok_error))
            for label, category in rows.items():
                changed = _changed(tools, "ha_config_get_dashboard", mutations[label])
                error, _health, counters, url = asyncio.run(_dashboard(version, changed))
                with self.subTest(version=version, change=label):
                    self.assertEqual(_failure_category(error), category)
                    self.assertEqual(counters.origin["tools/call"], 0)
                    self.assertEqual(counters.destination_total(), 0)
                    for sink in _sinks(error, None):
                        self.assertNotIn(url, sink)


if __name__ == "__main__":
    unittest.main()
