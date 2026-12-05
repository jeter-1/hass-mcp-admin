"""HAMCP-609: a deep automation is not opaque only because its path is long.

Three synthetic automation shapes nest ``choose``/``if`` blocks deeply enough
that a ``configuration_path:`` context value exceeds the per-value obligation
bound. Before this change that copy of the location was digested as lost
target detail, so every obligation under it became a coverage failure and the
automation could not be ruled out for any target, although its entity IDs were
intact and ``bounded_sources`` named the bound ``unclassified``.

Only the obligation's own over-bound location copy is digested; the full path
stays in ``config_path``. Every other evidence loss keeps failing closed, and
now names the bound that fired (C3). The fixtures reuse the three shapes of
the deferred HAMCP-474 D1 work (aa4b7a59). Entity IDs and structure are
invented; nothing here reads live data.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.dependency import models as dependency_models  # noqa: E402
from ha_mcp_engineering.dependency.bounded_sources import (  # noqa: E402
    bound_table,
    bounded_source_entries,
)
from ha_mcp_engineering.dependency.extraction import (  # noqa: E402
    extract_document_obligation_evidence,
)
from ha_mcp_engineering.dependency.models import (  # noqa: E402
    DependencyObligation,
    MAX_OBLIGATION_VALUE_BYTES,
    obligation_fingerprint,
    obligation_material,
)

LOCATION_PREFIX = "configuration_path:"
LOCK = "lock.front_door"
OVERSIZED_COVER = "cover." + "z" * (MAX_OBLIGATION_VALUE_BYTES + 12)


def _state(entity_id, state):
    return {"condition": "state", "entity_id": entity_id, "state": state}


def _garage_conditions():
    return [
        _state("binary_sensor.resident_one_in_bed", "on"),
        _state("binary_sensor.resident_two_in_bed", "on"),
        _state("cover.garage_door", "open"),
        _state("input_boolean.garage_auto_close", "on"),
        _state("binary_sensor.garage_obstruction", "off"),
    ]


def _away_or_in_bed(prefix):
    return {
        "condition": "or",
        "conditions": [
            {"condition": "and", "conditions": [
                _state("person.resident_one", "not_home"),
                _state("person.resident_two", "not_home"),
                _state("cover.garage_door", "open"),
            ]},
            {"condition": "and", "conditions": [
                _state("binary_sensor.resident_one_in_bed", "on"),
                _state("binary_sensor.resident_two_in_bed", "on"),
                _state(f"input_boolean.{prefix}_override", "off"),
            ]},
        ],
    }


def _close_cover(entity_id="cover.garage_door"):
    return {"action": "cover.close_cover", "target": {"entity_id": entity_id}}


def close_garage_both_in_bed(cover="cover.garage_door"):
    """Four nested ``choose`` levels, four options at the outer level."""

    def level(depth):
        if depth == 0:
            return [_close_cover(cover)]
        return [{
            "choose": [
                {"conditions": _garage_conditions(), "sequence": level(depth - 1)}
                for _ in range(4 if depth == 4 else 1)
            ],
            "default": [{
                "action": "notify.mobile_app_resident_one_phone",
                "data": {"message": "skip"},
            }],
        }]

    return {
        "id": "close_garage_both_in_bed",
        "alias": "Close garage when both in bed",
        "triggers": [
            {"trigger": "state", "entity_id": "binary_sensor.resident_one_in_bed", "to": "on"},
            {"trigger": "state", "entity_id": "binary_sensor.resident_two_in_bed", "to": "on"},
        ],
        "conditions": [],
        "actions": level(4),
        "mode": "restart",
    }


def garage_open_30m_away_auto_close_fallback():
    """Three nested ``choose`` blocks, each guarded by an or/and block."""

    def nest(depth):
        if depth == 0:
            return [_close_cover()]
        return [{"choose": [{
            "conditions": [_away_or_in_bed(f"g{depth}")] + _garage_conditions()[:3],
            "sequence": nest(depth - 1),
        }]}]

    return {
        "id": "garage_open_30m_away_auto_close_fallback",
        "alias": "Garage open 30m away auto close fallback",
        "triggers": [
            {"trigger": "state", "entity_id": "cover.garage_door", "to": "open", "for": "00:30:00"},
        ],
        "conditions": [],
        "actions": nest(3),
        "mode": "single",
    }


def front_door_lock_bedtime(*, deep):
    """A bedtime lock; ``deep`` adds or/and/or inside then.choose.sequence.choose."""

    jammed_conditions = [_state(LOCK, "jammed")]
    if deep:
        jammed_conditions = [{"condition": "or", "conditions": [
            {"condition": "and", "conditions": [
                _state(LOCK, "jammed"),
                {"condition": "or", "conditions": [
                    _state("binary_sensor.resident_one_in_bed", "on"),
                    _state("binary_sensor.resident_two_in_bed", "on"),
                ]},
            ]},
        ]}]
    return {
        "id": "front_door_lock_bedtime" + ("_deep" if deep else ""),
        "alias": "Front door lock bedtime",
        "triggers": [
            {"trigger": "state", "entity_id": "binary_sensor.resident_one_in_bed", "to": "on"},
            {"trigger": "state", "entity_id": "binary_sensor.resident_two_in_bed", "to": "on"},
            {"trigger": "time", "at": "23:30:00"},
            {"trigger": "state", "entity_id": LOCK, "to": "unlocked", "for": "00:10:00"},
        ],
        "conditions": [
            {"condition": "or", "conditions": [
                {"condition": "and", "conditions": [
                    _state("binary_sensor.resident_one_in_bed", "on"),
                    {"condition": "or", "conditions": [
                        _state("binary_sensor.resident_two_in_bed", "on"),
                        _state("person.resident_two", "not_home"),
                    ]},
                ]},
                {"condition": "time", "after": "23:00:00"},
                _state("input_boolean.bedtime_mode", "on"),
            ]},
            _state(LOCK, "unlocked"),
            _state("binary_sensor.front_door_contact", "off"),
        ],
        "actions": [
            {"if": [_state("binary_sensor.front_door_contact", "off")],
             "then": [{"choose": [{
                 "conditions": [_state(LOCK, "unlocked")],
                 "sequence": [
                     {"action": "lock.lock", "target": {"entity_id": LOCK}},
                     {"choose": [{
                         "conditions": jammed_conditions,
                         "sequence": [{
                             "action": "notify.mobile_app_resident_one_phone",
                             "data": {"message": "Front door jammed"},
                         }],
                     }]},
                 ],
             }]}],
             "else": [{
                 "action": "notify.mobile_app_resident_one_phone",
                 "data": {"message": "Door open"},
             }]},
            {"wait_for_trigger": [{"trigger": "state", "entity_id": LOCK, "to": "locked"}],
             "timeout": "00:01:00"},
            {"action": "input_boolean.turn_off", "target": {"entity_id": "input_boolean.bedtime_mode"}},
            {"action": "logbook.log", "data": {"name": "Front door", "message": "bedtime lock"}},
        ],
        "mode": "single",
    }


DEEP_SHAPES = {
    "close_garage_both_in_bed": close_garage_both_in_bed,
    "garage_open_30m_away_auto_close_fallback": garage_open_30m_away_auto_close_fallback,
    "front_door_lock_bedtime_deep": lambda: front_door_lock_bedtime(deep=True),
}


def _obligations(config):
    _findings, _dynamic, obligations = extract_document_obligation_evidence(
        source_type="automation",
        source_id=config["id"],
        config=config,
        source_entity_id=f"automation.{config['id']}",
        source_name=config["alias"],
    )
    return obligations


def _over_bound(obligation):
    """Return whether the obligation carries a location copy over the bound.

    Structured references carry ``configuration_path:<config_path>`` as their
    context; whole-template reads carry no location copy and are unaffected.
    """

    label = LOCATION_PREFIX + obligation.config_path
    return bool(obligation.context_provenance) and (
        len(label.encode("utf-8")) > MAX_OBLIGATION_VALUE_BYTES
    )


def without_own_path_digest():
    """Restore the binding before HAMCP-609, in which the location copy is lost detail."""

    return patch.object(
        dependency_models,
        "_digest_own_path_context",
        lambda values, path: (tuple(values), False),
    )


class DeepShapeFixtureTests(unittest.TestCase):
    """The fixtures reach the bound, so the assertions below are not vacuous."""

    def test_each_deep_shape_has_an_over_bound_location(self):
        for name, make in DEEP_SHAPES.items():
            with self.subTest(shape=name):
                self.assertTrue(any(_over_bound(o) for o in _obligations(make())))

    def test_without_the_digest_each_deep_shape_is_coverage_failed(self):
        for name, make in DEEP_SHAPES.items():
            with self.subTest(shape=name), without_own_path_digest():
                obligations = _obligations(make())
                failed = [o for o in obligations if o.coverage_failure_authority]
                self.assertTrue(failed)
                self.assertTrue(all(_over_bound(o) for o in failed))
                self.assertEqual(
                    1, bounded_source_entries(obligations).public()["bounded_source_total"]
                )

    def test_shallow_control_never_reaches_the_bound(self):
        obligations = _obligations(front_door_lock_bedtime(deep=False))
        self.assertFalse(any(_over_bound(o) for o in obligations))
        self.assertFalse(any(o.context_digested for o in obligations))
        self.assertFalse(any(o.coverage_failure_authority for o in obligations))


class DeepShapeOwnPathDigestTests(unittest.TestCase):
    def test_deep_shapes_keep_their_classification(self):
        for name, make in DEEP_SHAPES.items():
            with self.subTest(shape=name):
                obligations = _obligations(make())
                self.assertFalse(any(o.coverage_failure_authority for o in obligations))
                self.assertFalse(
                    any(o.lock_projection == "coverage_failure" for o in obligations)
                )
                self.assertEqual(
                    0, bounded_source_entries(obligations).public()["bounded_source_total"]
                )

    def test_the_digest_is_disclosed_for_the_same_obligations(self):
        for name, make in DEEP_SHAPES.items():
            with self.subTest(shape=name):
                with without_own_path_digest():
                    before = {
                        (o.config_path, o.reason_code)
                        for o in _obligations(make())
                        if o.coverage_failure_authority
                    }
                after = {
                    (o.config_path, o.reason_code)
                    for o in _obligations(make())
                    if o.context_digested
                }
                self.assertTrue(before)
                self.assertEqual(before, after)

    def test_full_location_is_kept_and_only_its_copy_is_digested(self):
        for name, make in DEEP_SHAPES.items():
            with self.subTest(shape=name):
                digested = [o for o in _obligations(make()) if _over_bound(o)]
                self.assertTrue(digested)
                for obligation in digested:
                    self.assertTrue(obligation.config_path.startswith("$."))
                    self.assertNotIn("sha256:", obligation.config_path)
                    locations = [
                        value
                        for value in obligation.context_provenance
                        if value.startswith(LOCATION_PREFIX)
                    ]
                    self.assertEqual(1, len(locations))
                    self.assertTrue(
                        locations[0].startswith(LOCATION_PREFIX + "sha256:")
                    )
                    self.assertLessEqual(
                        len(locations[0].encode("utf-8")), MAX_OBLIGATION_VALUE_BYTES
                    )
                    for entity_id in obligation.exact_entity_ids:
                        self.assertFalse(entity_id.startswith(("sha256:", "omitted:")))

    def test_digest_is_deterministic(self):
        for name, make in DEEP_SHAPES.items():
            with self.subTest(shape=name):
                first = [o.context_provenance for o in _obligations(make())]
                second = [o.context_provenance for o in _obligations(make())]
                self.assertEqual(first, second)

    def test_deep_lock_automation_is_complete_for_the_lock_and_not_opaque(self):
        # Before this change the lock obligations were intact, yet two over-bound
        # condition reads failed, so the automation could not be ruled out
        # for any target.
        with without_own_path_digest():
            before = _obligations(front_door_lock_bedtime(deep=True))
        after = _obligations(front_door_lock_bedtime(deep=True))
        self.assertTrue(any(o.coverage_failure_authority for o in before))
        self.assertFalse(any(o.coverage_failure_authority for o in after))
        for obligations in (before, after):
            lock = [o for o in obligations if LOCK in o.exact_entity_ids]
            self.assertEqual(6, len(lock))
            self.assertIn("service_target", {o.relation for o in lock})
            for obligation in lock:
                self.assertFalse(obligation.coverage_failure_authority)
                self.assertEqual("exact_dependency", obligation.outcome)
                self.assertEqual("exact", obligation.lock_projection)


class DeepShapeFailClosedTests(unittest.TestCase):
    """Losing an entity ID in a deep shape still fails, digest or not."""

    def test_oversized_entity_id_beside_a_digest_still_fails(self):
        obligations = _obligations(close_garage_both_in_bed(cover=OVERSIZED_COVER))
        oversized = [
            o for o in obligations
            if o.config_path.endswith(".target.entity_id") and _over_bound(o)
        ]
        self.assertTrue(oversized)
        for obligation in oversized:
            self.assertTrue(obligation.coverage_failure_authority)
            self.assertEqual("coverage_failure", obligation.outcome)
            self.assertEqual("coverage_failure", obligation.lock_projection)
            self.assertNotIn(OVERSIZED_COVER, obligation.exact_entity_ids)
        self.assertEqual(
            1, bounded_source_entries(obligations).public()["bounded_source_total"]
        )
        oversized_ids = {id(o) for o in oversized}
        intact = [
            o for o in obligations
            if _over_bound(o) and id(o) not in oversized_ids
        ]
        self.assertTrue(intact)
        self.assertFalse(any(o.coverage_failure_authority for o in intact))


def _obligation(config_path, **fields):
    """An exact terminal built directly, to isolate the one value under test."""

    base = dict(
        evidence_id="ev_x", source_type="automation", source_id="a1",
        config_path=config_path, relation="service_target",
        outcome="exact_dependency", obligation_kind="exact_entity",
        reason_code="structured_exact_entity_reference",
        semantic_category="structured", semantic_registry_version="v",
        semantic_registry_fingerprint="f", expression_fingerprint="e",
        configuration_fingerprint="c", exact_entity_ids=("lock.front_door",),
        source_entity_id="automation.a1", source_name="A1",
        context_provenance=(LOCATION_PREFIX + config_path,),
        lock_projection="exact",
    )
    base.update(fields)
    return DependencyObligation(**base)


LONG_PATH = "$.actions[0]." + ".".join(["choose[0].sequence[0]"] * 6) + ".target"


class OwnPathDigestBoundaryTests(unittest.TestCase):
    def test_the_boundary_is_the_per_value_bound(self):
        fixed = len(LOCATION_PREFIX)
        for size, digested in (
            (MAX_OBLIGATION_VALUE_BYTES - fixed, False),
            (MAX_OBLIGATION_VALUE_BYTES - fixed + 1, True),
        ):
            with self.subTest(path_bytes=size):
                path = "$." + "p" * (size - 2)
                obligation = _obligation(path)
                self.assertEqual(digested, obligation.context_digested)
                self.assertFalse(obligation.coverage_failure_authority)
                self.assertEqual(path, obligation.config_path)
                self.assertIsNone(obligation.evidence_bound)

    def test_an_in_bound_path_is_kept_verbatim(self):
        obligation = _obligation("$.actions[0].target")
        self.assertEqual(
            (LOCATION_PREFIX + "$.actions[0].target",), obligation.context_provenance
        )

    def test_the_digest_is_a_fixed_function_of_the_path(self):
        first = _obligation(LONG_PATH).context_provenance
        self.assertEqual(first, _obligation(LONG_PATH).context_provenance)
        self.assertNotEqual(first, _obligation(LONG_PATH + "x").context_provenance)

    def test_the_digest_changes_the_fingerprint_only_with_the_path(self):
        self.assertEqual(
            obligation_fingerprint(_obligation(LONG_PATH)),
            obligation_fingerprint(_obligation(LONG_PATH)),
        )
        self.assertNotEqual(
            obligation_fingerprint(_obligation(LONG_PATH)),
            obligation_fingerprint(_obligation(LONG_PATH + "x")),
        )

    def test_a_derived_flag_never_enters_the_fingerprint_material(self):
        material = obligation_material(_obligation(LONG_PATH))
        self.assertNotIn("context_digested", material)
        self.assertNotIn("evidence_bound", material)


class OwnPathDigestFormTests(unittest.TestCase):
    """609-R1-H2: the stored copy is a literal function of the full label."""

    def test_the_stored_copy_is_the_first_32_hex_digits_of_the_full_label(self):
        label = LOCATION_PREFIX + LONG_PATH
        expected = LOCATION_PREFIX + "sha256:" + hashlib.sha256(
            label.encode("utf-8")
        ).hexdigest()[:32]
        (stored,) = _obligation(LONG_PATH).context_provenance
        self.assertEqual(expected, stored)
        self.assertRegex(stored, r"^configuration_path:sha256:[0-9a-f]{32}$")


class DroppedSetIdentityTests(unittest.TestCase):
    """609-R1-H1: the omitted digest identifies the dropped values, not their concatenation."""

    def selectors(self, *tail):
        # 15 values of 128 bytes and one of 118 fill 2038 of the 2048-byte aggregate.
        head = tuple(f"{index:03d}" + "h" * 125 for index in range(15)) + ("t" * 118,)
        return head + tail

    def omitted(self, obligation):
        (last,) = [v for v in obligation.literal_selectors if v.startswith("omitted:")]
        return last

    def test_tails_with_the_same_concatenation_differ(self):
        one = _obligation("$.a", literal_selectors=self.selectors("1234567890ab", "c"))
        two = _obligation("$.a", literal_selectors=self.selectors("1234567890a", "bc"))
        for obligation in (one, two):
            self.assertEqual(
                "obligation_selector_aggregate_limit_exceeded", obligation.evidence_bound
            )
        self.assertNotEqual(self.omitted(one), self.omitted(two))
        self.assertNotEqual(obligation_fingerprint(one), obligation_fingerprint(two))

    def test_the_digest_is_the_unit_separator_join_of_the_dropped_values(self):
        tail = ("1234567890ab", "c", "dd")
        obligation = _obligation("$.a", literal_selectors=self.selectors(*tail))
        expected = "omitted:sha256:" + hashlib.sha256(
            "\x1f".join(tail).encode("utf-8")
        ).hexdigest()[:32]
        self.assertEqual(expected, self.omitted(obligation))


class OwnPathDigestFailClosedTests(unittest.TestCase):
    """Only the exact own-location copy is digested; every other loss fails."""

    def assertFailed(self, obligation, bound):
        self.assertTrue(obligation.coverage_failure_authority)
        self.assertEqual("coverage_failure", obligation.outcome)
        self.assertEqual("coverage_failure", obligation.lock_projection)
        self.assertEqual("coverage_failure", obligation.target_selector_scope)
        self.assertEqual(bound, obligation.evidence_bound)

    def test_a_foreign_over_bound_path_still_fails(self):
        obligation = _obligation(
            "$.a", context_provenance=(LOCATION_PREFIX + LONG_PATH,)
        )
        self.assertFailed(obligation, "obligation_value_limit_exceeded")
        self.assertFalse(obligation.context_digested)

    def test_a_path_the_sanitizer_changes_still_fails(self):
        path = "$.actions[0].token=" + "A1b2C3d4" * 20
        obligation = _obligation(path)
        self.assertTrue(obligation.coverage_failure_authority)
        self.assertFalse(obligation.context_digested)

    def test_another_over_bound_context_value_still_fails(self):
        obligation = _obligation(
            "$.a",
            context_provenance=(
                LOCATION_PREFIX + "$.a",
                "entity_set_producer:" + "x" * 140,
            ),
        )
        self.assertFailed(obligation, "obligation_value_limit_exceeded")

    def test_an_oversized_entity_id_beside_a_long_path_still_fails(self):
        obligation = _obligation(
            LONG_PATH, exact_entity_ids=("cover." + "z" * 140,)
        )
        self.assertFailed(obligation, "obligation_value_limit_exceeded")
        self.assertTrue(obligation.context_digested)

    def test_the_context_aggregate_still_fails_and_is_named(self):
        context = tuple(f"producer:{index:03d}:" + "y" * 100 for index in range(12))
        obligation = _obligation("$.a", context_provenance=context)
        self.assertFailed(obligation, "obligation_context_aggregate_limit_exceeded")

    def test_each_aggregate_is_named_for_its_own_list(self):
        cases = (
            ("exact_entity_ids", 8_192, "obligation_exact_aggregate_limit_exceeded"),
            ("literal_selectors", 2_048, "obligation_selector_aggregate_limit_exceeded"),
            ("possible_entity_domains", 1_024, "obligation_domain_aggregate_limit_exceeded"),
        )
        for field_name, limit, reason in cases:
            with self.subTest(field=field_name):
                count = limit // 100 + 3
                values = tuple(f"v{index:04d}" + "q" * 110 for index in range(count))
                self.assertFailed(_obligation("$.a", **{field_name: values}), reason)

    def test_a_value_bound_is_named_even_after_a_sanitized_value(self):
        obligation = _obligation(
            "$.a",
            literal_selectors=(
                "Bearer abcdefghijklmnopqrstuvwxyz0123456789",
                "x" * 140,
            ),
        )
        self.assertFailed(obligation, "obligation_value_limit_exceeded")

    def test_a_sanitized_value_does_not_hide_a_later_aggregate_bound(self):
        # 609-R1-M1: the aggregate arm names its bound after a sanitized loss.
        selectors = ("Bearer abcdefghijklmnopqrstuvwxyz0123456789",) + tuple(
            f"v{index:04d}" + "q" * 95 for index in range(30)
        )
        obligation = _obligation("$.a", literal_selectors=selectors)
        self.assertFailed(obligation, "obligation_selector_aggregate_limit_exceeded")
        (entry,) = bounded_source_entries((obligation,)).public()["bounded_sources"]
        self.assertEqual("obligation_selector_aggregate_limit_exceeded", entry["reason_code"])
        self.assertEqual("MAX_OBLIGATION_SELECTOR_AGGREGATE_BYTES", entry["bound"])

    def test_an_earlier_value_loss_still_wins_over_a_later_aggregate(self):
        selectors = ("x" * 140,) + tuple(f"v{index:04d}" + "q" * 95 for index in range(30))
        self.assertFailed(
            _obligation("$.a", literal_selectors=selectors),
            "obligation_value_limit_exceeded",
        )

    def test_a_digested_path_is_not_marked_evidence_bounded(self):
        obligation = _obligation(LONG_PATH)
        self.assertTrue(obligation.context_digested)
        self.assertFalse(obligation.evidence_bounded)

    def test_a_sanitized_value_names_no_bound(self):
        obligation = _obligation(
            "$.a", literal_selectors=("Bearer abcdefghijklmnopqrstuvwxyz0123456789",)
        )
        self.assertTrue(obligation.coverage_failure_authority)
        self.assertIsNone(obligation.evidence_bound)


class NamedBoundTests(unittest.TestCase):
    """C3: an over-bound obligation reports the bound that fired."""

    def entries(self, *obligations):
        return bounded_source_entries(obligations).public()["bounded_sources"]

    def test_the_value_bound_is_named_with_its_constant(self):
        (entry,) = self.entries(
            _obligation("$.a", exact_entity_ids=("cover." + "z" * 140,))
        )
        self.assertEqual("obligation_value_limit_exceeded", entry["reason_code"])
        self.assertEqual(MAX_OBLIGATION_VALUE_BYTES, entry["bound_value"])
        self.assertEqual("MAX_OBLIGATION_VALUE_BYTES", entry["bound"])

    def test_every_new_reason_resolves_to_its_constant(self):
        table = bound_table()
        expected = {
            "obligation_value_limit_exceeded": "MAX_OBLIGATION_VALUE_BYTES",
            "obligation_exact_aggregate_limit_exceeded": "MAX_OBLIGATION_EXACT_AGGREGATE_BYTES",
            "obligation_selector_aggregate_limit_exceeded": "MAX_OBLIGATION_SELECTOR_AGGREGATE_BYTES",
            "obligation_context_aggregate_limit_exceeded": "MAX_OBLIGATION_CONTEXT_AGGREGATE_BYTES",
            "obligation_domain_aggregate_limit_exceeded": "MAX_OBLIGATION_DOMAIN_AGGREGATE_BYTES",
        }
        for reason, constant in expected.items():
            with self.subTest(reason=reason):
                name, value = table[reason]
                self.assertEqual(constant, name)
                self.assertEqual(getattr(dependency_models, constant), value)

    def test_an_obligation_with_a_known_reason_keeps_it(self):
        (entry,) = self.entries(
            _obligation(
                "$.a",
                reason_code="template_ast_node_limit_exceeded",
                exact_entity_ids=("cover." + "z" * 140,),
            )
        )
        self.assertEqual("template_ast_node_limit_exceeded", entry["reason_code"])

    def test_a_sanitized_loss_stays_unclassified(self):
        (entry,) = self.entries(
            _obligation(
                "$.a",
                literal_selectors=("Bearer abcdefghijklmnopqrstuvwxyz0123456789",),
            )
        )
        self.assertEqual("unclassified", entry["bound"])

    def test_a_digested_path_alone_lists_no_source(self):
        self.assertEqual([], self.entries(_obligation(LONG_PATH)))


if __name__ == "__main__":
    unittest.main()
