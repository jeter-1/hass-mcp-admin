"""The ha-mcp 9.2.0 catalog the YAML reader is bound to, for offline tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def yaml_catalog(version: str = "9.2.0") -> list:
    """The exact filesystem-on tools/list the 9.2.0 YAML reader binds.

    The path and digest come from ``upstream_yaml_reader._CAPTURES``; the
    stock 9.2.0 catalog (``ha_mcp_captures.capture``) omits the YAML tool.
    """

    from ha_mcp_engineering.providers import upstream_yaml_reader as y

    _commit, resource, digest = y._CAPTURES[version]
    raw = (ROOT / resource).read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise AssertionError(f"capture hash drift: {resource}")
    return json.loads(raw)["tools"]
