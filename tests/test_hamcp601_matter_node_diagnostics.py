"""HAMCP-601 (D32): the opt-in ``matter/node_diagnostics`` Core read.

Builder B, release 2.16.0. Josh's D32 admits one Matter node's diagnostics
only when a caller asks for them (``get_device include_matter_diagnostics``),
one device per call, with the HAMCP-319 field cuts. It reverses the
2026-11-08 exclusion for that opt-in purpose only. HAMCP-231's
``NEVER_SENT_COMMANDS`` stays lane-local and unchanged: this is a separate
``core_reads`` path, so the signed 231 profile fingerprint is untouched.

Fixtures model Home Assistant Core 2026.12.0 ``matter/api.py``
(``websocket_node_diagnostics``; the reply is the matter-server
``dataclass_to_dict`` of ``MatterNodeDiagnostics``; the integration spells the
address list ``ip_adresses``). The live reply shape was not observed.
Synthetic values only; nothing is contacted.
"""

from __future__ import annotations

import ast
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import thread_matter_topology as tm  # noqa: E402
from ha_mcp_engineering.search import core_contracts as c  # noqa: E402
from ha_mcp_engineering.search import core_reads as r  # noqa: E402
from tests.test_hamcp481_core_reads import Base  # noqa: E402
from tests.test_hamcp601_no_loss_core_reads import LooksLikeText, StringifiesToMatch  # noqa: E402

DEVICE_ID = "0123456789abcdef0123456789abcdef"
COMMAND = "matter/node_diagnostics"
THREAD_REASON = "thread_mesh_local_withheld"


def fabric(**values):
    return {"fabric_index": 1, "fabric_id": 4660, "vendor_id": 4874,
            "vendor_name": "SyntheticCo", "fabric_label": "Home", **values}


def diagnostics(**values):
    return {"node_id": 12, "network_type": "wifi", "node_type": "end_device",
            "network_name": "SyntheticNet", "ip_adresses": ["192.0.2.10", "2001:db8::10"],
            "mac_address": "00:11:22:33:44:55", "available": True,
            "active_fabrics": [fabric()], "active_fabric_index": 1, **values}


