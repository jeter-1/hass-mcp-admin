"""The committed capture of a reviewed ha-mcp release, in its runtime order.

The compatibility registry still describes these releases (HAMCP-899 removes
it). Nothing here opens a session.
"""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

CAPTURES = Path(__file__).resolve().parents[2] / "docs/evidence/upstream-read-compatibility"


def reviewed_tools(version: str = "9.2.0") -> list[dict]:
    raw = json.loads((CAPTURES / f"ha-mcp-{version}.json").read_text(encoding="utf-8"))
    review = json.loads(
        (CAPTURES / f"ha-mcp-{version}-contract-review.json").read_text(encoding="utf-8"))
    by_name = {tool["name"]: tool for tool in raw["tools"]}
    return [deepcopy(by_name[name])
            for name in review["runtime_catalog"]["runtime_tool_order"]]


def reviewed_catalog(version: str = "9.2.0", *, tools=None) -> SimpleNamespace:
    """What a peer of this release answered, or the same peer with ``tools``."""
    return SimpleNamespace(
        protocol_version="2025-03-26", server_name="ha-mcp", server_version=version,
        tools=tuple(reviewed_tools(version) if tools is None else tools))
