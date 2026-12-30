"""HAMCP-738 D0: the maximum event-loop block per path (Evidence tier only).

A 10 ms sampler runs beside each path on the house-scale fixture
(``tests.load_fixture``) and records the longest gap between its wakeups. That
gap, less the sampling interval, is the longest time the path held the event
loop. The result for every path is printed and written to
``.artifacts/hamcp738-loop-block.json``, with the call's store-counter deltas on
the full house (the CI count pins use the smaller ``CI_HOUSE``). The wall-clock
budgets are left in force here, so these counts are what this host read, not
pins.

Wall clock depends on the host, so this never runs in CI or in the unit suite:
it is skipped unless ``HAMCP738_LOOP_BLOCK_PROBE=1``, which only the Evidence
tier of ``scripts/check.ps1`` sets, in its own step after the unit suite (also
under ``-ReuseCiRun``). The report records that step's
``HAMCP738_LOOP_BLOCK_PROBE_NONCE`` and the checked-out head, and Evidence
fails unless both match, so a skipped probe cannot pass the gate. Evidence runs
on the final release head, so this is a release gate. A path bounded in
``tests.test_hamcp738_load_counts.BOUNDS`` fails it on the full house when it:

- blocks the loop for more than the 1,000 ms hard bound (the target is 250 ms;
  over-target paths are reported); or
- reads more than its ``PAGE_LIMIT + k`` records, or scans a whole history.

HAMCP-805 (E3) adds two paths on a house-scale synthetic dependency model
(``tests.hamcp805_dependency_house``): ``index_build`` and
``configuration_integrity_analysis``. They read no plan or task store, so
their count bound always holds and the hard bound is their gate. HAMCP-818
adds ``incident_inventories`` and ``handoff_state_inventory`` on the same
model, with the same bounds.

Each screen in ``SCREEN_PATHS`` (the sanitizer on long opener runs, HAMCP-784c)
is measured too, apart from the house, and fails the gate the same way when it
blocks the loop for more than the hard bound or is not measured. It has no
counts. The unit suite pins the marker detector's mechanism instead of timing
it (``tests.test_hamcp191_shared_sanitizer``); this keeps the timing of the
whole screen, every sanitizer pattern included, out of the unit suite.

HAMCP-785 adds ``yaml_collection`` and ``yaml_collection_file_bound``: the
dependency YAML collection on synthetic packages, with the same bounds.

HAMCP-959 adds ``own restart apply`` and ``Home Assistant restart apply``, with
the product's own runtime values over the house's store. They read the whole
plan history on the loop before.

The startup block includes the house's readiness passes; the report records how
many it took and how long the first one ran (HAMCP-835).

The block and counts of paths still pinned there are reported only; a D PR
takes on both bounds for a path when it moves the path into ``BOUNDS``. A
pinned path in ``WATCHED_PINS`` also reports whether its full-house counts
differ from its ``CI_HOUSE`` pin (``differs_from_ci_pin``); that never fails
the probe, and a difference goes back to the architect.

``probe_failures`` is that decision. The probe asserts it, and the Evidence
verify step runs it again on the written report (``python -m
tests.test_hamcp738_loop_block_probe --verify-report <report>``), so the gate
and the unit tests of the decision run the same code. ``measure_paths`` is the
measurement; the unit suite runs it on ``CI_HOUSE``
(``tests.test_hamcp738_load_counts.ProbeMeasuresThePinsTests``), where its
counts must equal the pins. The house it measures is never listed first: the
size check counts the template's record files on disk.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.load_fixture import (  # noqa: E402
    HOUSE,
    HouseTemplate,
    release_shared_house_template,
    shared_house_template,
)
from tests.test_hamcp738_load_counts import (  # noqa: E402
    BOUNDS,
    DEPENDENCY_PATHS,
    MEASURED,
    PAGE_BUDGET,
    PAGE_LIMIT,
    PINS,
    READ_SEQUENCE,
    WATCHED_PINS,
    _client,
    _first_task_plan,
    _list_tasks,
    _projection_rebuild_job,
    bound_violations,
    restart_applies,
    startup_deltas,
)
from ha_mcp_engineering import sanitization  # noqa: E402


ENABLED = os.environ.get("HAMCP738_LOOP_BLOCK_PROBE") == "1"
SAMPLE_SECONDS = 0.010
HARD_BOUND_MS = 1_000
TARGET_MS = 250
# HAMCP-785: the HAMCP-749 package volumes. 250 is read completely; 999 package
# files plus configuration.yaml is the reader's file bound.
YAML_PACKAGES = {"yaml_collection": 250, "yaml_collection_file_bound": 999}
REPORT = ROOT / ".artifacts" / "hamcp738-loop-block.json"
# HAMCP-784c: the long opener runs the HAMCP-191 linear-detector test used to
# time in the unit suite. Always hard bounded.
SCREEN_PATHS = {
    "sanitize opener run [ x65536": "[" * 65_536 + "x",
    "sanitize opener run ([{< x16384": "([{<" * 16_384 + "redact",
    "sanitize opener run [_ x32768": "[_" * 32_768,
}
JOB_STEP = next(name for name, step in READ_SEQUENCE if step is _projection_rebuild_job)


async def max_block_ms(work) -> float:
    """Run ``work()`` beside a sampler; return the longest block in ms."""

    longest = 0.0
    done = asyncio.Event()

    async def sampler() -> None:
        nonlocal longest
        last = time.perf_counter()
        while not done.is_set():
            await asyncio.sleep(SAMPLE_SECONDS)
            now = time.perf_counter()
            longest = max(longest, now - last - SAMPLE_SECONDS)
            last = now

    task = asyncio.create_task(sampler())
    await asyncio.sleep(0)
    try:
        await work()
    finally:
        # One more wakeup measures a block that ends the work.
        await asyncio.sleep(SAMPLE_SECONDS)
        done.set()
        await task
    return round(longest * 1000, 1)


def template_composition(template: HouseTemplate) -> tuple[int, int]:
    """(plans, tasks) in a built template, counted on disk.

    The measured copy is never listed before its paths are measured: a full
    ``list()`` rebuilds the navigation index, and the next ``list_plans``
    would then rebuild the projection index inside the cold measurement.
    """

    plans = template.root / "plans"
    return (
        len(list(plans.glob("*.json"))),
        len(list((plans / "execution-tasks-v1").glob("*.json"))),
    )


async def measure_paths(
    template: HouseTemplate, destination: Path,
    startup_passes: dict[str, float] | None = None,
) -> tuple[dict[str, float], dict[str, dict[str, int]]]:
    """Every path ``MEASURED`` in the count module, on a copy of ``template``.

    Returns each path's longest loop block in ms and its store-counter delta.
    The startup block is one measurement; its two count steps share it. So is
    the call that starts the projection rebuild job and the job itself: the
    loop runs the job right after the call, so they share one block, and the
    counts split where the call returns.
    """

    blocks: dict[str, float] = {}
    counts: dict[str, dict[str, int]] = {}
    house = None

    async def startup() -> None:
        nonlocal house
        house = await template.open_copy(destination)

    startup_block = await max_block_ms(startup)
    if startup_passes is not None:
        startup_passes["passes"] = house.startup_passes
        startup_passes["first_pass_ms"] = house.startup_first_pass_ms
    for name, delta in startup_deltas(house).items():
        blocks[name] = startup_block
        counts[name] = delta
    client = _client(house.service)

    def delta(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
        return {key: after[key] - before[key] for key in before if after[key] != before[key]}

    async def measure(name: str, work, job: str = "") -> None:
        marks = [house.counters()]

        async def counted() -> None:
            await work()
            # Before any yield, so a job the call started is not counted here.
            marks.append(house.counters())
            if job:
                await _projection_rebuild_job(house, client)
                marks.append(house.counters())
            elif house.service.projection_rebuild_job() is not None:
                raise AssertionError(f"{name} started a projection rebuild job")

        blocks[name] = await max_block_ms(counted)
        counts[name] = delta(marks[0], marks[1])
        if job:
            blocks[job] = blocks[name]
            counts[job] = delta(marks[1], marks[2])

    cleanups: list[Callable[[], None]] = []
    try:
        names = [name for name, _ in READ_SEQUENCE]
        for index, (name, step) in enumerate(READ_SEQUENCE):
            if step is _projection_rebuild_job:
                continue  # measured with the call that starts it
            starts = names[index + 1 : index + 2] == [JOB_STEP]
            await measure(
                name, lambda step=step: step(house, client), JOB_STEP if starts else ""
            )
        plan_id = await _first_task_plan(house)
        await measure(
            "list_execution_tasks plan_id",
            lambda: _list_tasks(plan_id=plan_id)(house, client),
        )
        house.add("synthetic_auto_new")
        await measure("create plan", lambda: house.update_plan("synthetic_auto_new"))
        approved = house.service.list_plans(
            "approved", 1, page_budget_chars=PAGE_BUDGET
        )["plans"][0]
        house.tick()
        await measure(
            "apply (new task save)",
            lambda: house.apply(
                {"plan_id": approved["plan_id"], "plan_hash": approved["plan_hash"]}
            ),
        )
        for index in range(2):
            house.tick(30)
            await measure(f"30 s pass {index + 1}", lambda: house.recovery_pass("periodic"))
        async for name, apply in restart_applies(house):
            await measure(name, apply)
        integrity = {**dependency_paths(), **yaml_paths(cleanups)}
        for name in DEPENDENCY_PATHS:
            await measure(name, integrity[name])
    finally:
        await house.service.aclose_projection_rebuild()
        await client.aclose()
        house.close()
        for cleanup in cleanups:
            cleanup()
    return blocks, counts


def dependency_paths() -> dict[str, Any]:
    """HAMCP-805 (E3): the dependency paths on the house-scale model.

    ``index_build`` is a cold build (``index.get(refresh=True)``);
    ``configuration_integrity_analysis`` is the warm read that follows it,
    with every source type, as the tool's default call makes it. Both run
    the real provider, index and service against the synthetic model; the
    model's own copies of each response are inside the measured block, so
    the block is an upper bound for the provider's share.
    """

    from tests.hamcp209_fixtures import SyntheticRest, SyntheticWebSocket
    from tests.hamcp805_dependency_house import DependencyHouse

    from ha_mcp_engineering.dependency.index import DependencyIndex
    from ha_mcp_engineering.dependency.provider import DirectHaDependencyProvider
    from ha_mcp_engineering.handoff.provider import EngineeringHandoffProvider
    from ha_mcp_engineering.incident.provider import DirectHaIncidentProvider
    from ha_mcp_engineering.integrity.provider import DirectHaIntegrityProvider
    from ha_mcp_engineering.integrity.service import (
        ConfigurationIntegrityAnalysisService,
    )

    secret = "synthetic-hamcp805-probe-secret"
    model = DependencyHouse()
    rest, websocket = SyntheticRest(model), SyntheticWebSocket(model)
    index = DependencyIndex(DirectHaDependencyProvider(rest, websocket, secret=secret))
    service = ConfigurationIntegrityAnalysisService(
        DirectHaIntegrityProvider(index, rest, websocket, secret=secret, ha_token=secret)
    )

    async def build() -> None:
        await index.get(refresh=True)

    async def analyze() -> None:
        result = await service.analyze()
        # PR783-R1-06: a failed inventory read becomes a coverage row, not an
        # error, so without this check the probe could time a fast failed path.
        rows = {row["source_type"]: row for row in result.data["source_coverage_matrix"]}
        for name in ("current_states", "entity_registry"):
            row = rows.get(name) or {}
            if row.get("completeness") != "complete" or not row.get("items_examined"):
                raise AssertionError(f"the {name} inventory was not read: {row}")

    incident = DirectHaIncidentProvider(index, rest, websocket, None, secret=secret, ha_token=secret)
    handoff = EngineeringHandoffProvider(
        governance=None, incident=None, dependency_index=None, rest_client=rest,
        health=None, secret=secret, ha_token=secret,
    )

    async def incident_inventories() -> None:
        # HAMCP-818: both whole-house reads incident correlation makes.
        for name, read in (("states", incident._states), ("registry", incident._registry)):
            rows, coverage = await read()
            if coverage.completeness != "complete" or not rows:
                raise AssertionError(f"the incident {name} inventory was not read")

    async def handoff_state_inventory() -> None:
        # HAMCP-818: one model automation, resolved through the /states
        # inventory (its stored config has no entity_id), so a fast path that
        # skipped or emptied the inventory fails here (PR789-R1-03).
        configs, coverage = await handoff._automation_configs(["synthetic_a0000"])
        resolved = (configs.get("synthetic_a0000") or {}).get("entity_id")
        if coverage.completeness != "complete" or resolved != "automation.synthetic_a0000":
            raise AssertionError("the handoff state inventory was not read")

    return {
        "index_build": build,
        "configuration_integrity_analysis": analyze,
        "incident_inventories": incident_inventories,
        "handoff_state_inventory": handoff_state_inventory,
    }


async def measure_screens() -> dict[str, float]:
    """The longest loop block in ms of each screen in ``SCREEN_PATHS``."""

    blocks: dict[str, float] = {}
    for name, text in SCREEN_PATHS.items():
        async def screen(text: str = text) -> None:
            sanitization.marker_like_text(text)
            sanitization.sanitize_untrusted_data({"template": text}, max_string=None)

        blocks[name] = await max_block_ms(screen)
    return blocks


def yaml_paths(cleanups: list[Callable[[], None]]) -> dict[str, Any]:
    """HAMCP-785: ``collect_yaml_sources`` on synthetic packages.

    The reads and extraction run off the event loop; what is left on it is
    the two ``gateway_envelope`` calls, the findings sort and the row
    assembly. The mounts are written here, outside the measured blocks, and
    each is removed by the cleanup appended to ``cleanups``.
    """

    from tests.test_hamcp749_yaml_includes_labeled_keys import Mount, packages

    from ha_mcp_engineering.dependency import yaml_sources
    from ha_mcp_engineering.search import config_files

    def path(name: str, count: int):
        mount = Mount(packages(count))
        cleanups.append(mount.close)
        native = config_files.native_yaml_config_reader(
            purpose="dependency_index", bases=mount.bases
        )

        async def collect() -> None:
            sources = await yaml_sources.collect_yaml_sources(
                native, [], registry_complete=True, secret=""
            )
            # A collection that failed closed is fast and measures nothing.
            read = tuple(sources.profile.get(key)
                         for key in ("template_sources", "script_sources"))
            rows = (sources.template_coverage, sources.script_coverage)
            if (read != (count, count) or not sources.findings
                    or any(row.completeness == "unavailable" for row in rows)):
                raise AssertionError(f"{name} did not read {count} packages: {read}")
            if name == "yaml_collection" and (
                len(sources.findings) != 2 * count
                or any(row.completeness != "complete" for row in rows)
            ):
                raise AssertionError(f"{name} was not read completely")

        return collect

    return {name: path(name, count) for name, count in YAML_PACKAGES.items()}


def probe_failures(paths: dict[str, Any]) -> list[str]:
    """Why a probe result fails the gate; empty when it passes.

    ``paths`` maps a path name to its report row (``max_block_ms`` and
    ``counts``). Only a path in ``BOUNDS`` can fail, whatever the row claims:
    it fails when it blocked the loop for more than ``HARD_BOUND_MS``, when its
    counts break ``bound_violations``, or when it was not measured at all. A
    screen in ``SCREEN_PATHS`` fails on the hard bound or when not measured.
    """

    failures: list[str] = []
    for name in BOUNDS:
        row = paths.get(name)
        if row is None:
            failures.append(f"{name}: bounded path was not measured")
            continue
        block = row["max_block_ms"]
        if block > HARD_BOUND_MS:
            failures.append(
                f"{name}: blocked the loop {block} ms, hard bound {HARD_BOUND_MS} ms"
            )
        failures.extend(bound_violations(name, row["counts"]))
    for name in SCREEN_PATHS:
        row = paths.get(name)
        if row is None:
            failures.append(f"{name}: bounded screen was not measured")
            continue
        block = row["max_block_ms"]
        if block > HARD_BOUND_MS:
            failures.append(
                f"{name}: blocked the loop {block} ms, hard bound {HARD_BOUND_MS} ms"
            )
    return failures


def verify_report(path: Path) -> list[str]:
    """``probe_failures`` on a written report, failing closed if unreadable."""

    try:
        report = json.loads(Path(path).read_text(encoding="utf-8"))
        return probe_failures(report["paths"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return [f"the report cannot be checked: {type(error).__name__}: {error}"]


def write_report(
    rows: dict[str, dict[str, Any]], startup_passes: dict[str, float]
) -> None:
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(
        json.dumps(
            {
                "run_nonce": os.environ.get("HAMCP738_LOOP_BLOCK_PROBE_NONCE"),
                "head_sha": subprocess.run(
                    ["git", "rev-parse", "HEAD"],
                    cwd=ROOT,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip(),
                "hard_bound_ms": HARD_BOUND_MS,
                "target_ms": TARGET_MS,
                "sample_ms": SAMPLE_SECONDS * 1000,
                "plans": HOUSE.plans,
                "tasks": HOUSE.applies,
                "startup_passes": startup_passes,
                "paths": rows,
            },
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )


@unittest.skipUnless(ENABLED, "Evidence tier only (HAMCP738_LOOP_BLOCK_PROBE=1)")
class LoopBlockProbe(unittest.IsolatedAsyncioTestCase):
    template = None

    @classmethod
    def setUpClass(cls) -> None:
        logging.disable(logging.CRITICAL)
        cls.template = shared_house_template()

    @classmethod
    def tearDownClass(cls) -> None:
        release_shared_house_template(HOUSE)
        logging.disable(logging.NOTSET)

    async def test_max_loop_block_per_path(self) -> None:
        """Every path ``MEASURED`` in the count module, on the full house."""

        self.assertEqual(
            template_composition(self.template), (HOUSE.plans, HOUSE.applies)
        )
        with tempfile.TemporaryDirectory(prefix="hamcp738-probe-") as scratch:
            startup_passes: dict[str, float] = {}
            blocks, counts = await measure_paths(
                self.template, Path(scratch) / "house", startup_passes
            )
        self.assertEqual(set(blocks), set(MEASURED))
        rows = {
            name: {
                "max_block_ms": blocks[name],
                "over_target": blocks[name] > TARGET_MS,
                "over_hard_bound": blocks[name] > HARD_BOUND_MS,
                "count_bounded": name in BOUNDS,
                "counts": counts[name],
            }
            for name in MEASURED
        }
        for name in WATCHED_PINS:
            rows[name]["differs_from_ci_pin"] = counts[name] != PINS[name]
        for name, block in (await measure_screens()).items():
            rows[name] = {
                "max_block_ms": block,
                "over_target": block > TARGET_MS,
                "over_hard_bound": block > HARD_BOUND_MS,
                "count_bounded": False,
                "counts": {},
            }
        write_report(rows, startup_passes)
        print(f"HAMCP-835 startup readiness {startup_passes}")
        for name, row in rows.items():
            kind = ("bounded" if row["count_bounded"]
                    else "screen " if name in SCREEN_PATHS else "pinned ")
            print(
                f"HAMCP-738 loop block {row['max_block_ms']:9.1f} ms "
                f"{kind} {name} "
                f"{row['counts']}"
                + (" DIFFERS FROM THE CI PIN: to the architect"
                   if row.get("differs_from_ci_pin") else "")
            )
        failures = probe_failures(rows)
        self.assertEqual(failures, [], failures)


class ProbeSamplerTests(unittest.IsolatedAsyncioTestCase):
    """The sampler itself, without the house: runs in the unit suite.

    Only a lower bound is asserted (a 200 ms block always reads at least
    150 ms), so a slow host cannot fail it.
    """

    async def test_measures_a_synchronous_block(self) -> None:
        async def block() -> None:
            time.sleep(0.2)

        self.assertGreaterEqual(await max_block_ms(block), 150)

    def test_probe_is_skipped_outside_evidence(self) -> None:
        if not ENABLED:
            self.assertTrue(
                getattr(LoopBlockProbe, "__unittest_skip__", False),
                "the probe must not run without HAMCP738_LOOP_BLOCK_PROBE=1",
            )


class ProbeFailDecisionTests(unittest.TestCase):
    """``probe_failures`` on synthetic rows: runs in the unit suite."""

    NAME = "list_change_plans cold"
    SCREEN = "sanitize opener run [ x65536"

    def setUp(self) -> None:
        # The house-path cases below; the screen cases set their own.
        self.enterContext(mock.patch.dict(SCREEN_PATHS, {}, clear=True))

    def row(self, block: float = 1.0, **counts: int) -> dict[str, Any]:
        return {"max_block_ms": block, "counts": counts}

    def test_a_screen_over_the_hard_bound_fails_and_at_it_passes(self) -> None:
        with mock.patch.dict(BOUNDS, {}, clear=True), \
                mock.patch.dict(SCREEN_PATHS, {self.SCREEN: "["}, clear=True):
            failures = probe_failures({self.SCREEN: self.row(HARD_BOUND_MS + 0.1)})
            self.assertEqual(len(failures), 1, failures)
            self.assertIn("hard bound", failures[0])
            self.assertEqual(probe_failures({self.SCREEN: self.row(HARD_BOUND_MS)}), [])

    def test_a_screen_not_measured_fails(self) -> None:
        with mock.patch.dict(BOUNDS, {}, clear=True), \
                mock.patch.dict(SCREEN_PATHS, {self.SCREEN: "["}, clear=True):
            self.assertEqual(
                probe_failures({}), [f"{self.SCREEN}: bounded screen was not measured"]
            )

    def test_a_bounded_path_over_the_hard_bound_fails(self) -> None:
        with mock.patch.dict(BOUNDS, {self.NAME: 0}, clear=True):
            failures = probe_failures({self.NAME: self.row(HARD_BOUND_MS + 0.1)})
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("hard bound", failures[0])

    def test_a_pinned_path_over_the_hard_bound_does_not_fail(self) -> None:
        with mock.patch.dict(BOUNDS, {}, clear=True):
            self.assertEqual(
                probe_failures(
                    {self.NAME: self.row(HARD_BOUND_MS * 5, plan_full_history_scans=1)}
                ),
                [],
            )

    def test_a_bounded_path_over_the_count_bound_fails(self) -> None:
        with mock.patch.dict(BOUNDS, {self.NAME: 2}, clear=True):
            failures = probe_failures(
                {self.NAME: self.row(plan_records_deserialized=PAGE_LIMIT + 1,
                                     task_records_deserialized=2)}
            )
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("records", failures[0])

    def test_a_bounded_path_with_a_full_history_scan_fails(self) -> None:
        for key in ("plan_full_history_scans", "task_full_history_scans"):
            with self.subTest(key), mock.patch.dict(BOUNDS, {self.NAME: 0}, clear=True):
                failures = probe_failures({self.NAME: self.row(**{key: 1})})
                self.assertEqual(len(failures), 1, failures)
                self.assertIn(key, failures[0])

    def test_a_bounded_path_within_both_bounds_passes(self) -> None:
        with mock.patch.dict(BOUNDS, {self.NAME: 2}, clear=True):
            self.assertEqual(
                probe_failures(
                    {self.NAME: self.row(HARD_BOUND_MS, plan_records_deserialized=PAGE_LIMIT,
                                         task_records_deserialized=2)}
                ),
                [],
            )

    def test_a_bounded_path_not_measured_fails(self) -> None:
        with mock.patch.dict(BOUNDS, {self.NAME: 0}, clear=True):
            self.assertEqual(
                probe_failures({}), [f"{self.NAME}: bounded path was not measured"]
            )

    def test_the_row_cannot_declare_itself_pinned(self) -> None:
        row = self.row(HARD_BOUND_MS + 1)
        row["count_bounded"] = False
        with mock.patch.dict(BOUNDS, {self.NAME: 0}, clear=True):
            self.assertTrue(probe_failures({self.NAME: row}))


class ScreenPathsTests(unittest.TestCase):
    """The screens are the opener runs HAMCP-191 timed (HAMCP-784c)."""

    def test_the_screens_are_the_hamcp191_opener_runs(self) -> None:
        self.assertEqual(
            sorted(SCREEN_PATHS.values()),
            sorted(("[" * 65_536 + "x", "([{<" * 16_384 + "redact", "[_" * 32_768)),
        )


class YamlPathTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-785: the YAML paths are listed, and refuse a read that measures less."""

    def paths(self) -> dict[str, Any]:
        cleanups: list[Callable[[], None]] = []
        with mock.patch.dict(YAML_PACKAGES, {name: 2 for name in YAML_PACKAGES}):
            paths = yaml_paths(cleanups)
        for cleanup in cleanups:
            self.addCleanup(cleanup)
        self.assertEqual(len(cleanups), len(paths))
        return paths

    async def test_both_volumes_are_bounded_probe_paths(self) -> None:
        self.assertEqual(
            YAML_PACKAGES,
            {"yaml_collection": 250, "yaml_collection_file_bound": 999},
        )
        paths = self.paths()
        self.assertEqual(
            set(paths), {"yaml_collection", "yaml_collection_file_bound"}
        )
        self.assertLessEqual(set(paths), set(DEPENDENCY_PATHS))
        self.assertLessEqual(set(paths), set(BOUNDS))
        for collect in paths.values():
            await collect()

    async def test_a_read_that_failed_closed_is_refused(self) -> None:
        from ha_mcp_engineering.dependency import yaml_sources

        paths = self.paths()
        real = yaml_sources.gateway_envelope
        # Either read failing alone, and both.
        for failed in (("template",), ("script",), ("template", "script")):
            def envelope(result, path, failed=failed):
                if path in failed:
                    return None, "yaml_read_failed"
                return real(result, path)

            with mock.patch.object(yaml_sources, "gateway_envelope", envelope):
                for name, collect in paths.items():
                    with self.subTest(name, failed=failed), \
                            self.assertRaises(AssertionError):
                        await collect()

    async def test_each_refusal_holds_on_its_own(self) -> None:
        from ha_mcp_engineering.dependency import yaml_sources

        paths = self.paths()
        real = yaml_sources.collect_yaml_sources

        def short(sources, key):
            return dataclasses.replace(
                sources, profile={**sources.profile, key: 1}
            )

        def unavailable(sources, field):
            return dataclasses.replace(sources, **{field: dataclasses.replace(
                getattr(sources, field), completeness="unavailable"
            )})

        changes = {
            "short template count": lambda s: short(s, "template_sources"),
            "short script count": lambda s: short(s, "script_sources"),
            "no findings": lambda s: dataclasses.replace(s, findings=()),
            "template unavailable":
                lambda s: unavailable(s, "template_coverage"),
            "script unavailable": lambda s: unavailable(s, "script_coverage"),
        }
        for label, change in changes.items():
            async def altered(*args, change=change, **kwargs):
                return change(await real(*args, **kwargs))

            with mock.patch.object(
                yaml_sources, "collect_yaml_sources", altered
            ):
                # The file bound has no other check that could refuse these.
                with self.subTest(label), self.assertRaises(AssertionError):
                    await paths["yaml_collection_file_bound"]()

    async def test_the_250_volume_refuses_a_partial_read(self) -> None:
        from ha_mcp_engineering.dependency import yaml_sources

        collect = self.paths()["yaml_collection"]
        with mock.patch.object(yaml_sources, "MAX_YAML_FINDINGS", 1):
            with self.assertRaises(AssertionError):
                await collect()


