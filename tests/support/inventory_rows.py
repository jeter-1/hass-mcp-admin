"""HAMCP-307: synthetic inventory rows shaped like Core's full payloads.

Every identifier is synthetic (``<domain>.synthetic_NNNNN`` and hexadecimal
counters). The shapes follow Core's ``config/entity_registry/list``,
``config/device_registry/list`` and ``GET /api/states`` rows, so a test sees
the full per-row cost, not a two-key stand-in.
"""


def hexid(prefix, number):
    return f"{prefix}{number:031x}"[-32:]


def registry_row(number, domain="sensor", *, options=True):
    row = {"area_id": None, "categories": {}, "config_entry_id": hexid("c", number),
           "config_subentry_id": None, "created_at": 1_700_000_000.5, "device_id": hexid("d", number),
           "disabled_by": "user" if number % 50 == 7 else None, "entity_category": None,
           "entity_id": f"{domain}.synthetic_{number:05d}", "has_entity_name": True, "hidden_by": None,
           "icon": None, "id": hexid("e", number), "labels": [], "modified_at": 1_700_000_000.5,
           "name": None, "options": {}, "original_name": "Synthetic", "platform": domain,
           "translation_key": None, "unique_id": f"synthetic-{number}"}
    if options:
        row["options"] = {"sensor": {"suggested_display_precision": 1},
                          "conversation": {"should_expose": False}}
    return row


def state_row(number, domain="sensor"):
    when = "2026-01-01T00:00:00.000000+00:00"
    attributes = {"friendly_name": f"Synthetic {number}", "supported_features": 44,
                  "supported_color_modes": ["color_temp", "xy"], "color_mode": "xy",
                  "brightness": 128, "xy_color": [0.31, 0.32], "rgb_color": [255, 240, 230],
                  "hs_color": [27.0, 9.0], "min_color_temp_kelvin": 2000,
                  "max_color_temp_kelvin": 6500, "effect_list": ["none", "synthetic"],
                  "id": str(1_000_000 + number)}
    return {"entity_id": f"{domain}.synthetic_{number:05d}",
            "state": ("on", "off", "unknown", "unavailable")[number % 4],
            "attributes": attributes, "last_changed": when, "last_reported": when, "last_updated": when,
            "context": {"id": hexid("f", number)[:26], "parent_id": None, "user_id": None}}


def device_row(number, *, core=False):
    identifiers = [["hassio", "core"]] if core else [["synthetic", f"device-{number}"]]
    return {"area_id": None, "configuration_url": None, "config_entries": [hexid("c", number)],
            "config_entries_subentries": {hexid("c", number): [None]}, "config_entry_id": hexid("c", number),
            "connections": [], "created_at": 1_700_000_000.5, "disabled_by": None, "entry_type": None,
            "hw_version": None, "id": hexid("d", number), "identifiers": identifiers, "labels": [],
            "manufacturer": "Synthetic", "model": "Synthetic", "model_id": None,
            "modified_at": 1_700_000_000.5, "name_by_user": None, "name": f"Synthetic {number}",
            "primary_config_entry": hexid("c", number), "serial_number": None, "sw_version": "1.0",
            "via_device_id": None, "parent_device_id": None}


def envelope(result, identifier=1):
    return {"id": identifier, "type": "result", "success": True, "result": result}
