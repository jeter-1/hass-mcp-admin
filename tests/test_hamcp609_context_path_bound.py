"""HAMCP-609 / HAMCP-487: a long path is not lost dependency evidence.

An obligation repeats its own ``config_path`` as a ``configuration_path:``
context value. That copy is bounded to ``MAX_OBLIGATION_VALUE_BYTES``; before
this change a path over 109 bytes turned every obligation under it into a
coverage failure although its entity IDs were intact and ``config_path``
still held the whole path.

The golden fixture ``fixtures/hamcp609/exact_obligation_golden.json`` holds
the fingerprint of every obligation of a set of in-bound synthetic documents.
It was written by the shipped code, before this change, by running this module
with ``--generate``; it must not be edited by hand. The test proves that an
obligation that was exact stays byte-identical. Entity IDs and structure are
invented; nothing here reads live data.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.dependency.extraction import (  # noqa: E402
    extract_document_obligation_evidence,
)
from ha_mcp_engineering.dependency.models import (  # noqa: E402
    obligation_fingerprint,
    obligation_material,
)

GOLDEN = Path(__file__).with_name("fixtures") / "hamcp609" / "exact_obligation_golden.json"
LOCK = "lock.front_door"


def _state(entity_id, state):
    return {"condition": "state", "entity_id": entity_id, "state": state}


def _door_lock(deep=False):
    jam = [_state(LOCK, "jammed")]
    return {
        "id": "front_door_lock_bedtime",
        "alias": "Front door lock bedtime",
        "triggers": [
            {"trigger": "state", "entity_id": "binary_sensor.resident_one_in_bed", "to": "on"},
            {"trigger": "time", "at": "23:30:00"},
            {"trigger": "state", "entity_id": LOCK, "to": "unlocked", "for": "00:10:00"},
        ],
        "conditions": [
            _state(LOCK, "unlocked"),
            {"condition": "template", "value_template": "{{ is_state('input_boolean.bedtime_mode', 'on') }}"},
        ],
        "actions": [
            {"if": [_state("binary_sensor.front_door_contact", "off")],
             "then": [{"choose": [{
                 "conditions": [_state(LOCK, "unlocked")],
                 "sequence": [
                     {"action": "lock.lock", "target": {"entity_id": LOCK}},
                     {"choose": [{"conditions": jam, "sequence": [
                         {"action": "notify.mobile_app_resident_one_phone",
                          "data": {"message": "Front door jammed"}}]}]},
                 ],
             }]}],
             "else": [{"action": "notify.mobile_app_resident_one_phone",
                       "data": {"message": "Door open"}}]},
            {"action": "input_boolean.turn_off",
             "target": {"entity_id": "input_boolean.bedtime_mode"}},
        ],
        "mode": "single",
    }


def _templates():
    return {
        "id": "template_heavy",
        "alias": "Template heavy",
        "triggers": [{"trigger": "event", "event_type": "state_changed",
                      "event_data": {"entity_id": "light.hall"}}],
        "conditions": [],
        "actions": [
            {"action": "light.turn_on",
             "target": {"entity_id": "{{ states.light | map(attribute='entity_id') | list }}"}},
            {"action": "homeassistant.turn_off",
             "target": {"entity_id": "{{ expand('group.downstairs') | map(attribute='entity_id') | list }}"}},
            {"action": "notify.notify",
             "data": {"message": "{{ states('sensor.hall_motion') }}"}},
        ],
        "mode": "queued",
    }


def _blueprint_use():
    return {
        "id": "uses_blueprint",
        "alias": "Uses blueprint",
        "use_blueprint": {"path": "motion_light.yaml",
                          "input": {"motion": "binary_sensor.hall_motion",
                                    "lights": ["light.hall", "light.stairs"]}},
    }


def _script():
    return {
        "alias": "Close up",
        "sequence": [
            {"action": "cover.close_cover", "target": {"entity_id": "cover.garage_door"}},
            {"parallel": [
                {"action": "lock.lock", "target": {"entity_id": LOCK}},
                {"action": "switch.turn_off", "target": {"entity_id": "switch.porch"}},
            ]},
        ],
    }


# (name, source_type, source_id, config) — every config stays inside the
# per-value bound, so none of them reaches the code this change touches.
IN_BOUND_SHAPES = (
    ("automation_door_lock", "automation", "front_door_lock_bedtime", _door_lock()),
    ("automation_templates", "automation", "template_heavy", _templates()),
    ("automation_blueprint_use", "automation", "uses_blueprint", _blueprint_use()),
    ("script_close_up", "script", "close_up", _script()),
)


def obligations_of(source_type, source_id, config):
    _f, _d, obligations = extract_document_obligation_evidence(
        source_type=source_type,
        source_id=source_id,
        config=config,
        source_entity_id=f"{source_type}.{source_id}",
        source_name=str(config.get("alias") or source_id),
    )
    return obligations


def golden_values():
    values = {}
    for name, source_type, source_id, config in IN_BOUND_SHAPES:
        values[name] = [
            {"config_path": o.config_path, "fingerprint": obligation_fingerprint(o)}
            for o in sorted(
                obligations_of(source_type, source_id, config),
                key=lambda o: (o.config_path, o.evidence_id),
            )
        ]
    return values


class GoldenFixtureTests(unittest.TestCase):
    def test_shapes_stay_in_bound_so_the_golden_is_not_vacuous(self):
        for name, source_type, source_id, config in IN_BOUND_SHAPES:
            with self.subTest(shape=name):
                obligations = obligations_of(source_type, source_id, config)
                self.assertGreater(len(obligations), 2)
                self.assertFalse(any(o.evidence_bounded for o in obligations))
                self.assertFalse(any(o.coverage_failure_authority for o in obligations))
                self.assertTrue(any(o.context_provenance for o in obligations))

    def test_exact_obligations_are_byte_identical_to_the_shipped_code(self):
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        self.assertEqual(set(golden["shapes"]), {s[0] for s in IN_BOUND_SHAPES})
        self.assertEqual(golden["shapes"], golden_values())


if __name__ == "__main__":
    if "--generate" in sys.argv:
        import subprocess

        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=ROOT
        ).stdout.strip()
        GOLDEN.write_text(
            json.dumps(
                {
                    "provenance": {
                        "generated_by": "python tests/test_hamcp609_context_path_bound.py --generate",
                        "source_commit": head,
                        "note": "Written by the shipped dependency code before HAMCP-609; do not edit by hand.",
                    },
                    "shapes": golden_values(),
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        print("wrote", GOLDEN)
    else:
        unittest.main()