class ProbeUsesTheDecisionTests(unittest.IsolatedAsyncioTestCase):
    """The probe fails through ``probe_failures``, and only through it.

    The probe test runs here with the house measurement replaced by synthetic
    rows, so removing its call to the decision turns this red.
    """

    NAME = "list_change_plans cold"

    async def run_probe(self, block: float, screen: float = 1.0) -> Path:
        module = sys.modules[__name__]
        blocks = {name: 1.0 for name in MEASURED}
        blocks[self.NAME] = block
        counts = {name: {} for name in MEASURED}

        async def synthetic(template, destination, startup_passes):
            startup_passes.update({"passes": 2, "first_pass_ms": 7.5})
            return blocks, counts

        async def screens():
            return {name: screen for name in SCREEN_PATHS}

        scratch = tempfile.TemporaryDirectory(prefix="hamcp738-probe-unit-")
        self.addCleanup(scratch.cleanup)
        report = Path(scratch.name) / "report.json"
        with mock.patch.object(module, "measure_paths", synthetic), \
                mock.patch.object(module, "measure_screens", screens), \
                mock.patch.object(module, "template_composition",
                                  lambda template: (HOUSE.plans, HOUSE.applies)), \
                mock.patch.object(module, "REPORT", report), \
                mock.patch.dict(BOUNDS, {self.NAME: 0}, clear=True), \
                mock.patch("builtins.print"):
            await LoopBlockProbe("test_max_loop_block_per_path").test_max_loop_block_per_path()
        return report

    async def test_a_bounded_path_over_the_hard_bound_fails_the_probe(self) -> None:
        with self.assertRaises(AssertionError) as raised:
            await self.run_probe(HARD_BOUND_MS + 1)
        self.assertIn("hard bound", str(raised.exception))

    async def test_a_screen_over_the_hard_bound_fails_the_probe(self) -> None:
        with self.assertRaises(AssertionError) as raised:
            await self.run_probe(1.0, screen=HARD_BOUND_MS + 1)
        self.assertIn("sanitize opener run", str(raised.exception))

    async def test_a_probe_within_the_bounds_passes_and_reports(self) -> None:
        report = await self.run_probe(HARD_BOUND_MS, screen=HARD_BOUND_MS)
        written = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(set(written["paths"]), set(MEASURED) | set(SCREEN_PATHS))
        self.assertEqual(written["startup_passes"], {"passes": 2, "first_pass_ms": 7.5})


