"""HAMCP-594: get_dashboard_config can return one view or one part of a view.

E025: a dashboard too large for one response could not be read at all. The
optional ``view`` (position or exact path) and ``card_path`` (an RFC 6901
pointer inside that view) select a subtree. Engineering still reads, verifies
and sanitizes the whole configuration once and cuts the slice from the
sanitized result, so both hashes stay the whole configuration's and redaction
keeps its key context. Without a selection the read is unchanged.
Synthetic fixtures only.
"""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(Path(__file__).parent))

from ha_mcp_engineering.observability import METRICS  # noqa: E402
from ha_mcp_engineering.providers import core_dashboard  # noqa: E402
from ha_mcp_engineering.providers.core_dashboard import CORE_DASHBOARD  # noqa: E402
from ha_mcp_engineering.providers.upstream_dashboard import (  # noqa: E402
    _engineering_config_hash,
    _upstream_config_hash,
)
from ha_mcp_engineering.request_context import end_request  # noqa: E402
from ha_mcp_engineering.tools import dashboard as dashboard_tools  # noqa: E402

from hamcp640_support import (  # noqa: E402
    Socket, begin_core_request, native_dashboard, pinned_ha_span, row,
)
from test_hamcp306_dashboard_read_size import (  # noqa: E402
    FIXED_TIMESTAMP,
    compact_size,
    fixed_timing,
    nested_dashboard,
)
from test_rc3a_dashboard_provider import settings  # noqa: E402


URL_PATH = "home-admin-dashboard"
LIMIT = 60_000
SYNTHETIC_PASSWORD = "synthetic-password-not-real-594"
OLD_DATA_KEYS = {
    "url_path",
    "configuration",
    "config_hash",
    "engineering_config_hash",
    "estimated_serialized_size",
    "configuration_returned",
}
# HAMCP-640 (architect ruling Q2): the native read has no delegated
# envelope, so the three ha-mcp 9.2.0 counters are omitted. A disclosed
# presentation difference; the values were always zero or not a Core fact.
OMITTED_NATIVE_KEYS = {"fields_withheld", "fields_dropped_by_policy", "upstream_warnings_replaced"}
# HAMCP-640: the native read sends one lovelace/config command for the
# named dashboard, with no force and no delegated arguments.
CORE_COMMANDS = [{"type": "lovelace/config", "url_path": URL_PATH}]


def batches(socket):
    return [call[1] for call in socket.calls if call[0] == "batch"]


def deep_card(levels):
    """A vertical-stack nested ``levels`` deep around one tile."""

    card = {"type": "tile", "entity": "sensor.synthetic_deep"}
    for _ in range(levels):
        card = {"type": "vertical-stack", "cards": [card]}
    return card


CONFIG = {
    "title": "Synthetic panel",
    "views": [
        {
            "title": "Overview",
            "path": "overview",
            "cards": [
                {"type": "tile", "entity": "light.synthetic_lamp"},
                {
                    "type": "vertical-stack",
                    "cards": [
                        {"type": "button", "entity": "switch.synthetic_fan"},
                        {
                            "type": "markdown",
                            "content": "Synthetic note",
                            # RFC 6901 escapes: "/" is ~1 and "~" is ~0.
                            "card_mod/style": "synthetic style",
                            "odd~key": 1,
                            # Escaped "a~01b" names "a~1b": ~1 is unescaped
                            # before ~0, never after.
                            "a~1b": 2,
                        },
                    ],
                },
            ],
        },
        {
            "title": "Rooms",
            "path": "rooms",
            "type": "sections",
            "badges": [{"type": "entity", "entity": "sensor.synthetic_badge"}],
            "sections": [
                {
                    "type": "grid",
                    "cards": [
                        {"type": "tile", "entity": "sensor.synthetic_temperature"},
                        {"type": "tile", "entity": "sensor.synthetic_humidity"},
                    ],
                },
                {"type": "grid", "cards": [{"type": "heading", "heading": "Synthetic"}]},
            ],
        },
        # No path: reachable by position only.
        {"title": "Unnamed", "cards": [deep_card(7)]},
        {
            "title": "Admin",
            "path": "admin",
            "cards": [
                {
                    "type": "iframe",
                    "url": "https://example.invalid/synthetic",
                    "password": SYNTHETIC_PASSWORD,
                }
            ],
        },
        # A view strategy: no cards of its own.
        {"title": "Generated", "path": "generated", "strategy": {"type": "original-states"}},
    ],
}


