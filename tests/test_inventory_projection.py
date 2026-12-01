"""HAMCP-307: projecting inventory decoders for dashboard analysis and audit capture.

Synthetic rows only (``support.inventory_rows``). Each guard has a success
case at its bound and a refusal one step past it, and every refusal inside a
dropped subtree is checked so that rejection never depends on retention.
"""

import json
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ha_mcp_engineering.audit_baseline import capture_contracts as a
from ha_mcp_engineering.audit_baseline.capture_provider import Projector
from ha_mcp_engineering.dashboard_analysis import contracts as c
from ha_mcp_engineering.dashboard_analysis.provider import project_inventory
from support.inventory_rows import device_row, envelope, registry_row, state_row

SIZES = (2_400, 2_600, 10_000)
REGISTRY_DEPTH = c.INVENTORY_DEPTH + 1


def encode(value):
    return json.dumps(value).encode("utf-8")


def reference_scan(raw):
    """The byte state machine of ``contracts.parse``: peak nesting and elements."""
    nesting = peak = count = 0
    quoted = escaped = False
    for byte in raw:
        if quoted:
            if escaped:
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                quoted = False
        elif byte == 34:
            quoted = True
        elif byte in (91, 123):
            nesting += 1
            peak = max(peak, nesting)
            count += 1
        elif byte in (93, 125):
            nesting -= 1
        elif byte == 44:
            count += 1
    return peak, count


