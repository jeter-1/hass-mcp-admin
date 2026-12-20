"""HAMCP-308: each bounded source says which evidence field lost detail, and how.

Before HAMCP-308 a per-value loss reported ``obligation_value_limit_exceeded``
with no field, a sanitization-only loss reported only the extraction reason
(``bound: "unclassified"``), and the warning called every pair a bound
overrun. Each ``bounded_sources`` entry from the read tools now carries:

* ``bound_cause``: ``{field, kind, constant, bound_value, observed_bytes}``
  (``kind`` is ``value``, ``aggregate`` or ``sanitized``), or ``null`` when the
  entry's own reason names its bound. ``constant`` and ``bound_value`` come
  from ``bound_table()``. A sanitized loss is not a bound: all three of
  ``constant``, ``bound_value`` and ``observed_bytes`` are ``null``.
* ``extraction_reason``: the obligation's own reason, kept separately.

The warning is split into size-bound pairs and sanitized pairs. Fail-closed
behaviour does not change. The governance binding leaves both fields out
(Q-C4a = A; the plan-hash golden is in ``test_hamcp308_approval_material``).
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.dependency import bounded_sources as bs  # noqa: E402
from ha_mcp_engineering.dependency import models as m  # noqa: E402
from ha_mcp_engineering.dependency.models import (  # noqa: E402
    DependencyObligation,
    MAX_OBLIGATION_SELECTOR_AGGREGATE_BYTES,
    MAX_OBLIGATION_VALUE_BYTES,
    obligation_fingerprint,
    obligation_material,
)

import hamcp226_credential_cases as cases  # noqa: E402
import test_hamcp226_named_sources as h  # noqa: E402

LONG_COVER = "cover." + "z" * 140  # 146 bytes
LONG_SELECTOR = "x" * 140
# 30 selectors of 100 bytes: 20 fit (2000 bytes), the 21st would make 2100.
SELECTORS_100 = tuple(f"v{index:04d}" + "q" * 95 for index in range(30))
SANITIZED = "Bearer abcdefghijklmnopqrstuvwxyz0123456789"
# PR791-R1-H2: a sanitized value past MAX_OBLIGATION_VALUE_BYTES (187 bytes).
LONG_SANITIZED = "Bearer " + "a" * 180
ORIGINAL = "structured_exact_entity_reference"
ENTRY_KEYS = {
    "source_type", "source_id", "source_entity_id", "reason_code", "bound",
    "bound_value", "bound_cause", "extraction_reason",
}
SIZE_WARNING = (
    "{n} source/reason pair(s) exceeded dependency-analysis bounds and could "
    "not be ruled out; see bounded_sources."
)
SANITIZED_WARNING = (
    "{n} source/reason pair(s) lost dependency evidence to sanitization (no "
    "size bound) and could not be ruled out; see bounded_sources."
)


def obligation(source_id="a1", **fields):
    """An exact terminal built directly, to isolate the evidence under test."""

    base = dict(
        evidence_id="ev_" + source_id, source_type="automation", source_id=source_id,
        config_path="$.actions[0].target", relation="service_target",
        outcome="exact_dependency", obligation_kind="exact_entity",
        reason_code=ORIGINAL, semantic_category="structured",
        semantic_registry_version="v", semantic_registry_fingerprint="f",
        expression_fingerprint="e", configuration_fingerprint="c",
        exact_entity_ids=("lock.front_door",),
        source_entity_id="automation." + source_id, source_name="A1",
    )
    base.update(fields)
    return DependencyObligation(**base)


def entries(*items, **options):
    return bs.bounded_source_entries(items, **options).public()["bounded_sources"]


class ModelCauseTests(unittest.TestCase):
    """(a) field, (b) kind and (d) bytes, on the obligation itself."""

    def test_a_per_value_loss_names_its_field_and_the_original_bytes(self):
        for fields, field, observed in (
            ({"exact_entity_ids": (LONG_COVER,)}, "exact_entity_ids", 146),
            ({"literal_selectors": (LONG_SELECTOR,)}, "literal_selectors", 140),
            ({"context_provenance": ("note:" + "c" * 150,)}, "context_provenance", 155),
            ({"possible_entity_domains": ("d" * 130,)}, "possible_entity_domains", 130),
        ):
            with self.subTest(field=field):
                item = obligation(**fields)
                self.assertEqual("obligation_value_limit_exceeded", item.evidence_bound)
                self.assertEqual((field, "value", observed), item.evidence_bound_cause)

    def test_an_aggregate_loss_names_the_bytes_the_field_would_have_reached(self):
        item = obligation(literal_selectors=SELECTORS_100)
        self.assertEqual(
            "obligation_selector_aggregate_limit_exceeded", item.evidence_bound
        )
        self.assertEqual(("literal_selectors", "aggregate", 2100), item.evidence_bound_cause)
        self.assertGreater(2100, MAX_OBLIGATION_SELECTOR_AGGREGATE_BYTES)

    def test_an_exact_aggregate_loss_counts_from_the_first_value(self):
        # 70 ids of 120 bytes: 68 fit (8160), the 69th would make 8280 > 8192.
        ids = tuple(f"sensor.{index:04d}" + "e" * 109 for index in range(70))
        item = obligation(exact_entity_ids=ids)
        self.assertEqual(("exact_entity_ids", "aggregate", 8280), item.evidence_bound_cause)

    def test_an_earlier_value_loss_wins_over_a_later_aggregate_in_one_field(self):
        item = obligation(literal_selectors=(LONG_SELECTOR,) + SELECTORS_100)
        self.assertEqual(("literal_selectors", "value", 140), item.evidence_bound_cause)

    def test_the_first_field_in_order_names_the_cause(self):
        item = obligation(
            literal_selectors=(LONG_SELECTOR,),
            possible_entity_domains=("d" * 130,),
            exact_entity_ids=(LONG_COVER,),
        )
        self.assertEqual(("exact_entity_ids", "value", 146), item.evidence_bound_cause)
        later = obligation(
            literal_selectors=SELECTORS_100, context_provenance=("note:" + "c" * 150,)
        )
        self.assertEqual(("literal_selectors", "aggregate", 2100), later.evidence_bound_cause)

    def test_a_sanitized_loss_names_its_field_and_no_bound(self):
        item = obligation(literal_selectors=(SANITIZED,))
        self.assertTrue(item.coverage_failure_authority)
        self.assertIsNone(item.evidence_bound)
        self.assertEqual(("literal_selectors", "sanitized", None), item.evidence_bound_cause)

    def test_a_size_loss_in_any_field_wins_over_an_earlier_sanitized_field(self):
        item = obligation(
            literal_selectors=(SANITIZED,), possible_entity_domains=("d" * 130,)
        )
        self.assertEqual("obligation_value_limit_exceeded", item.evidence_bound)
        self.assertEqual(
            ("possible_entity_domains", "value", 130), item.evidence_bound_cause
        )

    def test_a_later_size_loss_in_a_sanitized_field_is_a_size_loss(self):
        item = obligation(literal_selectors=(SANITIZED, LONG_SELECTOR))
        self.assertEqual(("literal_selectors", "value", 140), item.evidence_bound_cause)

    def test_a_later_aggregate_loss_in_a_sanitized_field_is_a_size_loss(self):
        item = obligation(literal_selectors=(SANITIZED,) + SELECTORS_100)
        self.assertEqual(
            "obligation_selector_aggregate_limit_exceeded", item.evidence_bound
        )
        field, kind, observed = item.evidence_bound_cause
        self.assertEqual(("literal_selectors", "aggregate"), (field, kind))
        self.assertGreater(observed, MAX_OBLIGATION_SELECTOR_AGGREGATE_BYTES)

    def test_no_target_detail_lost_means_no_cause(self):
        self.assertIsNone(obligation().evidence_bound_cause)
        named = obligation(source_name="n" * 300)
        self.assertTrue(named.evidence_bounded)
        self.assertIsNone(named.evidence_bound_cause)
        self.assertFalse(named.coverage_failure_authority)

    def test_the_cause_is_derived_never_constructor_input(self):
        with self.assertRaises(TypeError):
            obligation(evidence_bound_cause=("exact_entity_ids", "value", 1))

    def test_the_cause_never_enters_the_fingerprint_material(self):
        item = obligation(exact_entity_ids=(LONG_COVER,))
        material = obligation_material(item)
        fingerprint = obligation_fingerprint(item)
        self.assertNotIn("evidence_bound_cause", material)
        altered = replace(item)
        object.__setattr__(altered, "evidence_bound_cause", ("literal_selectors", "aggregate", 1))
        self.assertEqual(material, obligation_material(altered))
        self.assertEqual(fingerprint, obligation_fingerprint(altered))

    def test_fail_closed_is_unchanged(self):
        for fields in (
            {"exact_entity_ids": (LONG_COVER,)},
            {"literal_selectors": SELECTORS_100},
            {"literal_selectors": (SANITIZED,)},
        ):
            with self.subTest(fields=sorted(fields)):
                item = obligation(**fields)
                self.assertTrue(item.coverage_failure_authority)
                self.assertEqual("coverage_failure", item.outcome)
                self.assertEqual("coverage_failure", item.lock_projection)
                self.assertTrue(item.limit_exceeded)


class EntryCauseTests(unittest.TestCase):
    """(c) constant and value from bound_table, (e) no fabricated bound, (f) extraction reason."""

    def test_a_value_loss_entry(self):
        (entry,) = entries(obligation(exact_entity_ids=(LONG_COVER,)))
        self.assertEqual(ENTRY_KEYS, set(entry))
        self.assertEqual("obligation_value_limit_exceeded", entry["reason_code"])
        self.assertEqual("MAX_OBLIGATION_VALUE_BYTES", entry["bound"])
        self.assertEqual(
            {
                "field": "exact_entity_ids",
                "kind": "value",
                "constant": "MAX_OBLIGATION_VALUE_BYTES",
                "bound_value": MAX_OBLIGATION_VALUE_BYTES,
                "observed_bytes": 146,
            },
            entry["bound_cause"],
        )
        self.assertEqual(ORIGINAL, entry["extraction_reason"])

    def test_an_aggregate_loss_entry(self):
        (entry,) = entries(obligation(literal_selectors=SELECTORS_100))
        self.assertEqual(
            {
                "field": "literal_selectors",
                "kind": "aggregate",
                "constant": "MAX_OBLIGATION_SELECTOR_AGGREGATE_BYTES",
                "bound_value": MAX_OBLIGATION_SELECTOR_AGGREGATE_BYTES,
                "observed_bytes": 2100,
            },
            entry["bound_cause"],
        )
        self.assertEqual(ORIGINAL, entry["extraction_reason"])

    def test_a_sanitized_loss_entry_fabricates_no_bound(self):
        (entry,) = entries(obligation(literal_selectors=(SANITIZED,)))
        self.assertEqual(ORIGINAL, entry["reason_code"])
        self.assertEqual(bs.UNCLASSIFIED, entry["bound"])
        self.assertIsNone(entry["bound_value"])
        self.assertEqual(
            {
                "field": "literal_selectors",
                "kind": "sanitized",
                "constant": None,
                "bound_value": None,
                "observed_bytes": None,
            },
            entry["bound_cause"],
        )
        self.assertEqual(ORIGINAL, entry["extraction_reason"])

    def test_the_constant_and_value_are_read_from_the_bound_table(self):
        table = dict(bs.bound_table())
        table["obligation_value_limit_exceeded"] = ("SYNTHETIC_VALUE_BOUND", 7)
        table["obligation_selector_aggregate_limit_exceeded"] = ("SYNTHETIC_SELECTOR_BOUND", 9)
        with mock.patch.object(bs, "bound_table", lambda: table):
            (value,) = entries(obligation(exact_entity_ids=(LONG_COVER,)))
            (aggregate,) = entries(obligation(literal_selectors=SELECTORS_100))
        self.assertEqual(("SYNTHETIC_VALUE_BOUND", 7), (
            value["bound_cause"]["constant"], value["bound_cause"]["bound_value"]))
        self.assertEqual(("SYNTHETIC_SELECTOR_BOUND", 9), (
            aggregate["bound_cause"]["constant"], aggregate["bound_cause"]["bound_value"]))

    def test_a_reason_the_table_knows_carries_no_cause(self):
        item = obligation(
            reason_code="template_source_limit_exceeded", exact_entity_ids=(LONG_COVER,)
        )
        (entry,) = entries(item)
        self.assertEqual("template_source_limit_exceeded", entry["reason_code"])
        self.assertIsNone(entry["bound_cause"])
        self.assertEqual("template_source_limit_exceeded", entry["extraction_reason"])

    def test_a_terminal_without_evidence_carries_no_cause(self):
        terminal = SimpleNamespace(
            outcome="coverage_failure", reason_code="automation_inventory_limit_exceeded",
            source_type="automation", source_id="x", source_entity_id="automation.x",
        )
        (entry,) = entries(terminal)
        self.assertIsNone(entry["bound_cause"])
        self.assertEqual("automation_inventory_limit_exceeded", entry["extraction_reason"])

    def test_an_unshowable_extraction_reason_is_unclassified(self):
        item = obligation(reason_code="r" * 300, exact_entity_ids=(LONG_COVER,))
        (entry,) = entries(item)
        self.assertEqual("obligation_value_limit_exceeded", entry["reason_code"])
        self.assertEqual(bs.UNCLASSIFIED, entry["extraction_reason"])
        self.assertEqual("value", entry["bound_cause"]["kind"])

    def test_an_extraction_reason_carrying_a_known_secret_is_unclassified(self):
        # PR791-R1-H1: a short reason is screened against the configured
        # secrets, not only by length. The control shows the same reason is
        # shown when no secret is configured.
        reason = "prefix_" + cases.KNOWN_SECRET + "_suffix"
        self.assertLessEqual(len(reason), 256)
        item = obligation(reason_code=reason, exact_entity_ids=(LONG_COVER,))
        self.assertEqual(reason, entries(item)[0]["extraction_reason"])
        built = bs.bounded_source_entries([item], known_secrets=(cases.KNOWN_SECRET,))
        (entry,) = built.entries
        self.assertEqual("obligation_value_limit_exceeded", entry["reason_code"])
        self.assertEqual(bs.UNCLASSIFIED, entry["extraction_reason"])
        self.assertNotIn(cases.KNOWN_SECRET, json.dumps(built.public()))

    def test_an_extraction_reason_shaped_like_a_credential_is_unclassified(self):
        reason = cases.credential_url()
        self.assertLessEqual(len(reason), 256)
        item = obligation(reason_code=reason, exact_entity_ids=(LONG_COVER,))
        for known in ((), (cases.KNOWN_SECRET,)):
            with self.subTest(known_secrets=bool(known)):
                built = bs.bounded_source_entries([item], known_secrets=known)
                (entry,) = built.entries
                self.assertEqual(bs.UNCLASSIFIED, entry["extraction_reason"])
                self.assertNotIn(cases.DB_PASSWORD, json.dumps(built.public()))

    def test_a_long_sanitized_value_leaks_no_size_and_fabricates_no_bound(self):
        # PR791-R1-H2: the size is measured after sanitization, so a secret
        # longer than the value bound is still a sanitized loss.
        self.assertGreater(len(LONG_SANITIZED.encode("utf-8")), MAX_OBLIGATION_VALUE_BYTES)
        item = obligation(literal_selectors=(LONG_SANITIZED,))
        self.assertIsNone(item.evidence_bound)
        self.assertEqual(("literal_selectors", "sanitized", None), item.evidence_bound_cause)
        built = bs.bounded_source_entries([item])
        (entry,) = built.entries
        self.assertEqual(bs.UNCLASSIFIED, entry["bound"])
        self.assertIsNone(entry["bound_value"])
        self.assertEqual(
            {"field": "literal_selectors", "kind": "sanitized", "constant": None,
             "bound_value": None, "observed_bytes": None},
            entry["bound_cause"],
        )
        self.assertEqual([SANITIZED_WARNING.format(n=1)], bs.screening_warnings(built))
        self.assertNotIn(str(len(LONG_SANITIZED.encode("utf-8"))), json.dumps(built.public()))

    def test_one_entry_per_pair_with_a_deterministic_cause(self):
        first = obligation(literal_selectors=(LONG_SELECTOR,), reason_code="z_reason")
        second = obligation(exact_entity_ids=(LONG_COVER,))
        for order in ((first, second), (second, first)):
            with self.subTest(order=[item.reason_code for item in order]):
                built = bs.bounded_source_entries(order)
                (entry,) = built.entries
                self.assertEqual(1, built.total)
                self.assertEqual("exact_entity_ids", entry["bound_cause"]["field"])
                self.assertEqual(ORIGINAL, entry["extraction_reason"])

    def test_the_cause_and_extraction_reason_come_from_one_obligation(self):
        # PR791-R1-L2: both describe the obligation whose cause is reported,
        # whatever order the reasons sort in.
        selector = obligation(literal_selectors=(LONG_SELECTOR,), reason_code="a_reason_from_selector")
        exact = obligation(exact_entity_ids=(LONG_COVER,), reason_code="z_reason_from_exact")
        for order in ((selector, exact), (exact, selector)):
            with self.subTest(first=order[0].reason_code):
                (entry,) = bs.bounded_source_entries(order).entries
                self.assertEqual("exact_entity_ids", entry["bound_cause"]["field"])
                self.assertEqual("z_reason_from_exact", entry["extraction_reason"])

    def test_an_obligation_with_a_cause_is_reported_before_one_without(self):
        # A reason the table knows carries no cause; beside an obligation
        # that has one on the same pair, the cause and its reason are shown.
        known = obligation(
            reason_code="obligation_value_limit_exceeded", exact_entity_ids=(LONG_COVER,))
        caused = obligation(exact_entity_ids=(LONG_COVER,))
        for order in ((known, caused), (caused, known)):
            with self.subTest(first=order[0].reason_code):
                (entry,) = bs.bounded_source_entries(order).entries
                self.assertEqual("exact_entity_ids", entry["bound_cause"]["field"])
                self.assertEqual(ORIGINAL, entry["extraction_reason"])

    def test_the_public_counts_keep_their_keys(self):
        built = bs.bounded_source_entries([obligation(literal_selectors=(SANITIZED,))])
        self.assertEqual(
            {"bounded_sources", "bounded_sources_omitted", "bounded_sources_withheld",
             "bounded_source_total"},
            set(built.public()),
        )


def carrying(cause):
    """A terminal carrying a cause the model never writes, to test the guards."""

    return SimpleNamespace(
        outcome="coverage_failure", reason_code=ORIGINAL, source_type="automation",
        source_id="x", source_entity_id="automation.x", evidence_bound_cause=cause,
    )


class CauseGuardTests(unittest.TestCase):
    """Each layer refuses a malformed cause on its own (O10)."""

    def test_an_unknown_field_or_kind_is_no_cause(self):
        for cause in (
            ("source_name", "value", 10),
            ("exact_entity_ids", "truncated", 10),
            ("exact_entity_ids", None, 10),
        ):
            with self.subTest(cause=cause):
                self.assertIsNone(bs._evidence_cause(carrying(cause), ORIGINAL))
                (entry,) = entries(carrying(cause))
                self.assertIsNone(entry["bound_cause"])

    def test_a_sanitized_cause_drops_any_byte_count_when_read(self):
        self.assertEqual(
            ("literal_selectors", "sanitized", None),
            bs._evidence_cause(carrying(("literal_selectors", "sanitized", 77)), ORIGINAL),
        )

    def test_a_sanitized_cause_publishes_no_bound_or_byte_count(self):
        self.assertEqual(
            {"field": "literal_selectors", "kind": "sanitized", "constant": None,
             "bound_value": None, "observed_bytes": None},
            bs._public_cause(("literal_selectors", "sanitized", 77)),
        )
        (entry,) = entries(carrying(("literal_selectors", "sanitized", 77)))
        self.assertIsNone(entry["bound_cause"]["observed_bytes"])

    def test_a_size_cause_without_an_integer_byte_count_publishes_none(self):
        self.assertEqual(
            ("exact_entity_ids", "value", None),
            bs._evidence_cause(carrying(("exact_entity_ids", "value", "146")), ORIGINAL),
        )
        # PR791-R1-L1: a bool is an int in Python, but never a byte count.
        for flag in (True, False):
            with self.subTest(observed=flag):
                self.assertEqual(
                    ("exact_entity_ids", "value", None),
                    bs._evidence_cause(carrying(("exact_entity_ids", "value", flag)), ORIGINAL),
                )
                (entry,) = entries(carrying(("exact_entity_ids", "value", flag)))
                self.assertIsNone(entry["bound_cause"]["observed_bytes"])


class WarningSplitTests(unittest.TestCase):
    def warnings(self, *items):
        return bs.screening_warnings(bs.bounded_source_entries(items))

    def test_size_only_keeps_the_old_text(self):
        self.assertEqual(
            [SIZE_WARNING.format(n=1)],
            self.warnings(obligation(exact_entity_ids=(LONG_COVER,))),
        )

    def test_sanitized_only_is_not_called_a_bound(self):
        self.assertEqual(
            [SANITIZED_WARNING.format(n=1)],
            self.warnings(obligation(literal_selectors=(SANITIZED,))),
        )

    def test_the_two_are_split(self):
        self.assertEqual(
            [SIZE_WARNING.format(n=2), SANITIZED_WARNING.format(n=1)],
            self.warnings(
                obligation("a1", exact_entity_ids=(LONG_COVER,)),
                obligation("a2", literal_selectors=SELECTORS_100),
                obligation("a3", literal_selectors=(SANITIZED,)),
            ),
        )

    def test_a_withheld_sanitized_pair_is_not_called_a_bound(self):
        # PR791-R1-M1: a pair whose identifier the screen withholds still
        # counts as sanitized, so it is never reported as a size overrun.
        built = bs.bounded_source_entries(
            [obligation("a_" + cases.KNOWN_SECRET, literal_selectors=(SANITIZED,))],
            known_secrets=(cases.KNOWN_SECRET,),
        )
        self.assertEqual((1, 1, 1), (built.total, built.withheld, built.sanitized))
        self.assertEqual(
            [SANITIZED_WARNING.format(n=1),
             "1 bounded source(s) could not be named: the credential screen withheld their identifier."],
            bs.screening_warnings(built),
        )

    def test_sanitized_pairs_are_counted_before_the_list_bound(self):
        count = bs.MAX_BOUNDED_SOURCES + 1
        built = bs.bounded_source_entries(
            [obligation(f"s{index:03d}", literal_selectors=(SANITIZED,))
             for index in range(count)]
        )
        self.assertEqual(count, built.total)
        self.assertEqual(
            [SANITIZED_WARNING.format(n=count),
             f"1 bounded source entr(ies) were omitted after the first {bs.MAX_BOUNDED_SOURCES}."],
            bs.screening_warnings(built),
        )


class ReadToolTests(unittest.IsolatedAsyncioTestCase):
    """The read tools show the cause; the governance binding does not."""

    def house(self):
        over = h.automation(
            "over_bound", "Over bound",
            {"id": "over_bound", "alias": "Over bound",
             "trigger": [{"platform": "time", "at": "05:00:00"}],
             "action": [{"service": "light.turn_on",
                         "target": {"entity_id": ["light." + "z" * 140, "light.kitchen"]}}]},
        )
        return h.house(over_bound=over)

    def over_bound(self, data):
        (entry,) = [item for item in data["bounded_sources"] if item["source_id"] == "over_bound"]
        return entry

    def assert_caused(self, data):
        entry = self.over_bound(data)
        self.assertEqual(ENTRY_KEYS, set(entry))
        self.assertEqual("obligation_value_limit_exceeded", entry["reason_code"])
        self.assertEqual(
            {"field": "exact_entity_ids", "kind": "value",
             "constant": "MAX_OBLIGATION_VALUE_BYTES",
             "bound_value": MAX_OBLIGATION_VALUE_BYTES, "observed_bytes": 146},
            entry["bound_cause"],
        )
        self.assertEqual(ORIGINAL, entry["extraction_reason"])
        (template,) = [item for item in data["bounded_sources"]
                       if item["source_id"] == "token_refresh"]
        self.assertIsNone(template["bound_cause"])
        self.assertEqual("template_source_limit_exceeded", template["extraction_reason"])

    async def test_configuration_integrity_analysis_shows_the_cause(self):
        result = await h.integrity(*self.house())
        self.assert_caused(result.data)
        self.assertIn(SIZE_WARNING.format(n=2), result.warnings)

    async def test_entity_dependency_analysis_shows_the_cause(self):
        result = await h.dependency(*self.house(), "sensor.live")
        self.assert_caused(result.data)
        self.assertIn(SIZE_WARNING.format(n=2), result.warnings)

    async def test_the_governance_binding_leaves_both_fields_out(self):
        binding = await h.helper(*self.house())
        self.assertEqual(2, len(binding["bounded_sources"]))
        for entry in binding["bounded_sources"]:
            self.assertEqual(ENTRY_KEYS - {"bound_cause", "extraction_reason"}, set(entry))
        self.assertEqual(
            "obligation_value_limit_exceeded",
            self.over_bound(binding)["reason_code"],
        )


if __name__ == "__main__":
    unittest.main()
