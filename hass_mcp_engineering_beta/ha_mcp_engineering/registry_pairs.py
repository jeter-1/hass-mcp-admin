"""Positive allowlist for device-registry connection and identifier pairs.

A pair passes only when its discriminator is listed and its value matches that
discriminator's format in full. Everything else is dropped and only counted, so
no Thread, Matter, Zigbee or Z-Wave credential material can pass.
"""

from __future__ import annotations

import re
from typing import Any

PAIR_EXAMINE_LIMIT = 64
PAIR_VALUE_MAX = 64

_A = re.ASCII
_EUI64_COLON = r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){7}"
_EUI64_HEX = r"0x[0-9A-Fa-f]{16}"

# Positive registry-pair allowlists (design section 6.5). Exact,
# case-sensitive discriminator; anchored ASCII full match on the value.
CONNECTION_FORMATS: dict[str, re.Pattern[str]] = {
    "mac": re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", _A),
    "bluetooth": re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}", _A),
    "zigbee": re.compile(_EUI64_COLON, _A),
    "upnp": re.compile(
        r"uuid:[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}",
        _A,
    ),
    "ieee": re.compile(rf"(?:{_EUI64_COLON}|{_EUI64_HEX})", _A),
}
IDENTIFIER_FORMATS: dict[str, re.Pattern[str]] = {
    "zha": re.compile(_EUI64_COLON, _A),
    "zwave_js": re.compile(
        r"[0-9]{1,10}-[0-9]{1,4}"
        r"|[0-9]{1,10}-[0-9]{1,4}-[0-9]{1,3}"
        r"|[0-9]{1,10}-[0-9]{1,4}-[0-9]{1,5}:[0-9]{1,5}:[0-9]{1,5}",
        _A,
    ),
    "matter": re.compile(
        r"deviceid_[0-9A-F]{16}-[0-9A-F]{16}-(?:MatterNodeDevice|[0-9]{1,5})", _A
    ),
    "mqtt": re.compile(r"zigbee2mqtt_(?:bridge_)?0x[0-9A-Fa-f]{16}", _A),
    "hassio": re.compile(r"core|supervisor|host|OS", _A),
}


def project_registry_pairs(value: Any, formats: dict[str, re.Pattern[str]]) -> tuple[list[list[str]], int]:
    """Return ``(passing pairs, withheld count)`` for one registry pair array."""

    if not isinstance(value, list):
        return [], 1
    withheld = max(len(value) - PAIR_EXAMINE_LIMIT, 0)
    kept: list[list[str]] = []
    seen: set[tuple[str, str]] = set()
    for entry in value[:PAIR_EXAMINE_LIMIT]:
        if (
            not isinstance(entry, list)
            or len(entry) != 2
            or not isinstance(entry[0], str)
            or not isinstance(entry[1], str)
        ):
            withheld += 1
            continue
        discriminator, pair_value = entry
        pattern = formats.get(discriminator)
        if (
            pattern is None
            or not 1 <= len(pair_value) <= PAIR_VALUE_MAX
            or pattern.fullmatch(pair_value) is None
        ):
            withheld += 1
            continue
        key = (discriminator, pair_value)
        if key not in seen:
            seen.add(key)
            kept.append([discriminator, pair_value])
    return kept, withheld