class MatterNodeDiagnosticsTests(Base):
    async def read(self, raw, device_id=DEVICE_ID):
        self.values[COMMAND] = raw
        return await self.session("matter_node_diagnostics").matter_node_diagnostics(device_id)

    async def test_a_wifi_node_keeps_the_319_fields_and_sends_one_payload(self):
        result = await self.read(diagnostics())
        self.assertEqual(result.status, c.COMPLETE)
        self.assertEqual(dict(result.value), {
            "network_type": "wifi", "node_type": "end_device", "network_name": "SyntheticNet",
            "ip_addresses": ("192.0.2.10", "2001:db8::10"), "ip_addresses_withheld": None,
            "mac_address": "00:11:22:33:44:55", "available": True, "active_fabric_index": 1,
            "active_fabrics": ({"fabric_index": 1, "fabric_id": 4660, "vendor_id": 4874,
                                "vendor_name": "SyntheticCo", "fabric_label": "Home"},),
            "dropped_fields": 0})
        self.assertEqual(self.calls, [("command", {"type": COMMAND, "device_id": DEVICE_ID})])

    async def test_ethernet_also_passes_its_addresses(self):
        result = await self.read(diagnostics(network_type="ethernet"))
        self.assertEqual(result.value["ip_addresses"], ("192.0.2.10", "2001:db8::10"))
        self.assertIsNone(result.value["ip_addresses_withheld"])

    async def test_a_thread_node_returns_no_addresses_and_says_why(self):
        # The mesh-local prefix is embedded in a Thread node's addresses.
        for kind in ("thread", "unknown", "Wifi", "WIFI", "", "wifi ", "wifi\n"):
            result = await self.read(diagnostics(network_type=kind, ip_adresses=["fd00::1"]))
            self.assertIsNone(result.value["ip_addresses"], kind)
            self.assertEqual(result.value["ip_addresses_withheld"], THREAD_REASON, kind)
            self.assertNotIn("fd00::1", repr(dict(result.value)), kind)

    async def test_the_address_key_the_integration_misspells_and_its_correction_both_read(self):
        raw = diagnostics()
        raw["ip_addresses"] = raw.pop("ip_adresses")
        result = await self.read(raw)
        self.assertEqual(result.value["ip_addresses"], ("192.0.2.10", "2001:db8::10"))
        self.assertEqual(result.value["dropped_fields"], 0)

    async def test_a_malformed_address_is_dropped_and_counted_never_kept(self):
        result = await self.read(diagnostics(ip_adresses=["192.0.2.10", "not an ip", 7, "192.0.2.10\n"]))
        self.assertEqual(result.value["ip_addresses"], ("192.0.2.10",))
        self.assertEqual((result.status, result.partial, result.dropped), (c.PARTIAL, ("malformed_rows",), 3))

    async def test_unknown_and_non_scalar_fields_are_dropped_and_only_counted(self):
        raw = diagnostics(extra_a="secret-a", extra_b={"x": 1}, extra_c=[1])
        raw["active_fabrics"] = [fabric(noc="secret-noc", root_public_key="secret-key")]
        result = await self.read(raw)
        self.assertEqual(result.value["dropped_fields"], 5)
        text = repr(dict(result.value))
        for leaked in ("extra_a", "extra_b", "secret-a", "noc", "secret-noc", "root_public_key", "secret-key"):
            self.assertNotIn(leaked, text)
        self.assertEqual(set(result.value["active_fabrics"][0]),
                         {"fabric_index", "fabric_id", "vendor_id", "vendor_name", "fabric_label"})

    async def test_the_node_id_is_known_and_not_kept(self):
        result = await self.read(diagnostics())
        self.assertNotIn("node_id", result.value)
        self.assertEqual(result.value["dropped_fields"], 0)

    async def test_vendor_name_and_fabric_label_are_capped_and_stripped_of_control_text(self):
        cap = r.MATTER_LABEL_CHARS
        result = await self.read(diagnostics(active_fabrics=[
            fabric(vendor_name="V" * (cap + 50), fabric_label="a\x00b\x1b[31mc\nd")]))
        row = result.value["active_fabrics"][0]
        self.assertEqual(row["vendor_name"], "V" * cap)
        self.assertEqual(row["fabric_label"], "ab[31mcd")
        result = await self.read(diagnostics(active_fabrics=[fabric(vendor_name="V" * cap)]))
        self.assertEqual(result.value["active_fabrics"][0]["vendor_name"], "V" * cap)

    async def test_the_node_and_network_text_is_capped_too(self):
        cap = r.MATTER_LABEL_CHARS
        result = await self.read(diagnostics(node_type="n" * (cap + 1), network_name="s" * (cap + 1)))
        self.assertEqual((len(result.value["node_type"]), len(result.value["network_name"])), (cap, cap))

    async def test_fabrics_are_bounded_and_a_fabric_that_is_not_a_row_is_dropped(self):
        many = [fabric(fabric_index=index) for index in range(r.MATTER_MAX_FABRICS + 3)]
        result = await self.read(diagnostics(active_fabrics=many))
        self.assertEqual(len(result.value["active_fabrics"]), r.MATTER_MAX_FABRICS)
        self.assertEqual((result.partial, result.dropped), (("malformed_rows",), 3))
        result = await self.read(diagnostics(active_fabrics=[fabric(), "x", None]))
        self.assertEqual((len(result.value["active_fabrics"]), result.partial, result.dropped),
                         (1, ("malformed_rows",), 2))

    async def test_a_field_of_the_wrong_kind_is_drift_and_none_never_coerced(self):
        for field, bad in (("available", "yes"), ("available", 1), ("active_fabric_index", "1"),
                           ("active_fabric_index", True), ("mac_address", "zz"),
                           ("mac_address", "00:11:22:33:44:55\n"), ("network_name", 5),
                           ("node_type", ["x"])):
            result = await self.read(diagnostics(**{field: bad}))
            self.assertEqual((result.status, result.partial), (c.PARTIAL, ("field_drift",)), (field, bad))
            self.assertIsNone(result.value[field], (field, bad))

    async def test_a_fabric_field_of_the_wrong_kind_is_drift(self):
        for field, bad in (("fabric_index", "1"), ("fabric_id", True), ("vendor_id", 1.5),
                           ("vendor_name", 3), ("fabric_label", ["x"])):
            result = await self.read(diagnostics(active_fabrics=[fabric(**{field: bad})]))
            self.assertEqual((result.partial, result.value["active_fabrics"][0][field]),
                             (("field_drift",), None), (field, bad))

    async def test_null_scalars_are_null_and_complete(self):
        result = await self.read(diagnostics(network_name=None, mac_address=None, available=None,
                                             active_fabric_index=None,
                                             active_fabrics=[fabric(vendor_name=None, fabric_label=None)]))
        self.assertEqual(result.status, c.COMPLETE)
        self.assertIsNone(result.value["network_name"])
        self.assertIsNone(result.value["active_fabrics"][0]["vendor_name"])

    async def test_more_addresses_than_the_bound_keep_the_bound_and_count_the_rest(self):
        many = [f"192.0.2.{index}" for index in range(1, 21)]
        result = await self.read(diagnostics(ip_adresses=many))
        self.assertEqual(result.value["ip_addresses"], tuple(many[:16]))
        self.assertEqual((result.status, result.partial, result.dropped), (c.PARTIAL, ("malformed_rows",), 4))
        exact = await self.read(diagnostics(ip_adresses=many[:16]))
        self.assertEqual((exact.status, exact.dropped), (c.COMPLETE, 0))

    async def test_an_address_that_only_looks_like_text_is_dropped(self):
        result = await self.read(diagnostics(ip_adresses=[LooksLikeText("192.0.2.10"),
                                                          StringifiesToMatch("192.0.2.11")]))
        self.assertEqual(result.value["ip_addresses"], ())
        self.assertEqual((result.partial, result.dropped), (("malformed_rows",), 2))

    async def test_an_address_field_that_is_not_a_list_is_drift_never_an_empty_list(self):
        for bad in ("192.0.2.10", {"a": "192.0.2.10"}, 5):
            result = await self.read(diagnostics(ip_adresses=bad))
            self.assertEqual(result.partial, ("field_drift",), bad)
            self.assertIsNone(result.value["ip_addresses"], bad)

    async def test_a_fabric_list_that_is_not_a_list_is_drift(self):
        for bad in ("x", {"fabric_index": 1}, 3):
            result = await self.read(diagnostics(active_fabrics=bad))
            self.assertEqual(result.partial, ("field_drift",), bad)
            self.assertEqual(result.value["active_fabrics"], (), bad)

    async def test_a_null_fabric_number_is_null_and_complete(self):
        result = await self.read(diagnostics(active_fabrics=[fabric(fabric_index=None, vendor_id=None)]))
        self.assertEqual(result.status, c.COMPLETE)
        self.assertIsNone(result.value["active_fabrics"][0]["fabric_index"])
        self.assertIsNone(result.value["active_fabrics"][0]["vendor_id"])

    async def test_text_that_only_looks_like_text_is_drift_and_none(self):
        for field in ("node_type", "network_name", "mac_address"):
            result = await self.read(diagnostics(**{field: LooksLikeText("00:11:22:33:44:55")}))
            self.assertEqual(result.partial, ("field_drift",), field)
            self.assertIsNone(result.value[field], field)

    async def test_the_network_type_is_capped_and_every_control_character_is_stripped(self):
        result = await self.read(diagnostics(network_type="x" * 100))
        self.assertEqual(result.value["network_type"], "x" * 64)
        self.assertEqual(result.value["ip_addresses_withheld"], THREAD_REASON)
        result = await self.read(diagnostics(node_type="a\x00b\x1fc\x7fd\x80e\x9ff g"))
        self.assertEqual(result.value["node_type"], "abcdef g")

    async def test_a_withhold_switch_names_only_the_two_withholdable_fields(self):
        saved = r.MATTER_WITHHELD_FIELDS
        try:
            r.MATTER_WITHHELD_FIELDS = frozenset({"mac_address", "node_type", "network_type"})
            result = await self.read(diagnostics())
        finally:
            r.MATTER_WITHHELD_FIELDS = saved
        self.assertEqual(result.value["withheld_fields"], ("mac_address",))
        self.assertIsNone(result.value["mac_address"])
        self.assertEqual((result.value["node_type"], result.value["network_type"]), ("end_device", "wifi"))

    async def test_a_reply_that_is_not_a_node_is_not_a_diagnostic(self):
        for bad in (None, [], "x", [diagnostics()], diagnostics(network_type=None),
                    diagnostics(network_type=3)):
            result = await self.read(bad)
            self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, "invalid_response"), bad)

    async def test_the_two_withholding_switches_are_one_line_and_tested(self):
        # HAMCP-319 passes ``mac_address`` and a Wi-Fi ``network_name``; the
        # architect may later withhold either. One frozenset decides.
        self.assertEqual(r.MATTER_WITHHELD_FIELDS, frozenset())
        saved = r.MATTER_WITHHELD_FIELDS
        try:
            r.MATTER_WITHHELD_FIELDS = frozenset({"mac_address", "network_name"})
            result = await self.read(diagnostics())
            self.assertIsNone(result.value["mac_address"])
            self.assertIsNone(result.value["network_name"])
            self.assertEqual(result.value["withheld_fields"], ("mac_address", "network_name"))
            self.assertNotIn("SyntheticNet", repr(dict(result.value)))
            self.assertNotIn("00:11:22", repr(dict(result.value)))
            self.assertEqual(result.value["node_type"], "end_device")
        finally:
            r.MATTER_WITHHELD_FIELDS = saved
        result = await self.read(diagnostics())
        self.assertNotIn("withheld_fields", result.value)

    async def test_a_command_failure_is_a_classified_reason(self):
        from ha_mcp_engineering.errors import AuthorizationError, HomeAssistantApiError
        for error, reason in ((AuthorizationError(details={"secret": "synthetic-needle-x"}), "permission_failure"),
                              (HomeAssistantApiError(details={"status": 500}), "command_failed")):
            self.values[COMMAND] = error
            result = await self.session("matter_node_diagnostics").matter_node_diagnostics(DEVICE_ID)
            self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, reason))

    async def test_each_call_sends_exactly_one_payload_and_leaves_one_record(self):
        self.values[COMMAND] = diagnostics()
        session = self.session("matter_node_diagnostics")
        await session.matter_node_diagnostics(DEVICE_ID)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([(entry["source"], entry["status"]) for entry in session.sources],
                         [("matter_node_diagnostics", c.COMPLETE)])


