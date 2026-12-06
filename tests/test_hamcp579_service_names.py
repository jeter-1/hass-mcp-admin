"""HAMCP-579: service names are checked against the Core service list.

The extracted service names live in a side field of the dependency snapshot.
The field is outside ``snapshot_fingerprint``: the fingerprint, the prepared
integrity snapshot hashes and the helper-dependency approval binding are the
values a stored approval is checked against, so adding a check must not move
them for a home whose configuration did not change.

``tests/fixtures/hamcp579/index_identity_golden.json`` was written by the code
at the commit it names, before this change, with
``python tests/test_hamcp579_service_names.py --generate``. It must not be
edited by hand.

Every value is synthetic. No live dependency is used.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from tests.hamcp212_fixtures import script  # noqa: E402
from tests.test_hamcp482_integrity_scripts_templates import Harness, home, sequence, ui_scripts  # noqa: E402


GOLDEN = ROOT / "tests" / "fixtures" / "hamcp579" / "index_identity_golden.json"
MISSING_SERVICE = "synthetic_domain_579.synthetic_missing_service"
MISSING_DEVICE = "synthetic_device_579"
# The six finding types the tip (79574858) reports. A query naming exactly
# these is validated to the same list the tip's default query was.
TIP_FINDING_TYPES = [
    "missing_entity_reference",
    "disabled_entity_reference",
    "registry_only_entity_reference",
    "unavailable_entity_reference",
    "orphan_registry_candidate",
    "unresolved_dynamic_reference",
]


def identity_scripts():
    """The shipped scripts plus one that calls a service and names a device."""

    return [*ui_scripts(), script("synthetic_identity_579", sequence(
        {"action": MISSING_SERVICE},
        {"action": "light.turn_on", "target": {"device_id": MISSING_DEVICE}},
    ))]


async def prepared(harness, **query) -> dict:
    """Run one first-page query; return its first page and prepared snapshot."""

    before = set(harness.service.pagination_snapshots._values)
    reply = await harness.integrity(limit=1, **query)
    added = [
        value for key, value in harness.service.pagination_snapshots._values.items()
        if key not in before
    ]
    assert len(added) == 1, "the first page must have stored one prepared snapshot"
    stored = added[0]
    return {
        "query_fingerprint": stored.query_fingerprint,
        "evidence_fingerprint": stored.evidence_fingerprint,
        "index_fingerprint": stored.index_fingerprint,
        "diagnostic_fingerprint": stored.diagnostic_fingerprint,
        "first_page_finding_ids": [item["finding_id"] for item in reply.data["findings"]],
    }


async def capture(harness: "Harness") -> dict:
    """The identity values a stored approval or cursor is checked against."""

    from ha_mcp_engineering.governance.helper_dependency import (
        build_helper_dependency_risk_binding,
    )
    from ha_mcp_engineering.governance.normalize import stable_hash

    await harness.setup_home(home(scripts=identity_scripts()))
    snapshot = harness.index.snapshot
    targets = sorted({item.target_entity_id for item in snapshot.findings})[:3]
    bindings = {
        entity_id: stable_hash(build_helper_dependency_risk_binding(
            snapshot, entity_id=entity_id, index_metadata={}
        ))
        for entity_id in targets
    }
    return {
        "snapshot_fingerprint": snapshot.fingerprint,
        "snapshot_generation": snapshot.generation,
        "finding_count": len(snapshot.findings),
        "helper_dependency_binding_hashes": bindings,
        # A query that names the tip's six types: every identity of its
        # prepared snapshot and its first page must be unchanged.
        "tip_types_query": await prepared(harness, finding_types=TIP_FINDING_TYPES),
        # The default query: at the tip it names exactly those six types.
        "default_query": await prepared(harness),
    }


class IdentityUnchangedTests(unittest.IsolatedAsyncioTestCase):
    """The side field must not move any value a stored approval is bound to."""

    async def asyncSetUp(self):
        self.harness = Harness()
        await self.harness.asyncSetUp()
        self.addAsyncCleanup(self.harness.asyncTearDown)

    async def test_identity_values_equal_those_written_by_the_tip_code(self):
        golden = json.loads(GOLDEN.read_text())
        self.assertRegex(golden["provenance"]["source_commit"], r"^[0-9a-f]{40}$")
        now = await capture(self.harness)
        expected = dict(golden["values"])
        default, default_now = expected.pop("default_query"), now.pop("default_query")
        self.assertEqual(expected, now)
        # The default query names every finding type, and a new type changes
        # that list, so only its query fingerprint may differ from the tip's;
        # every identity of the evidence it was built from is unchanged.
        self.assertNotEqual(default.pop("query_fingerprint"), default_now.pop("query_fingerprint"))
        default.pop("first_page_finding_ids")
        default_now.pop("first_page_finding_ids")
        self.assertEqual(default, default_now)


if __name__ == "__main__" and "--generate" in sys.argv:
    import subprocess

    harness = Harness()
    asyncio.run(harness.asyncSetUp())
    try:
        values = asyncio.run(capture(harness))
    finally:
        asyncio.run(harness.asyncTearDown())
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN.write_text(json.dumps({
        "provenance": {
            "generated_by": "python tests/test_hamcp579_service_names.py --generate",
            "note": "Written by the shipped dependency and integrity code before HAMCP-579 service names; do not edit by hand.",
            "source_commit": commit,
        },
        "values": values,
    }, indent=2, sort_keys=True) + "\n")
    print(f"wrote {GOLDEN} from {commit}")
    raise SystemExit(0)
