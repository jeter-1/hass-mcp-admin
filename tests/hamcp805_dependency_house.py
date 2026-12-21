"""HAMCP-805 (E3): a house-scale synthetic dependency model.

The HAMCP-738 Evidence probe measures ``index_build`` and
``configuration_integrity_analysis`` on this model. Its composition is the
house the N1 diagnosis measured (2.19.0 Builder B handoff): 1,956 /states rows
with realistic attribute shapes, 3,003 entity-registry rows and 127
automations, each with nested ``choose`` branches. Sizes are synthetic
guesses at a real house, not copies of one.

Every value is synthetic. Nothing here contacts a live system.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from tests.hamcp209_fixtures import SyntheticHomeAssistant, record


@dataclass(frozen=True)
class DependencyHouseSize:
    states: int
    registry: int
    automations: int


DEPENDENCY_HOUSE = DependencyHouseSize(states=1_956, registry=3_003, automations=127)
DOMAINS = (
    "sensor", "binary_sensor", "light", "switch", "input_boolean",
    "media_player", "climate", "cover",
)


def house_automation(index: int) -> dict[str, Any]:
    lights = [f"light.synthetic_{(index * 3 + k) % 400:04d}" for k in range(3)]
    return record(
        f"automation.synthetic_a{index:04d}",
        {
            "id": f"synthetic_a{index:04d}",
            "alias": f"Synthetic automation {index}",
            "trigger": [
                {"platform": "state", "entity_id": [
                    f"binary_sensor.synthetic_{index % 300:04d}",
                    f"sensor.synthetic_{index % 500:04d}",
                ]},
                {"platform": "numeric_state",
                 "entity_id": f"sensor.synthetic_{(index + 7) % 500:04d}", "above": 3},
            ],
            "condition": [
                {"condition": "state", "entity_id": f"input_boolean.synthetic_{index % 50:04d}",
                 "state": "on"},
                {"condition": "template",
                 "value_template": "{{ is_state('sun.sun', 'below_horizon') }}"},
            ],
            "action": [
                {"choose": [
                    {"conditions": [{"condition": "state",
                                     "entity_id": f"switch.synthetic_{index % 200:04d}",
                                     "state": "off"}],
                     "sequence": [{"service": "light.turn_on", "target": {"entity_id": lights},
                                   "data": {"brightness": 128}}]},
                    {"conditions": [{"condition": "numeric_state",
                                     "entity_id": f"sensor.synthetic_{(index + 11) % 500:04d}",
                                     "below": 5}],
                     "sequence": [{"service": "light.turn_off",
                                   "target": {"entity_id": lights[:2]}}]},
                ], "default": [{"service": "switch.turn_on", "target": {
                    "entity_id": f"switch.synthetic_{(index + 1) % 200:04d}"}}]},
                {"delay": {"seconds": 5}},
                {"service": "media_player.volume_set",
                 "target": {"entity_id": f"media_player.synthetic_{index % 20:04d}"},
                 "data": {"volume_level": 0.3}},
            ],
        },
    )


class DependencyHouse(SyntheticHomeAssistant):
    """``SyntheticHomeAssistant`` with the house's inventories, built once."""

    def __init__(self, size: DependencyHouseSize = DEPENDENCY_HOUSE) -> None:
        super().__init__([house_automation(index) for index in range(size.automations)])
        self.size = size
        self._states: list[dict[str, Any]] | None = None
        self._registry: list[dict[str, Any]] | None = None

    def states(self) -> list[dict[str, Any]]:
        if self._states is None:
            rows = super().states()
            for n in range(max(0, self.size.states - len(rows))):
                domain = DOMAINS[n % len(DOMAINS)]
                rows.append({
                    "entity_id": f"{domain}.synthetic_{n // len(DOMAINS):04d}",
                    "state": "on" if n % 2 else "21.5",
                    "attributes": {
                        "friendly_name": f"Synthetic {domain} {n}",
                        "unit_of_measurement": "°C", "device_class": "temperature",
                        "state_class": "measurement", "icon": "mdi:synthetic",
                        "supported_features": 44, "options": [f"o{k}" for k in range(8)],
                        "source_list": ([f"synthetic source {k}" for k in range(6)]
                                        if domain == "media_player" else []),
                        "extra": {"nested": [{"k": k, "v": "x" * 20} for k in range(4)]},
                    },
                    "last_changed": "2026-12-16T12:00:00+00:00",
                    "last_updated": "2026-12-16T12:00:00+00:00",
                    "context": {"id": f"01SYNTHETIC{n:014d}", "parent_id": None, "user_id": None},
                })
            self._states = rows
        return self._states

    def registry(self) -> list[dict[str, Any]]:
        if self._registry is None:
            states = self.states()
            self._registry = [
                {
                    "entity_id": (states[k]["entity_id"] if k < len(states)
                                  else f"sensor.synthetic_orphan_{k:05d}"),
                    "platform": "synthetic", "unique_id": f"unique_{k}",
                    "device_id": f"synthetic_device_{k % 300:04d}", "area_id": None, "labels": [],
                    "disabled_by": None, "hidden_by": None, "name": None, "icon": None,
                    "original_name": f"Synthetic {k}", "has_entity_name": True,
                    "entity_category": None, "config_entry_id": f"synthetic_entry_{k % 40:03d}",
                    "id": f"synthetic_reg_{k:05d}",
                    "options": {"conversation": {"should_expose": False}},
                    "translation_key": None, "created_at": 1765000000.0,
                    "modified_at": 1765000000.0, "categories": {},
                }
                for k in range(self.size.registry)
            ]
        return self._registry