class MatterGuardTests(Base):
    async def test_only_a_real_device_id_string_is_sent(self):
        session = self.session("matter_node_diagnostics")
        for bad in (None, 7, ["a"], ("a",), {"a": 1}, "", "a" * 256, "a\nb", "a\x00b",
                    LooksLikeText("node-1"), StringifiesToMatch("node-1")):
            with self.assertRaises(c.CoreReadError) as error:
                await session.matter_node_diagnostics(bad)
            self.assertRefused("invalid_arguments", error)
        self.assertEqual(self.calls, [])

    def test_the_payload_is_exactly_the_command_and_one_device(self):
        self.assertEqual(c.matter_node_diagnostics_payload(DEVICE_ID),
                         {"type": COMMAND, "device_id": DEVICE_ID})

    async def test_an_undeclared_session_cannot_read_it(self):
        with self.assertRaises(c.CoreReadError):
            await self.session("persons").matter_node_diagnostics(DEVICE_ID)
        self.assertEqual(self.calls, [])

    def test_the_address_and_mac_shapes(self):
        for good in ("192.0.2.10", "0.0.0.0", "255.255.255.255", "2001:db8::10", "::1", "fe80::1:2"):
            self.assertIsNotNone(c.MATTER_ADDRESS.fullmatch(good), good)
        for bad in ("999.1.1.1", "256.0.0.1", "1.2.3", "1.2.3.4.5", "1.2.3.4\n", "01.2.3.4", "abcd",
                    "1234", "", "g::1", "::1\n", ":" * 46, "a:" * 23 + "a", "192.0.2.10 "):
            self.assertIsNone(c.MATTER_ADDRESS.fullmatch(bad), bad)
        for good in ("00:11:22:33:44:55", "00:11:22:33:44:55:66:77"):
            self.assertIsNotNone(c.MATTER_MAC.fullmatch(good), good)
        for bad in ("00:11:22:33:44", "00:11:22:33:44:55:66:77:88", "0011.2233.4455", "00:11:22:33:44:5g"):
            self.assertIsNone(c.MATTER_MAC.fullmatch(bad), bad)

    def test_the_bounds_are_the_stated_numbers(self):
        self.assertEqual((r.MATTER_LABEL_CHARS, r.MATTER_MAX_FABRICS, r.MATTER_MAX_ADDRESSES), (64, 32, 16))


