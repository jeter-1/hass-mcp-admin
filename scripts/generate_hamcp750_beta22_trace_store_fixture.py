#!/usr/bin/env python3
"""Generate the HAMCP-750 trace-watch filter downgrade fixture (release 2.18.0, C1a, design G20).

Three trace snapshot stores, each copied verbatim from the code that wrote it:

* ``beta22_default``: written by the exact shipped 2.4.2-beta.22 build
  through that revision's own HAMCP-225 and HAMCP-431 test harness. One
  watch sets include_condition_failures, so the sidecar slot is v2; no
  watch has a path_filter (beta.22 has none);
* ``current_filtered``: the same scenario on the current code, with
  path_filter on two watches (one with filter_failures), so the newest
  sidecar slot is v3;
* ``current_cleared``: ``current_filtered`` after replacing adds clear both
  filters, so the newest slot is v2 and the other is still v3.

Snapshot and watch IDs come from ``secrets.token_hex`` and the request ID
from ``uuid.uuid4``; the writer replaces both with counters, so the scenario
writes the same bytes on every run.
The generator refuses unless the current code writes the default scenario
byte for byte as beta.22 wrote it.

It then records verdicts of the exact shipped store and service code on the
two current stores, which define the G20 downgrade boundary: beta.22 resets
the sidecar (priority, renewal, lapsed records, condition flags and filters
are lost) and keeps every watch and snapshot of the v1 index readable.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import itertools
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
from typing import Any
from unittest.mock import patch
import uuid


SOURCE_TAG = "v2.4.2-beta.22"
SOURCE_VERSION = "2.4.2-beta.22"
SOURCE_COMMIT = "01da738d127561222e3d710e6950260cdf24181c"
FIXTURE_DIR = "hamcp750_beta22_trace_store"
PROVENANCE_NAME = "hamcp750_beta22_trace_store_provenance.json"
NAMESPACE = "trace-snapshots-v1"
STORES = ("beta22_default", "current_filtered", "current_cleared")
ERROR_TEXT = "zz synthetic error"
REPOSITORY = Path(__file__).resolve().parents[1]
MODULES = (
    "tests.test_hamcp225_trace_snapshots",
    "tests.test_hamcp431_trace_watch_session",
    "ha_mcp_engineering.trace_snapshots.contracts",
    "ha_mcp_engineering.trace_snapshots.service",
    "ha_mcp_engineering.trace_snapshots.store",
)
# Synthetic filters: a1 (the only automation the fake Core serves) matches
# every run it reaches, failures included, so the captures are the same as
# in the default scenario; a2's filter is stored only.
FILTERS = {"a1": {"path_filter": ["action/0"], "filter_failures": True},
           "a2": {"path_filter": ["trigger"]}}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _source_commit(source_root: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"], text=True).strip()


def store_files(root: Path) -> dict[str, bytes]:
    """Every file of a namespace copy, by relative path."""

    return {str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*")) if path.is_file()}


@contextlib.contextmanager
def deterministic_ids():
    """``secrets.token_hex`` and ``uuid.uuid4`` as counters, so IDs and the bytes holding them repeat."""

    hexes, uuids = itertools.count(1), itertools.count(1)
    with patch.object(secrets, "token_hex", lambda n=16: f"{next(hexes):0{2 * n}x}"), \
            patch.object(uuid, "uuid4", lambda: uuid.UUID(int=next(uuids), version=4)):
        yield


async def write_scenario(skip_harness: Any, destination: Path, variant: str) -> None:
    """Write one scenario's namespace to ``destination`` (``default``, ``filtered`` or ``cleared``).

    ``default`` runs on beta.22 and on the current code; the other two only
    on the current code. Every value is synthetic.
    """

    with deterministic_ids():
        await _write(skip_harness, destination, variant)


async def _write(skip_harness: Any, destination: Path, variant: str) -> None:
    filtered = variant != "default"
    case = skip_harness.SkipCase()
    await case.asyncSetUp()
    try:
        core, service = case.core, case.service
        core.add("m1", minute=1)
        core.add("m2", "error", minute=2, error=ERROR_TEXT)
        value, _ = await service.capture(automation_id="a1", note="zz synthetic fixture")
        if [run["outcome"] for run in value["runs"]] != ["captured", "captured"]:
            raise SystemExit("the writer did not store the manual capture")
        await service.watch(action="add", automation_id="a1", mode="failures",
                            duration_hours=24, **(FILTERS["a1"] if filtered else {}))
        await service.watch(action="add", automation_id="a2", mode="executed",
                            duration_hours=48, include_condition_failures=True,
                            **(FILTERS["a2"] if filtered else {}))
        await service.watch(action="add", automation_id="a3", mode="failures",
                            duration_hours=24, priority="high")
        await service.watch(action="add", automation_id="a4", mode="failures",
                            duration_hours=1)
        await case.poll()
        core.add("w1", "error", minute=3, error=ERROR_TEXT)
        core.add("w2", minute=4)
        core.add("w3", "failed_conditions", minute=5)
        for _ in range(3):
            await case.poll()
        core.add("w4", "failed_conditions", minute=6)
        await case.poll()
        await service.watch(action="renew", automation_id="a1", duration_hours=72)
        # a4 lapses (expired), so the sidecar holds a lapsed record.
        case.clock.now += 2 * 3600
        if variant == "cleared":
            await service.watch(action="add", automation_id="a1", mode="failures",
                                duration_hours=72)
            await service.watch(action="add", automation_id="a2", mode="executed",
                                duration_hours=48, include_condition_failures=True)
        await service.list()
        if any(sent["type"] not in ("trace/list", "trace/get") for sent in core.sent):
            raise SystemExit("the writer sent a non-trace command")
        shutil.copytree(case.root / NAMESPACE, destination / NAMESPACE)
    finally:
        await case.asyncTearDown()
        case.doCleanups()


def _import_from(root: Path) -> dict[str, Any]:
    os.chdir(root)
    sys.path[:0] = [str(root), str(root / "hass_mcp_engineering_beta")]
    import importlib  # noqa: PLC0415

    loaded = {name: importlib.import_module(name) for name in MODULES}
    for name, module in loaded.items():
        if not Path(module.__file__).resolve().is_relative_to(root):
            raise SystemExit(f"{name} was not imported from {root}")
    return loaded


def _phase_write(root: Path, output: Path, variant: str) -> None:
    modules = _import_from(root)
    asyncio.run(write_scenario(modules["tests.test_hamcp431_trace_watch_session"], output, variant))


async def _shipped_reading(harness: Any, store_module: Any, store: Path) -> dict[str, Any]:
    """What the shipped beta.22 store and service make of one store."""

    case = harness.ServiceCase()
    await case.asyncSetUp()
    try:
        shutil.copytree(store / NAMESPACE, case.root / NAMESPACE)
        v1 = json.loads((case.root / NAMESPACE / "index.json").read_text(encoding="utf-8"))
        reader = store_module.TraceSnapshotStore(case.root)
        loaded = reader.load_index()
        lifecycle = loaded["lifecycle"]
        listed, _ = await case.service.list()
        readable = []
        for entry in v1["snapshots"]:
            page, _ = await case.service.get(snapshot_id=entry["snapshot_id"])
            readable.append(page["snapshot"]["snapshot_id"] == entry["snapshot_id"])
        watches, _ = await case.service.watch(action="list")
        return {
            "lifecycle_reset": reader.lifecycle_reset,
            "watch_ids_kept": [w["watch_id"] for w in loaded["watches"]]
            == [w["watch_id"] for w in v1["watches"]],
            "watch_meta_after_load": lifecycle["watch_meta"],
            "lapsed_after_load": lifecycle["lapsed"],
            "priorities_after_load": {w["automation_id"]: w["priority"]
                                      for w in watches["watches"]},
            "condition_flags_after_load": {w["automation_id"]: w["include_condition_failures"]
                                           for w in watches["watches"]},
            "filter_fields_in_rows": sorted({key for w in watches["watches"] for key in w
                                             if key in ("path_filter", "filter_failures")}),
            "listed_snapshot_ids_equal_v1_index": sorted(e["snapshot_id"] for e in listed["snapshots"])
            == sorted(e["snapshot_id"] for e in v1["snapshots"]),
            "every_v1_snapshot_readable": all(readable) and len(readable) == len(v1["snapshots"]),
            "condition_blocked_snapshots_readable": sum(
                ok for ok, e in zip(readable, v1["snapshots"])
                if e["script_execution"] == "failed_conditions"),
        }
    finally:
        await case.asyncTearDown()
        case.doCleanups()


def _phase_verdict(root: Path, fixtures: Path) -> None:
    modules = _import_from(root)
    harness = modules["tests.test_hamcp225_trace_snapshots"]
    store_module = modules["ha_mcp_engineering.trace_snapshots.store"]
    verdicts = {name: asyncio.run(_shipped_reading(harness, store_module, fixtures / name))
                for name in STORES}
    print(json.dumps(verdicts, sort_keys=True))


def _run_phase(root: Path, *arguments: str) -> str:
    return subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--phase", *arguments, "--root", str(root)],
        check=True, capture_output=True, text=True, cwd=root).stdout


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", nargs="*")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--generated-at")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.phase:
        kind, *rest = args.phase
        if kind == "write":
            _phase_write(args.root.resolve(), Path(rest[0]), rest[1])
        elif kind == "verdict":
            _phase_verdict(args.root.resolve(), Path(rest[0]))
        else:
            raise SystemExit("unknown phase")
        return 0

    source_root = args.source_root.resolve()
    output_dir = args.output_dir.resolve()
    if _source_commit(source_root) != SOURCE_COMMIT:
        raise SystemExit("source root is not the exact shipped 2.4.2-beta.22 build")
    if source_root == REPOSITORY or source_root.is_relative_to(REPOSITORY):
        raise SystemExit("the shipped source must be a clone outside this checkout")
    target = output_dir / FIXTURE_DIR
    if target.exists():
        raise SystemExit(f"refusing to overwrite {target}")

    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as scratch:
        scratch_root = Path(scratch)
        written = {}
        for name, root, variant in (("beta22_default", source_root, "default"),
                                    ("current_default", REPOSITORY, "default"),
                                    ("current_filtered", REPOSITORY, "filtered"),
                                    ("current_cleared", REPOSITORY, "cleared")):
            _run_phase(root, "write", str(scratch_root / name), variant)
            written[name] = store_files(scratch_root / name)
        if written["current_default"] != written["beta22_default"]:
            differing = sorted(set(written["current_default"]) ^ set(written["beta22_default"])
                               | {k for k in written["current_default"]
                                  if written["beta22_default"].get(k) != written["current_default"][k]})
            raise SystemExit(f"the current default store differs from beta.22: {differing}")
        target.mkdir(parents=True)
        for name in STORES:
            shutil.copytree(scratch_root / name, target / name)
    verdicts = json.loads(_run_phase(source_root, "verdict", str(target)))

    package = source_root / "hass_mcp_engineering_beta/ha_mcp_engineering/trace_snapshots"
    provenance = {
        "schema_version": 1,
        "compatibility_model": "hamcp750-beta22-trace-store-v1",
        "generated_at": args.generated_at,
        "generator": "scripts/generate_hamcp750_beta22_trace_store_fixture.py",
        "generator_command": (
            "python scripts/generate_hamcp750_beta22_trace_store_fixture.py "
            "--source-root <exact-beta.22-clone-outside-this-checkout> --output-dir tests/fixtures "
            f"--generated-at {args.generated_at}"
        ),
        "generator_sha256": _sha256(Path(__file__).resolve()),
        "source": {
            "version": SOURCE_VERSION,
            "tag": SOURCE_TAG,
            "commit": SOURCE_COMMIT,
            "writer": (
                "write_scenario('default') through tests.test_hamcp431_trace_watch_session."
                "SkipCase on the exact source revision, secrets.token_hex replaced by a counter"
            ),
            "contracts_source_sha256": _sha256(package / "contracts.py"),
            "service_source_sha256": _sha256(package / "service.py"),
            "store_source_sha256": _sha256(package / "store.py"),
        },
        "current_writer": (
            "write_scenario('filtered') and write_scenario('cleared') on the generator's own "
            "checkout; the test module writes them again and compares every byte"
        ),
        "files": {f"{name}/{path}": _sha256(target / name / path)
                  for name in STORES for path in store_files(target / name)},
        "verdicts": verdicts,
        "boundary": (
            "Bytes are copied verbatim from their writers and must not be edited.  With no "
            "watch holding a path_filter the current code writes the beta.22 bytes exactly, "
            "v2 sidecar slot included.  A store holding a v3 sidecar slot, even a stale one "
            "after every filter was cleared, makes the shipped beta.22 reader reset the "
            "sidecar: watch priority, renewal, lapsed records, condition flags and filters are "
            "lost, while every watch and snapshot of the v1 index, condition-blocked snapshots "
            "included, stays listed and readable."
        ),
    }
    (output_dir / PROVENANCE_NAME).write_text(
        json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(verdicts, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