class DashboardInventoryTests(unittest.TestCase):
    def reason(self, raw, kind, **kwargs):
        with self.assertRaises(c.AnalysisError) as found:
            c.parse_inventory(raw, kind, **kwargs)
        return found.exception.reason

    def test_approved_ceilings_are_pinned(self):
        self.assertEqual(c.INVENTORY_BYTES, 16_777_216)
        self.assertEqual(c.TOTAL_BYTES, 37_748_736)
        self.assertEqual(c.INVENTORY_ELEMENTS, 1_000_000)

    def test_full_registry_rows_project_through_ten_thousand(self):
        for size in SIZES:
            with self.subTest(size=size):
                raw = encode(envelope([registry_row(i) for i in range(size)]))
                if size >= 2_600:
                    # The defect: the whole-document node count refused these.
                    with self.assertRaises(c.AnalysisError):
                        c.parse(raw, maximum=c.INVENTORY_BYTES, depth=REGISTRY_DEPTH)
                decoded = c.parse_inventory(raw, "registry", depth=REGISTRY_DEPTH)
                self.assertEqual(set(decoded), {"id", "type", "success", "result"})
                self.assertEqual(set(decoded["result"][0]), {"entity_id", "disabled_by"})
                projected = project_inventory("registry", decoded["result"])
                self.assertEqual(projected, project_inventory("registry", json.loads(raw)["result"]))
                self.assertTrue(projected.complete)
                self.assertEqual(len(projected.records), size)
                self.assertIn(("sensor.synthetic_00007", "registry_disabled"), projected.records)

    def test_full_state_rows_project_through_ten_thousand(self):
        for size in SIZES:
            with self.subTest(size=size):
                raw = encode([state_row(i) for i in range(size)])
                decoded = c.parse_inventory(raw, "states")
                self.assertEqual(set(decoded[0]), {"entity_id", "state"})
                projected = project_inventory("states", decoded)
                self.assertEqual(projected, project_inventory("states", json.loads(raw)))
                self.assertTrue(projected.complete)
                self.assertEqual(len(projected.records), size)

    def test_byte_cap_refuses_one_byte_over_and_non_bytes(self):
        raw = encode([state_row(0)])
        self.assertEqual(self.reason(raw + b" " * (c.INVENTORY_BYTES - len(raw) + 1), "states"),
                         "response_limit")
        self.assertEqual(len(c.parse_inventory(raw + b" " * (c.INVENTORY_BYTES - len(raw)), "states")), 1)
        self.assertEqual(self.reason(raw, "registry", maximum=len(raw) - 1), "response_limit")
        for value in (raw.decode(), bytearray(raw), memoryview(raw), None):
            self.assertEqual(self.reason(value, "states"), "response_limit")

    def test_unknown_kind_is_refused_before_decoding(self):
        for kind in ("devices", "entries", "", None, "STATES"):
            self.assertEqual(self.reason(b"[]", kind), "invalid_arguments")

    def test_dropped_subtrees_are_still_validated(self):
        for kind in ("states", "registry"):
            for dropped, reason in (
                (b'{"a":1,"a":2}', "malformed_response"),
                (b'[NaN]', "malformed_response"),
                (b'{"x":Infinity}', "malformed_response"),
                (b'[-Infinity]', "malformed_response"),
                (b'[1e999]', "malformed_response"),
                (b'[-1e999]', "malformed_response"),
                (b'"\\ud800\\x"', "malformed_response"),
                (b'[' * 16 + b']' * 16, "structural_limit"),
            ):
                with self.subTest(kind=kind, dropped=dropped):
                    row = b'{"entity_id":"sensor.synthetic_00001","state":"on","disabled_by":null,"opaque":'
                    self.assertEqual(self.reason(b"[" + row + dropped + b"}]", kind), reason)
        # Duplicate keys in a kept row and in the envelope as well.
        self.assertEqual(self.reason(b'[{"entity_id":"sensor.a","entity_id":"sensor.b"}]', "states"),
                         "malformed_response")
        self.assertEqual(self.reason(b'{"id":1,"id":1,"result":[]}', "registry"), "malformed_response")
        # A dropped key that repeats a kept one is a duplicate too.
        self.assertEqual(self.reason(b'[{"opaque":1,"entity_id":"sensor.a","opaque":2}]', "states"),
                         "malformed_response")

    def test_malformed_documents_fail_closed(self):
        for raw in (b"", b"[", b'[{"entity_id":"sensor.a"', b'["unterminated]', b"\xff\xfe", b"[1,]",
                    b'[{"entity_id":"sensor.a"}] trailing'):
            with self.subTest(raw=raw):
                self.assertEqual(self.reason(raw, "states"), "malformed_response")

    def test_depth_bound_is_exact(self):
        self.assertEqual(c.parse_inventory(b"[" * 16 + b"]" * 16, "states"), json.loads(b"[" * 16 + b"]" * 16))
        self.assertEqual(self.reason(b"[" * 17 + b"]" * 17, "states"), "structural_limit")
        self.assertEqual(c.parse_inventory(b"[" * 17 + b"]" * 17, "registry", depth=REGISTRY_DEPTH),
                         json.loads(b"[" * 17 + b"]" * 17))
        self.assertEqual(self.reason(b"[" * 18 + b"]" * 18, "registry", depth=REGISTRY_DEPTH), "structural_limit")
        # Brackets inside a string, including after an escaped quote, are not nesting.
        quoted = b'[{"entity_id":"sensor.a","state":"' + b"[{" * 40 + b'\\"[{\\\\"}]'
        self.assertEqual(c.parse_inventory(quoted, "states")[0]["entity_id"], "sensor.a")
        # An escaped backslash ends the escape, so the quote that follows closes the string.
        escaped = b'[{"entity_id":"sensor.a","state":"\\\\","opaque":' + b"[" * 15 + b"]" * 15 + b"}]"
        self.assertEqual(self.reason(escaped, "states"), "structural_limit")

    def test_element_bound_holds_for_dropped_values(self):
        def frame(elements):
            # One '[' for the list, one '{' for the row, one ',' between the
            # two kept keys and the dropped key, then the dropped array.
            body = b"[" + b"0," * (elements - 5) + b"0]"
            return b'[{"entity_id":"sensor.a","state":"on","opaque":' + body + b"}]"
        self.assertEqual(reference_scan(frame(c.INVENTORY_ELEMENTS))[1], c.INVENTORY_ELEMENTS)
        decoded = c.parse_inventory(frame(c.INVENTORY_ELEMENTS), "states")
        self.assertEqual(decoded, [{"entity_id": "sensor.a", "state": "on"}])
        self.assertEqual(self.reason(frame(c.INVENTORY_ELEMENTS + 1), "states"), "structural_limit")

    def test_retained_node_bound_counts_keys_and_values(self):
        # A kept state row costs five nodes: the object, two keys, two values.
        rows = [{"entity_id": f"sensor.synthetic_{i:05d}", "state": "on", "opaque": [0] * 20} for i in range(10)]
        raw = encode(rows)
        self.assertEqual(len(c.parse_inventory(raw, "states", nodes=51)), 10)
        self.assertEqual(self.reason(raw, "states", nodes=50), "structural_limit")
        size = (c.INVENTORY_NODES - 1) // 5
        ok = encode([{"entity_id": f"sensor.synthetic_{i:05d}", "state": "on"} for i in range(size)])
        self.assertEqual(len(c.parse_inventory(ok, "states")), size)
        over = encode([{"entity_id": f"sensor.synthetic_{i:05d}", "state": "on"} for i in range(size + 1)])
        self.assertEqual(self.reason(over, "states"), "structural_limit")

    def test_projection_keeps_closed_key_sets(self):
        row = {"entity_id": "sensor.a", "state": "on", "disabled_by": None, "id": "x", "result": [1]}
        self.assertEqual(c.parse_inventory(encode([row]), "states"), [{"entity_id": "sensor.a", "state": "on"}])
        self.assertEqual(c.parse_inventory(encode(envelope([row])), "registry")["result"],
                         [{"entity_id": "sensor.a", "disabled_by": None}])
        rejected = {"id": 1, "type": "result", "success": False,
                    "error": {"code": "unauthorized", "message": "synthetic-message"}, "extra": "x"}
        self.assertEqual(c.parse_inventory(encode(rejected), "registry"),
                         {"id": 1, "type": "result", "success": False, "error": {"code": "unauthorized"}})
        # An envelope that carries the row marker loses its result, so the
        # registry read cannot accept it as a list.
        marked = dict(envelope([row]), entity_id="sensor.a")
        self.assertNotIn("result", c.parse_inventory(encode(marked), "registry"))

    def test_lexical_scan_matches_reference_across_windows(self):
        generator = random.Random(307)
        alphabet = b'[]{},"\\ a0'
        for _ in range(4_000):
            raw = bytes(generator.choice(alphabet) for _ in range(generator.randrange(0, 160)))
            window = generator.randrange(1, 40)
            peak, count = reference_scan(raw)
            with self.subTest(raw=raw, window=window), patch.object(c, "_LEXICAL_WINDOW", window):
                self.assertTrue(c.lexical_within(raw, depth=peak, elements=count))
                if peak > 0:
                    self.assertFalse(c.lexical_within(raw, depth=peak - 1, elements=count))
                if count > 0:
                    self.assertFalse(c.lexical_within(raw, depth=peak, elements=count - 1))

    def test_lexical_scan_matches_reference_on_large_frames(self):
        for raw in (encode(envelope([registry_row(i) for i in range(300)])),
                    encode([state_row(i) for i in range(300)]),
                    b'["' + b'\\"' * 70_000 + b'",' + b"[" * 3 + b"]" * 3 + b"]"):
            peak, count = reference_scan(raw)
            self.assertTrue(c.lexical_within(raw, depth=peak, elements=count))
            self.assertFalse(c.lexical_within(raw, depth=peak - 1, elements=count))
            self.assertFalse(c.lexical_within(raw, depth=peak, elements=count - 1))