class TableTests(unittest.TestCase):
    def test_the_row_is_a_read_only_non_attested_basic_websocket_read(self):
        read = c.READS["matter_node_diagnostics"]
        self.assertEqual((read.transport, read.command, read.requirement, read.attested, read.shape),
                         ("websocket", COMMAND, c.BASIC_WEBSOCKET, False, "matter_node_diagnostics"))
        self.assertIs(read.argument, c.ROW_ID)

    def test_the_231_lane_is_untouched_and_still_never_sends_it(self):
        # The reversal is for the separate opt-in path only (D32).
        self.assertIn(COMMAND, tm.NEVER_SENT_COMMANDS)

    def test_no_search_or_default_session_reads_it(self):
        # No other row sends the command.
        for name, read in c.READS.items():
            if name != "matter_node_diagnostics":
                self.assertNotEqual(read.command, COMMAND, name)

    def test_no_production_code_calls_the_four_new_session_methods(self):
        # HAMCP601-R1-L1: the rows are reachable only from tests until the
        # get_device / list_services wiring change. That change must add the
        # exact caller file to the allowance below, so a call from search()
        # or any default path fails here first. HAMCP-673 (D32) wires the one
        # Matter caller: list_devices' include_matter_diagnostics opt-in.
        # HAMCP-674 wires service_translations into list_services only.
        methods = ("matter_node_diagnostics", "zha_device_rows", "zwave_node_status",
                   "service_translations")
        allowed: dict[str, frozenset[str]] = {name: frozenset() for name in methods}
        # HAMCP-747 A2: get_system_health detail=nodes (at most 16 a page).
        allowed["matter_node_diagnostics"] = frozenset({"tools/compatibility.py", "native_reads/service.py"})
        allowed["service_translations"] = frozenset({"tools/compatibility.py"})
        package = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
        found: dict[str, set[str]] = {name: set() for name in methods}
        for path in sorted(package.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in found):
                    found[node.func.attr].add(path.relative_to(package).as_posix())
        for name in methods:
            self.assertEqual(found[name], set(allowed[name]), name)


if __name__ == "__main__":
    unittest.main()
