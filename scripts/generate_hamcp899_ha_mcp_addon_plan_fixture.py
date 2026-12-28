#!/usr/bin/env python3
"""Generate the stored restart plan of the ha-mcp add-on, by shipped code.

HAMCP-899 (2.21.0 H4) removes the last rules for a restart plan of the class
``upstream_ha_mcp_addon``. ``v2.4.2-beta.25`` is the last version that wrote one.
The plan is made and externally approved by the exact shipped service, gateway
and plan store on synthetic data, and never applied. Its bytes are copied
verbatim, without the empty lock files. Nothing is reconstructed or edited.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any


TAG = "v2.4.2-beta.25"
COMMIT = "5cbc80f9f23b69f0ef5c030bad16e6878cf4088c"
FIXTURE_DIR = "hamcp899_ha_mcp_addon_plan"
SCRIPT = "scripts/generate_hamcp899_ha_mcp_addon_plan_fixture.py"
SOURCES = (
    "tests.test_hamcp809_addon_lifecycle",
    "tests.test_hamcp809_addon_restart_service",
    "ha_mcp_engineering.f3_runtime.runtime",
    "ha_mcp_engineering.governance.operational_lifecycle",
    "ha_mcp_engineering.governance.service",
    "ha_mcp_engineering.governance.storage",
)


# What application.py of this version adds to the runtime state while ha-mcp is
# admitted; the synthetic state of its own test fixtures leaves these four out.
ADMITTED = {
    "upstream_version": "9.2.0",
    "upstream_protocol": "2025-03-26",
    "upstream_catalog_fingerprint": "f" * 64,
    "upstream_admission_status": "admitted_exact",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def _record(service_tests: Any, lifecycle_tests: Any, target: Path) -> dict:
    class Writer(service_tests.F3NativeAddonRestartTests):
        async def runTest(self) -> None:  # noqa: N802 - unittest name
            """The writer uses only the fixture around it."""

    case = Writer()
    await case.asyncSetUp()
    try:
        slug = lifecycle_tests.UPSTREAM_SLUG
        case.supervisor.addons[slug] = lifecycle_tests.info(slug)
        service = await case.started(
            lifecycle_tests.gateway(
                case.supervisor,
                legacy=case.legacy,
                runtime={**lifecycle_tests.RUNTIME, **ADMITTED},
            )
        )
        created = await service.create_addon_restart_plan(addon_slug=slug)
        plan = await case.grant(service, created)
        shutil.copytree(
            Path(case.temp.name) / "plans",
            target / "plans",
            ignore=shutil.ignore_patterns(".*.lock"),
        )
        stored = case.repository.get(plan["plan_id"])
        if case.supervisor.requests or any(
            name == "restart_addon" for name, _slug in case.legacy.calls
        ):
            raise SystemExit("the writer contacted a provider")
        return {
            "plan_id": plan["plan_id"],
            "plan_hash": plan["plan_hash"],
            "provider": stored.operational.provider,
            "target_class": stored.operational.baseline["target_class"],
            "clock": service.now().isoformat(),
        }
    finally:
        await case.asyncTearDown()
        case.doCleanups()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--generated-at", required=True)
    args = parser.parse_args()
    source_root = args.source_root.resolve()
    target = args.output_dir.resolve() / FIXTURE_DIR
    head = subprocess.check_output(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"], text=True
    ).strip()
    changed = subprocess.check_output(
        ["git", "-C", str(source_root), "status", "--porcelain"], text=True
    )
    if head != COMMIT or changed:
        raise SystemExit(f"source root is not exact shipped {TAG}")
    if target.exists():
        raise SystemExit(f"refusing to overwrite {target}")

    os.chdir(source_root)
    sys.path[:0] = [str(source_root), str(source_root / "hass_mcp_engineering_beta")]
    from tests import test_hamcp809_addon_lifecycle as lifecycle_tests  # noqa: PLC0415
    from tests import (  # noqa: PLC0415
        test_hamcp809_addon_restart_service as service_tests,
    )

    hashes = {}
    for name in SOURCES:
        imported = Path(sys.modules[name].__file__).resolve()
        if not imported.is_relative_to(source_root):
            raise SystemExit(f"{name} was not imported from the source root")
        hashes[str(imported.relative_to(source_root))] = _sha256(imported)
    record = asyncio.run(_record(service_tests, lifecycle_tests, target))
    if record["target_class"] != "upstream_ha_mcp_addon":
        raise SystemExit(f"unexpected target class {record['target_class']}")
    provenance = {
        "schema_version": 1,
        "compatibility_model": "hamcp899-stored-ha-mcp-addon-plan-v1",
        "generated_at": args.generated_at,
        "generator": SCRIPT,
        "generator_command": (
            f"python {SCRIPT} --source-root <exact-{TAG}-clone> "
            f"--output-dir tests/fixtures --generated-at {args.generated_at}"
        ),
        "generator_sha256": _sha256(Path(__file__).resolve()),
        "source": {
            "commit": COMMIT,
            "tag": TAG,
            "writer": (
                "the shipped add-on restart service fixtures on the exact source "
                "revision (plan creation and external approval, never applied)"
            ),
            "source_sha256": hashes,
        },
        "record": record,
        "files": {
            path.relative_to(target).as_posix(): _sha256(path)
            for path in sorted(target.rglob("*"))
            if path.is_file()
        },
        "boundary": (
            "Hash-bearing bytes are copied verbatim from the exact "
            f"{TAG} writers and must not be edited."
        ),
    }
    (target / "provenance.json").write_text(
        json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(record, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
