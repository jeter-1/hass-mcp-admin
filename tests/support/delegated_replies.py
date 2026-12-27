"""The shipped read gateway's 9.2.0 replies, read from a fixture (HAMCP-652).

Written by ``record_hamcp652_delegated_replies.py`` from v2.4.2-beta.25.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "hamcp652" / "delegated_replies_beta25.json"


def call_key(name, arguments, upstream) -> str:
    """One delegated call: the tool, its arguments and the synthetic upstream answer."""
    if upstream is not None and not isinstance(upstream, dict):
        upstream = upstream.model_dump(mode="json")
    text = json.dumps([name, arguments, upstream], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def delegated_reply(name, arguments, upstream=None) -> dict:
    """The reply the shipped gateway gave to this exact call."""
    return deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8"))["replies"]
                    [call_key(name, arguments, upstream)]["reply"])


def delegated_properties(name) -> dict:
    """The public input properties the shipped gateway published for the tool."""
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["inputs"][name]