class AuditInventoryTests(unittest.TestCase):
    def reason(self, raw, kind):
        with self.assertRaises(a.CaptureError) as found:
            a.parse_inventory(raw, kind)
        return found.exception.reason

    def full(self, kind, value):
        with patch.object(a, "MAX_NODES", 10 ** 9):
            return Projector().project(kind, value)

    def test_approved_ceilings_are_pinned(self):
        self.assertEqual(a.FRAME_BYTES, 16_777_216)
        self.assertEqual(a.TOTAL_BYTES, 33_554_432)
        self.assertEqual(a.INVENTORY_ELEMENTS, 1_000_000)

    def test_full_rows_project_through_ten_thousand(self):
        for size in SIZES:
            rows = {
                "states": [state_row(i, "automation" if i % 3 else "sensor") for i in range(size)],
                "registry": [registry_row(i, "automation" if i % 3 else "sensor") for i in range(size)],
                "devices": [device_row(i, core=i == size // 2) for i in range(size)],
            }
            for kind, value in rows.items():
                with self.subTest(size=size, kind=kind):
                    raw = encode(value if kind == "states" else envelope(value))
                    if size >= 4_000:
                        # The defect: bounded() refused the full document.
                        with self.assertRaises(a.CaptureError):
                            a.parse(raw)
                    decoded = a.parse_inventory(raw, kind)
                    decoded = decoded if kind == "states" else decoded["result"]
                    projected = Projector().project(kind, decoded)
                    self.assertEqual(projected, self.full(kind, value))
                    if kind != "devices":
                        self.assertEqual(len(projected["records"]), len([i for i in range(size) if i % 3]))
                        self.assertEqual(projected["invalid_count"], 0)

    def test_group_attributes_with_entity_ids_keep_the_configuration_id(self):
        row = state_row(1, "automation")
        row["attributes"]["entity_id"] = ["sensor.synthetic_00002"]
        decoded = a.parse_inventory(encode([row]), "states")
        self.assertEqual(decoded[0]["attributes"]["id"], row["attributes"]["id"])
        self.assertEqual(Projector().project("states", decoded), self.full("states", [row]))

    def test_projection_keeps_closed_key_sets(self):
        state = a.parse_inventory(encode([state_row(1, "automation")]), "states")[0]
        self.assertEqual(set(state), {"entity_id", "state", "attributes"})
        self.assertEqual(state["attributes"], {"id": "1000001"})
        registry = a.parse_inventory(encode(envelope([registry_row(1, "automation")])), "registry")
        self.assertEqual(set(registry), {"id", "type", "success", "result"})
        self.assertEqual(set(registry["result"][0]), {"entity_id", "unique_id", "platform", "disabled_by"})
        device = a.parse_inventory(encode(envelope([device_row(1, core=True)])), "devices")["result"][0]
        self.assertEqual(set(device), {"id", "identifiers", "config_entry_id", "parent_device_id"})

    def test_byte_cap_kind_and_dropped_subtree_refusals(self):
        raw = encode([state_row(0)])
        self.assertEqual(len(a.parse_inventory(raw + b" " * (a.FRAME_BYTES - len(raw)), "states")), 1)
        self.assertEqual(self.reason(raw + b" " * (a.FRAME_BYTES - len(raw) + 1), "states"), "response_limit")
        self.assertEqual(self.reason(raw.decode(), "states"), "response_limit")
        for kind in ("entries", "principal", "configuration", None):
            self.assertEqual(self.reason(raw, kind), "invalid_arguments")
        for kind in a.INVENTORY_KEYS:
            for dropped, reason in (
                (b'{"a":1,"a":2}', "malformed_response"),
                (b'[NaN]', "malformed_response"),
                (b'[Infinity]', "malformed_response"),
                (b'[1e999]', "malformed_response"),
                (b'[' * 64 + b']' * 64, "structural_limit"),
            ):
                with self.subTest(kind=kind, dropped=dropped):
                    row = b'{"entity_id":"automation.a","identifiers":[],"opaque":'
                    self.assertEqual(self.reason(b"[" + row + dropped + b"}]", kind), reason)

    def test_depth_matches_bounded_container_nesting(self):
        # bounded() admits a container at depth 64; it opens lexical level 65.
        self.assertEqual(len(a.parse_inventory(b"[" * 65 + b"]" * 65, "states")), 1)
        self.assertEqual(self.reason(b"[" * 66 + b"]" * 66, "states"), "structural_limit")

    def test_element_bound_holds_for_dropped_values(self):
        def frame(elements):
            body = b"[" + b"0," * (elements - 5) + b"0]"
            return b'[{"entity_id":"automation.a","state":"on","opaque":' + body + b"}]"
        self.assertEqual(reference_scan(frame(a.INVENTORY_ELEMENTS))[1], a.INVENTORY_ELEMENTS)
        self.assertEqual(a.parse_inventory(frame(a.INVENTORY_ELEMENTS), "states"),
                         [{"entity_id": "automation.a", "state": "on"}])
        self.assertEqual(self.reason(frame(a.INVENTORY_ELEMENTS + 1), "states"), "structural_limit")

    def test_retained_values_still_pass_bounded(self):
        long = "x" * (a.STRING_BYTES + 1)
        self.assertEqual(self.reason(encode([{"entity_id": "automation.a", "state": long}]), "states"),
                         "structural_limit")
        # A dropped long string is no longer retained, so it is not checked.
        self.assertEqual(a.parse_inventory(encode([{"entity_id": "automation.a", "opaque": long}]), "states"),
                         [{"entity_id": "automation.a"}])
        with patch.object(a, "MAX_NODES", 10):
            self.assertEqual(self.reason(encode([{"entity_id": "automation.a"}] * 5), "states"),
                             "structural_limit")


if __name__ == "__main__":
    unittest.main()
