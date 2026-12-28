"""Committed ha-mcp catalog captures (HAMCP-437).

``capture`` takes an explicit version: callers name the catalog they read.
Nothing here contacts an endpoint.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "docs/evidence/upstream-read-compatibility"


def capture(version: str) -> dict:
    """The committed catalog capture of ``version`` in reviewed runtime order."""

    data = json.loads((EVIDENCE / f"ha-mcp-{version}.json").read_text())
    review = json.loads((EVIDENCE / f"ha-mcp-{version}-contract-review.json").read_text())
    by = {t["name"]: t for t in data["tools"]}
    data["tools"] = [by[n] for n in review["runtime_catalog"]["runtime_tool_order"]]
    return data