SCREEN_NAMES = tuple(SCREEN_PATHS)


class VerifyReportTests(unittest.TestCase):
    """The Evidence verify step's entry point runs ``probe_failures``."""

    NAME = "list_change_plans cold"

    def setUp(self) -> None:
        # The in-process cases hold the screens out; the subprocess reads them.
        self.enterContext(mock.patch.dict(SCREEN_PATHS, {}, clear=True))

    def write(self, payload: Any) -> Path:
        scratch = tempfile.TemporaryDirectory(prefix="hamcp738-verify-")
        self.addCleanup(scratch.cleanup)
        path = Path(scratch.name) / "report.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_a_report_over_a_bound_fails(self) -> None:
        path = self.write({"paths": {self.NAME: {"max_block_ms": HARD_BOUND_MS + 1, "counts": {}}}})
        with mock.patch.dict(BOUNDS, {self.NAME: 0}, clear=True):
            self.assertEqual(len(verify_report(path)), 1)
        with mock.patch.dict(BOUNDS, {}, clear=True):
            self.assertEqual(verify_report(path), [])  # pinned again: reported only

    def test_an_unreadable_report_fails_closed(self) -> None:
        for payload in ({}, {"paths": None}, []):
            with self.subTest(payload=payload), \
                    mock.patch.dict(BOUNDS, {self.NAME: 0}, clear=True):
                self.assertTrue(verify_report(self.write(payload)))
        self.assertTrue(verify_report(Path(tempfile.gettempdir()) / "hamcp738-no-such-report.json"))

    def test_the_module_entry_point_exits_on_the_decision(self) -> None:
        # The subprocess reads the real BOUNDS and SCREEN_PATHS, so the passing
        # report measures each.
        rows = {name: {"max_block_ms": 1.0, "counts": {}}
                for name in (self.NAME, *BOUNDS, *SCREEN_NAMES)}
        passing = self.write({"paths": rows})
        failing = self.write({})
        for path, code in ((passing, 0), (failing, 1)):
            with self.subTest(code=code):
                result = subprocess.run(
                    [sys.executable, "-m", "tests.test_hamcp738_loop_block_probe",
                     "--verify-report", str(path)],
                    cwd=ROOT, capture_output=True, text=True, timeout=600,
                )
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)


def main(argv: list[str]) -> int:
    """``--verify-report <path>``: the Evidence gate's decision on a report."""

    failures = verify_report(Path(argv[1]))
    for failure in failures:
        print(failure)
    return 1 if failures else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--verify-report"] and len(sys.argv) == 3:
        sys.exit(main(sys.argv[1:]))
    unittest.main()