def escape(token):
    return str(token).replace("~", "~0").replace("/", "~1")


def pointers(node, prefix=""):
    """Every RFC 6901 pointer below ``node`` with the value it names."""

    if isinstance(node, dict):
        items = [(escape(key), value) for key, value in node.items()]
    elif isinstance(node, list):
        items = [(str(index), value) for index, value in enumerate(node)]
    else:
        return
    for token, value in items:
        pointer = f"{prefix}/{token}"
        yield pointer, value
        yield from pointers(value, pointer)


class DashboardSliceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        METRICS.reset()
        timestamp = patch.object(
            core_dashboard, "_utc_now", return_value=FIXED_TIMESTAMP
        )
        timestamp.start()
        self.addCleanup(timestamp.stop)

    async def read(self, config=CONFIG, *, limit=LIMIT, dispatches=1, **selection):
        """Read through the public tool; return (rendered, result, transport)."""

        socket = Socket()
        socket.listing = [row(URL_PATH)]
        socket.bodies = {URL_PATH: config}
        _telemetry, token = begin_core_request()
        try:
            with native_dashboard(socket), pinned_ha_span(), patch.object(
                dashboard_tools, "SETTINGS", settings(response_size_limit=limit)
            ), patch.object(dashboard_tools, "timing_since", fixed_timing(1.5)):
                rendered = await dashboard_tools.get_dashboard_config(URL_PATH, **selection)
        finally:
            end_request(token)
        self.assertEqual(len(batches(socket)), dispatches)
        return rendered, json.loads(rendered), socket

    async def whole(self, config=CONFIG):
        _rendered, result, _transport = await self.read(config, limit=1_000_000)
        self.assertTrue(result["success"], result)
        return result

    async def sliced(self, config=CONFIG, **selection):
        _rendered, result, transport = await self.read(config, limit=1_000_000, **selection)
        self.assertTrue(result["success"], result)
        self.assertEqual(batches(transport), [CORE_COMMANDS])
        return result

    async def refused(self, config=CONFIG, *, reason, **selection):
        rendered, result, _transport = await self.read(config, **selection)
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "invalid_request")
        details = result["details"]
        self.assertEqual(details["selection_failure"], reason)
        self.assertEqual(details["failure_category"], "invalid_selection")
        self.assertIs(details["core_dispatch_occurred"], True)
        self.assertIs(details["upstream_dispatch_occurred"], False)
        self.assertIs(result["metadata"]["upstream_dispatch_occurred"], False)
        self.assertNotIn("data", result)
        # No configuration text reaches a refusal.
        self.assertNotIn("synthetic_", rendered)
        self.assertNotIn("Synthetic", rendered)
        return details

    # --- unchanged whole read -------------------------------------------

    async def test_no_selection_is_the_unchanged_whole_read(self):
        plain, result, transport = await self.read()
        explicit, _result, _transport = await self.read(view=None, card_path=None)
        # Identical apart from the per-request ID.
        self.assertEqual(
            plain.replace(result["request_id"], "ID"),
            explicit.replace(_result["request_id"], "ID"),
        )
        self.assertEqual(batches(transport), [CORE_COMMANDS])
        self.assertEqual(set(result["data"]), OLD_DATA_KEYS)
        self.assertFalse(OMITTED_NATIVE_KEYS & set(result["data"]))
        self.assertEqual(result["data"]["configuration"]["views"][0], CONFIG["views"][0])

    async def test_gateway_callers_keep_the_three_argument_provider_call(self):
        # f3_dashboard/gateway.py calls the provider without a selection.
        socket = Socket()
        socket.listing = [row(URL_PATH)]
        socket.bodies = {URL_PATH: CONFIG}
        _telemetry, token = begin_core_request()
        try:
            with native_dashboard(socket):
                result = await CORE_DASHBOARD.get_dashboard_config(
                    url_path=URL_PATH, force_reload=True, response_limit=LIMIT
                )
        finally:
            end_request(token)
        self.assertEqual(set(result.data), OLD_DATA_KEYS)
        self.assertEqual(result.data["configuration"]["title"], "Synthetic panel")

    # --- class: every selection equals the whole read's subtree ----------

    async def test_every_view_by_position_and_by_path_is_the_whole_reads_view(self):
        whole = (await self.whole())["data"]
        views = whole["configuration"]["views"]
        for position, view in enumerate(views):
            selections = [position] + ([view["path"]] if "path" in view else [])
            for selector in selections:
                with self.subTest(view=selector):
                    data = (await self.sliced(view=selector))["data"]
                    self.assertEqual(data["configuration"], view)
                    self.assertEqual(data["configuration_scope"], "view")
                    self.assertEqual(
                        data["selection"],
                        {"view": position, "view_path": view.get("path"), "card_path": None},
                    )
                    self.assertEqual(data["config_hash"], whole["config_hash"])
                    self.assertEqual(
                        data["engineering_config_hash"], whole["engineering_config_hash"]
                    )
                    self.assertIs(data["configuration_returned"], True)

    async def test_every_pointer_in_every_view_is_the_whole_reads_subtree(self):
        whole = (await self.whole())["data"]
        checked = 0
        for position, view in enumerate(whole["configuration"]["views"]):
            for pointer, value in pointers(view):
                if pointer.count("/") > 16:
                    continue
                with self.subTest(view=position, card_path=pointer):
                    data = (await self.sliced(view=position, card_path=pointer))["data"]
                    self.assertEqual(data["configuration"], value)
                    self.assertEqual(data["configuration_scope"], "card_path")
                    self.assertEqual(data["selection"]["card_path"], pointer)
                    self.assertEqual(data["config_hash"], whole["config_hash"])
                    checked += 1
        # The escaped keys and the 16-part pointer are among them.
        self.assertGreater(checked, 40)

    async def test_hashes_are_the_whole_configurations(self):
        data = (await self.sliced(view="rooms", card_path="/sections/0/cards/1"))["data"]
        self.assertEqual(data["config_hash"], _upstream_config_hash(CONFIG))
        self.assertEqual(data["engineering_config_hash"], _engineering_config_hash(CONFIG))

    async def test_view_index_describes_every_view(self):
        whole = (await self.whole())["data"]["configuration"]["views"]
        data = (await self.sliced(view=0))["data"]
        self.assertEqual(
            data["view_index"],
            [
                {
                    "view": position,
                    "path": view.get("path"),
                    "title": view.get("title"),
                    "card_count": count,
                    "serialized_size": compact_size(view),
                }
                for position, (view, count) in enumerate(zip(whole, [2, 3, 1, 1, 0]))
            ],
        )
        # The same index comes with every slice.
        other = (await self.sliced(view=3, card_path="/cards/0"))["data"]
        self.assertEqual(other["view_index"], data["view_index"])

    async def test_a_sixteen_part_pointer_resolves(self):
        pointer = "/cards/0" + "/cards/0" * 7
        self.assertEqual(pointer.count("/"), 16)
        data = (await self.sliced(view=2, card_path=pointer))["data"]
        self.assertEqual(data["configuration"], {"type": "tile", "entity": "sensor.synthetic_deep"})

    # --- redaction keeps its key context --------------------------------

    async def test_a_redacted_value_stays_redacted_in_every_slice(self):
        whole = await self.whole()
        marker = whole["data"]["configuration"]["views"][3]["cards"][0]["password"]
        self.assertNotEqual(marker, SYNTHETIC_PASSWORD)
        for selection in (
            {"view": "admin"},
            {"view": 3, "card_path": "/cards"},
            {"view": 3, "card_path": "/cards/0"},
            {"view": 3, "card_path": "/cards/0/password"},
        ):
            with self.subTest(**selection):
                _rendered, result, _transport = await self.read(limit=1_000_000, **selection)
                self.assertTrue(result["success"], result)
                self.assertNotIn(SYNTHETIC_PASSWORD, _rendered)
                self.assertIn(marker, json.dumps(result["data"]["configuration"]))
                # Redaction is counted over the whole configuration.
                self.assertEqual(result["metadata"]["completeness"], "partial")
                self.assertEqual(result["metadata"]["redaction"], whole["metadata"]["redaction"])

    # --- a slice reads what the whole cannot ----------------------------

    async def test_a_view_of_an_oversize_dashboard_is_returned(self):
        big = nested_dashboard(LIMIT * 2)
        _rendered, whole, _transport = await self.read(big)
        self.assertEqual(whole["error_code"], "upstream_dashboard_response_too_large")
        _rendered, result, _transport = await self.read(big, view=1)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["data"]["configuration"]["path"], "view-1")
        self.assertEqual(result["data"]["config_hash"], _upstream_config_hash(big))
        self.assertEqual(len(result["data"]["view_index"]), len(big["views"]))
        self.assertLessEqual(result["data"]["estimated_serialized_size"], LIMIT)

    async def test_an_oversize_slice_is_refused_with_its_selection(self):
        big = {"views": [{"path": "huge", "cards": [{"type": "markdown", "content": "x" * 15_000}] * 6}]}
        _rendered, result, _transport = await self.read(big, view="huge")
        self.assertEqual(result["error_code"], "upstream_dashboard_response_too_large")
        details = result["details"]
        self.assertIs(details["configuration_returned"], False)
        self.assertEqual(details["config_hash"], _upstream_config_hash(big))
        self.assertEqual(details["configuration_scope"], "view")
        self.assertEqual(details["selection"], {"view": 0, "view_path": "huge", "card_path": None})
        # A part of it still fits.
        _rendered, part, _transport = await self.read(big, view="huge", card_path="/cards/0/type")
        self.assertTrue(part["success"], part)
        self.assertEqual(part["data"]["configuration"], "markdown")

    # --- refusals after the read ----------------------------------------

    async def test_a_view_that_does_not_resolve_is_refused(self):
        duplicate = {"views": [{"path": "same", "cards": []}, {"path": "same", "cards": []}]}
        cases = [
            (CONFIG, {"view": 5}, "view_not_found"),
            (CONFIG, {"view": 9999}, "view_not_found"),
            (CONFIG, {"view": "missing"}, "view_not_found"),
            # A string is a path, never a position.
            (CONFIG, {"view": "0"}, "view_not_found"),
            (duplicate, {"view": "same"}, "view_ambiguous"),
            ({"strategy": {"type": "original-states"}}, {"view": 0}, "dashboard_has_no_views"),
            ({"views": {"0": {}}}, {"view": 0}, "dashboard_has_no_views"),
        ]
        for config, selection, reason in cases:
            with self.subTest(selection=selection, reason=reason):
                details = await self.refused(config, reason=reason, **selection)
                self.assertEqual(details["config_hash"], _upstream_config_hash(config))
                self.assertEqual(
                    details["engineering_config_hash"], _engineering_config_hash(config)
                )

    async def test_a_pointer_that_does_not_resolve_is_refused(self):
        cases = [
            ("/missing", 0),
            ("/cards/2", 1),
            ("/cards/01", 1),
            ("/cards/-", 1),
            ("/cards/0/type/0", 3),
            ("/cards/1/cards/1/card_mod~1style/x", 5),
            # Unescaped, "/" splits the key; escaped wrongly, it names no key.
            ("/cards/1/cards/1/card_mod/style", 4),
            ("/cards/1/cards/1/odd~1key", 4),
        ]
        for pointer, depth in cases:
            with self.subTest(card_path=pointer):
                details = await self.refused(reason="card_path_not_found", view=0, card_path=pointer)
                self.assertEqual(details["unresolved_part"], depth)

    async def test_a_selection_refusal_is_not_a_provider_failure(self):
        # The Core read succeeded; only the caller's selection named nothing.
        # The refusal carries no read failure category and a later read of
        # the same dashboard still succeeds.
        details = await self.refused(reason="view_not_found", view=7)
        self.assertNotIn("core_read_reason", details)
        _rendered, result, _socket = await self.read(view=0)
        self.assertTrue(result["success"], result)

    # --- refusals before any dispatch -----------------------------------

    async def test_a_malformed_selection_is_refused_before_dispatch(self):
        cases = [
            {"card_path": "/cards/0"},  # card_path needs view
            {"view": -1},
            {"view": 10_000},
            {"view": True},
            {"view": 1.0},
            {"view": ""},
            {"view": "x" * 257},
            {"view": " overview"},
            {"view": "over\nview"},
            {"view": 0, "card_path": ""},
            {"view": 0, "card_path": "cards/0"},
            {"view": 0, "card_path": "/"},
            {"view": 0, "card_path": "/cards//0"},
            {"view": 0, "card_path": "/cards/~2"},
            {"view": 0, "card_path": "/cards/~"},
            {"view": 0, "card_path": "/cards\t/0"},
            {"view": 0, "card_path": "/a" * 17},
            {"view": 0, "card_path": "/" + "a" * 256},
            {"view": 0, "card_path": 3},
        ]
        for selection in cases:
            with self.subTest(selection=selection):
                _rendered, result, socket = await self.read(dispatches=0, **selection)
                self.assertFalse(result["success"])
                self.assertEqual(result["error_code"], "invalid_request")
                self.assertEqual(socket.calls, [])


if __name__ == "__main__":
    unittest.main()
