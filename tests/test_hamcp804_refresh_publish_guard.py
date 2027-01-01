"""HAMCP-801/804 (E1, S3): a background refresh that read no dashboard does
not replace a generation that read some.

Under bulk load, a soft-TTL background refresh listed the dashboards, read
none of them (timeouts, budget) and still replaced the generation that had
read them all, so the next analyses saw no dashboard evidence. The guard
(choice E1-C6, the brief's rule) withholds one case: a background refresh
whose admitted dashboard reader read nothing (its list failed, its
collection raised, or it listed more than 0 dashboards and answered none;
an answer is a read or the default dashboard's "no saved configuration"),
while the current generation, under a still-current dashboard authority,
answered at least one. A withheld refresh is a refresh failure with category
``dashboards_unread``; the next background attempt waits at least
``WITHHELD_REFRESH_RETRY_SECONDS`` (E1-C5) so the same load cannot start a
rebuild storm. In-call builds (first build, explicit refresh, hard expiry,
invalidation, fenced refresh) always publish with their existing
disclosure, also when they join a background refresh already running or the
current generation stops being usable during the scan (R1-01). A lapsed
build authority or changed Core semantics fails as that, with the immediate
retry, before the guard is consulted (R1-06).

Offline and synthetic. Time is a fake monotonic clock patched into the index
module; nothing reads the wall clock.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.errors import HomeAssistantUnavailableError  # noqa: E402
from ha_mcp_engineering.governance.helper_dependency import HelperDependencyRiskService  # noqa: E402
from ha_mcp_engineering.dependency import index as index_module  # noqa: E402
from ha_mcp_engineering.dependency.global_sources import GlobalSourceDiagnostics  # noqa: E402
from ha_mcp_engineering.dependency.index import DependencyIndex  # noqa: E402
from ha_mcp_engineering.dependency.models import (  # noqa: E402
    OBLIGATION_LEDGER_MODEL,
    DependencyScanResult,
    SourceCoverageItem,
)
from ha_mcp_engineering.dependency.provider import (  # noqa: E402
    DependencySourceProvider,
    ProviderCapability,
)

SOFT_TTL = 100.0
HARD_TTL = 1_000.0
LISTED = 7


class FakeClock:
    def __init__(self):
        self.now = 10_000.0

    def monotonic(self):
        return self.now

    def perf_counter(self):
        return self.now


def dashboards(*, listed: int, read: int, no_saved: int = 0, inventory_read: bool = True,
               reader: str = "admitted"):
    """A synthetic dashboard row: ``read`` documents, ``no_saved`` defaults
    with nothing saved, and the rest timed out. ``reader`` is the S4
    sub-profile's reader state: admitted, none, or failed (the admitted
    reader's collection raised)."""
    timed_out = listed - read - no_saved
    outcomes = {key: count for key, count in (
        ("read", read), ("no_saved_configuration", no_saved), ("timed_out", timed_out)) if count}
    completeness = ("unavailable" if not inventory_read or (listed and not read and not no_saved)
                    else "partial" if timed_out else "complete")
    coverage = SourceCoverageItem(
        "dashboard", "direct_ha_api", "dashboard_configuration", completeness,
        failed_item_count=timed_out + (0 if inventory_read else 1),
        warnings=[f"Dashboards read: {read} of {listed} listed"] if inventory_read else [],
    )
    return GlobalSourceDiagnostics(
        (), (coverage,), f"synthetic-{listed}-{read}-{no_saved}-{inventory_read}",
        profile={"dashboard": {
            "list_requests": 1, "read_attempts": listed, "successful_documents": read,
            "outcome_counts": outcomes,
            "listed": listed, "inventory_read": inventory_read, "reader": reader,
        }},
    )


def list_failed():
    return dashboards(listed=0, read=0, inventory_read=False)


def collection_failed():
    return dashboards(listed=0, read=0, inventory_read=False, reader="failed")


def no_reader():
    return dashboards(listed=0, read=0, inventory_read=False, reader="none")


class ScriptedProvider(DependencySourceProvider):
    provider_id = "direct_ha_api"
    capabilities = frozenset({ProviderCapability.DEPENDENCY_ANALYSIS})

    def __init__(self):
        self.next_global = dashboards(listed=LISTED, read=LISTED)
        self.next_semantic_evidence = None
        self.scan_count = 0
        # A test can hold the scan open: ``started`` is set once it runs and
        # it waits on ``gate`` before returning.
        self.gate: asyncio.Event | None = None
        self.started = asyncio.Event()

    @property
    def available(self) -> bool:
        return True

    async def scan(self):
        self.scan_count += 1
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        return DependencyScanResult(
            findings=[], dynamic_references=[], target_metadata={},
            coverage=[SourceCoverageItem(
                "automation", "direct_ha_api", "automation_config", "complete",
                obligation_ledger_completeness="complete",
            )],
            obligations=[], obligation_ledger_model=OBLIGATION_LEDGER_MODEL,
            global_sources=self.next_global,
            semantic_evidence=self.next_semantic_evidence,
        )

    async def fetch(self, request):
        raise NotImplementedError


class RefreshGuardCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = FakeClock()
        patcher = patch.object(index_module, "time", SimpleNamespace(
            monotonic=self.clock.monotonic, perf_counter=self.clock.perf_counter))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.provider = ScriptedProvider()
        self.index = DependencyIndex(self.provider, soft_ttl_seconds=SOFT_TTL, hard_ttl_seconds=HARD_TTL)

    async def asyncTearDown(self):
        await self.index.shutdown()

    async def build_current(self, global_sources=None):
        if global_sources is not None:
            self.provider.next_global = global_sources
        snapshot, refreshed, _ = await self.index.get(refresh=True)
        self.assertTrue(refreshed)
        return snapshot

    async def background_refresh(self, global_sources, *, advance=SOFT_TTL + 1):
        """Soft-expire the snapshot and let one stale read start, and finish,
        the background refresh."""
        self.provider.next_global = global_sources
        self.clock.now += advance
        before = self.provider.scan_count
        served, refreshed, _ = await self.index.get()
        self.assertFalse(refreshed)
        task = self.index._build_task
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        return served, self.provider.scan_count - before

    def dashboards_read(self, snapshot):
        return snapshot.global_sources.profile["dashboard"]["successful_documents"]


class WithheldRefreshTests(RefreshGuardCase):
    """Mutant: guard removed; fails."""

    async def assert_withheld(self, global_sources, *, listed, phase):
        current = await self.build_current()
        served, scans = await self.background_refresh(global_sources)
        self.assertEqual(scans, 1)
        self.assertIs(served, current)
        self.assertIs(self.index.snapshot, current)
        self.assertEqual(self.index.generation, 1)
        health = self.index.health()
        self.assertEqual(health["last_refresh_failure_category"], "dashboards_unread")
        self.assertEqual(health["withheld_refresh_count"], 1)
        withheld = health["last_withheld_refresh"]
        self.assertEqual((withheld["dashboards_listed"], withheld["dashboards_read"],
                          withheld["current_dashboards_read"], withheld["dashboard_phase"]),
                         (listed, 0, LISTED, phase))

    async def test_a_refresh_that_read_no_listed_dashboard_does_not_replace_the_richer_generation(self):
        current = await self.build_current()
        served, scans = await self.background_refresh(dashboards(listed=LISTED, read=0))
        self.assertEqual(scans, 1)
        self.assertIs(served, current)
        self.assertIs(self.index.snapshot, current)
        self.assertEqual(self.index.generation, 1)
        self.assertEqual(self.dashboards_read(self.index.snapshot), LISTED)
        health = self.index.health()
        self.assertEqual(health["last_refresh_failure_category"], "dashboards_unread")
        self.assertEqual(health["build_state"], "refresh_failed_stale_available")
        self.assertTrue(health["serving_previous_generation"])
        self.assertEqual(health["withheld_refresh_count"], 1)
        self.assertEqual(health["last_withheld_refresh"], {
            "reason": "dashboards_unread",
            "dashboards_listed": LISTED,
            "dashboards_read": 0,
            "current_dashboards_read": LISTED,
            "dashboard_phase": "read_nothing",
            "withheld_at": health["last_withheld_refresh"]["withheld_at"],
        })
        self.assertIsInstance(health["last_withheld_refresh"]["withheld_at"], str)

    async def test_a_failed_dashboard_list_does_not_replace_the_richer_generation(self):
        # Architect Q-E1b (CAUTIOUS): a list failure is a dashboard phase that
        # read nothing. Mutant: list-failure clause removed; fails.
        await self.assert_withheld(list_failed(), listed=0, phase="list_failed")

    async def test_a_raised_dashboard_collection_does_not_replace_the_richer_generation(self):
        # Same class as a list failure (S4 reports the phase "failed").
        # Mutant: collection-failed clause removed; fails.
        await self.assert_withheld(collection_failed(), listed=0, phase="collection_failed")

    async def test_a_current_generation_answered_only_by_nothing_saved_is_still_protected(self):
        # "No saved configuration" is an answer (R1-03). Mutant: the current
        # generation's count reads "read" only; fails.
        current = await self.build_current(dashboards(listed=1, read=0, no_saved=1))
        served, scans = await self.background_refresh(dashboards(listed=LISTED, read=0))
        self.assertEqual(scans, 1)
        self.assertIs(self.index.snapshot, current)
        withheld = self.index.health()["last_withheld_refresh"]
        self.assertEqual((withheld["current_dashboards_read"], withheld["dashboard_phase"]),
                         (1, "read_nothing"))

    async def test_the_withheld_generation_is_still_served_to_the_next_stale_read(self):
        current = await self.build_current()
        await self.background_refresh(dashboards(listed=LISTED, read=0))
        snapshot, refreshed, _ = await self.index.get()
        self.assertIs(snapshot, current)
        self.assertFalse(refreshed)

    async def test_health_before_any_withheld_refresh(self):
        await self.build_current()
        health = self.index.health()
        self.assertEqual(health["withheld_refresh_count"], 0)
        self.assertIsNone(health["last_withheld_refresh"])


class PublishedRefreshTests(RefreshGuardCase):
    """The companion cases: everything outside the one rule publishes."""

    async def assert_published(self, global_sources, *, current=None):
        old = await self.build_current(current)
        _, scans = await self.background_refresh(global_sources)
        self.assertEqual(scans, 1)
        self.assertIsNot(self.index.snapshot, old)
        self.assertIs(self.index.snapshot.global_sources, global_sources)
        self.assertEqual(self.index.generation, 2)
        health = self.index.health()
        self.assertIsNone(health["last_refresh_failure_category"])
        self.assertEqual(health["withheld_refresh_count"], 0)

    async def test_zero_listed_publishes(self):
        # Mutant: guard applied when 0 are listed.
        await self.assert_published(dashboards(listed=0, read=0))

    async def test_a_failed_list_publishes_when_the_current_generation_read_nothing(self):
        # Mutant: list-failure clause ignores the current generation; fails.
        await self.assert_published(list_failed(), current=dashboards(listed=LISTED, read=0))

    async def test_a_raised_collection_publishes_when_the_current_generation_read_nothing(self):
        # R1-03. Mutant: collection-failed clause ignores the current
        # generation; fails.
        await self.assert_published(collection_failed(), current=dashboards(listed=LISTED, read=0))

    async def test_current_dashboards_under_retired_authority_do_not_hold_a_refresh(self):
        # R1-06: the current generation's dashboard evidence is hidden once its
        # provider authority is no longer current (GlobalSourceDiagnostics.
        # visible), so it answers nothing worth protecting. Mutant: the
        # current authority is not consulted; fails.
        authority = {"current": True}
        current = replace(dashboards(listed=LISTED, read=LISTED),
                          authority_current=lambda: authority["current"])
        old = await self.build_current(current)
        authority["current"] = False
        _, scans = await self.background_refresh(dashboards(listed=LISTED, read=0))
        self.assertEqual(scans, 1)
        self.assertIsNot(self.index.snapshot, old)
        self.assertEqual(self.index.generation, 2)
        self.assertEqual(self.index.health()["withheld_refresh_count"], 0)

    async def test_current_dashboards_whose_authority_cannot_be_read_do_not_hold_a_refresh(self):
        # R1-06: an authority check that raises answers nothing. Mutant: a
        # raising check counts as current; fails.
        def unreadable():
            raise RuntimeError("synthetic authority failure")

        old = await self.build_current(replace(dashboards(listed=LISTED, read=LISTED),
                                               authority_current=unreadable))
        _, scans = await self.background_refresh(dashboards(listed=LISTED, read=0))
        self.assertEqual(scans, 1)
        self.assertIsNot(self.index.snapshot, old)
        self.assertEqual(self.index.generation, 2)
        self.assertEqual(self.index.health()["withheld_refresh_count"], 0)

    async def test_no_admitted_reader_publishes(self):
        # No reader is configuration, not a failed read. Mutant: "none" treated
        # as a failed list; fails.
        await self.assert_published(no_reader())

    async def test_a_partial_read_publishes(self):
        # The brief withholds "read nothing" only; 1 of 7 is a read.
        await self.assert_published(dashboards(listed=LISTED, read=1))

    async def test_nothing_saved_is_an_answer_not_an_unread_dashboard(self):
        # The default dashboard with no saved configuration was answered.
        await self.assert_published(dashboards(listed=1, read=0, no_saved=1))

    async def test_read_nothing_publishes_when_the_current_generation_read_nothing(self):
        # Mutant: ">" -> ">=" on the current generation's read count.
        await self.assert_published(dashboards(listed=LISTED, read=0),
                                    current=dashboards(listed=LISTED, read=0))

    async def test_a_refresh_with_no_dashboard_row_publishes(self):
        await self.assert_published(None)


class InCallBuildTests(RefreshGuardCase):
    """Mutant: guard applied to in-call builds; each case fails."""

    async def test_an_explicit_refresh_that_read_nothing_publishes(self):
        current = await self.build_current()
        self.provider.next_global = dashboards(listed=LISTED, read=0)
        snapshot, refreshed, _ = await self.index.get(refresh=True)
        self.assertTrue(refreshed)
        self.assertIsNot(snapshot, current)
        self.assertEqual(self.dashboards_read(snapshot), 0)
        self.assertEqual(self.index.health()["withheld_refresh_count"], 0)

    async def test_a_hard_expired_read_builds_and_publishes(self):
        current = await self.build_current()
        self.provider.next_global = dashboards(listed=LISTED, read=0)
        self.clock.now += HARD_TTL + 1
        snapshot, refreshed, _ = await self.index.get()
        self.assertTrue(refreshed)
        self.assertIsNot(snapshot, current)

    async def test_the_first_build_publishes(self):
        self.provider.next_global = dashboards(listed=LISTED, read=0)
        snapshot, refreshed, _ = await self.index.get()
        self.assertTrue(refreshed)
        self.assertEqual(self.dashboards_read(snapshot), 0)

    async def test_an_invalidated_read_builds_and_publishes(self):
        # R2-04: a configuration change on its own, with no background refresh
        # in flight, is an in-call build.
        current = await self.build_current()
        self.provider.next_global = dashboards(listed=LISTED, read=0)
        self.index.invalidate()
        snapshot, refreshed, _ = await self.index.get()
        self.assertTrue(refreshed)
        self.assertIsNot(snapshot, current)
        self.assertEqual(self.index.generation, 2)
        self.assertEqual(self.dashboards_read(snapshot), 0)
        self.assertEqual(self.index.health()["withheld_refresh_count"], 0)

    async def test_an_explicit_refresh_after_a_withheld_one_builds_at_once(self):
        await self.build_current()
        await self.background_refresh(dashboards(listed=LISTED, read=0))
        self.provider.next_global = dashboards(listed=LISTED, read=LISTED)
        before = self.provider.scan_count
        snapshot, refreshed, _ = await self.index.get(refresh=True)
        self.assertTrue(refreshed)
        self.assertEqual(self.provider.scan_count, before + 1)
        self.assertEqual(self.index.generation, 2)
        self.assertIsNone(self.index.health()["last_refresh_failure_category"])


class RetryIntervalTests(RefreshGuardCase):
    """E1-C5. Mutant: no minimum interval (or applied to other failures)."""

    async def test_no_background_rebuild_starts_inside_the_retry_interval(self):
        self.assertEqual(index_module.WITHHELD_REFRESH_RETRY_SECONDS, 60.0)
        current = await self.build_current()
        await self.background_refresh(dashboards(listed=LISTED, read=0))
        _, scans = await self.background_refresh(
            dashboards(listed=LISTED, read=LISTED), advance=index_module.WITHHELD_REFRESH_RETRY_SECONDS - 1)
        self.assertEqual(scans, 0)
        self.assertIs(self.index.snapshot, current)
        _, scans = await self.background_refresh(dashboards(listed=LISTED, read=LISTED), advance=2)
        self.assertEqual(scans, 1)
        self.assertEqual(self.index.generation, 2)

    async def test_a_published_build_clears_the_retry_interval(self):
        # The wait follows a withheld refresh only. Once a build publishes, the
        # next stale read refreshes as usual, even inside 60 s of the withheld
        # one. A 10 s soft TTL puts that read inside the interval. Mutant: a
        # publish does not clear the interval; fails.
        await self.index.shutdown()
        self.index = DependencyIndex(self.provider, soft_ttl_seconds=10.0, hard_ttl_seconds=HARD_TTL)
        await self.build_current()
        _, scans = await self.background_refresh(dashboards(listed=LISTED, read=0), advance=11)
        self.assertEqual((scans, self.index.generation), (1, 1))
        await self.build_current(dashboards(listed=LISTED, read=LISTED))
        self.assertEqual(self.index.generation, 2)
        _, scans = await self.background_refresh(dashboards(listed=LISTED, read=LISTED), advance=11)
        self.assertEqual((scans, self.index.generation), (1, 3))

    async def test_other_refresh_failures_keep_the_immediate_retry(self):
        await self.build_current()
        failing = self.provider.scan

        async def broken():
            self.provider.scan_count += 1
            raise RuntimeError("synthetic scan failure")

        self.provider.scan = broken
        self.clock.now += SOFT_TTL + 1
        await self.index.get()
        await asyncio.gather(self.index._build_task, return_exceptions=True)
        self.provider.scan = failing
        before = self.provider.scan_count
        await self.index.get()
        await asyncio.gather(self.index._build_task, return_exceptions=True)
        self.assertEqual(self.provider.scan_count, before + 1)


class JoinedForegroundTests(RefreshGuardCase):
    """R1-01: an in-call build that joins a background refresh already in
    flight publishes, as it would have on its own. The background refresh is
    held open on the provider's gate while the in-call read arrives.

    Mutant: the guard keeps the mode the build started with; each case
    fails."""

    async def start_held_background(self):
        current = await self.build_current()
        self.provider.gate = asyncio.Event()
        self.provider.started.clear()
        self.provider.next_global = dashboards(listed=LISTED, read=0)
        self.clock.now += SOFT_TTL + 1
        served, refreshed, _ = await self.index.get()
        self.assertFalse(refreshed)
        self.assertIs(served, current)
        return current

    async def assert_joined_publishes(self, join, *, scans=2):
        current = await self.start_held_background()
        background = self.index._build_task
        await self.provider.started.wait()
        caller = asyncio.create_task(join())
        for _ in range(5):
            await asyncio.sleep(0)
        self.assertFalse(caller.done())
        self.assertIs(self.index._build_task, background)
        self.provider.gate.set()
        snapshot, refreshed, _ = await caller
        self.assertTrue(refreshed)
        self.assertEqual(self.provider.scan_count, scans)
        self.assertIsNot(snapshot, current)
        self.assertIs(snapshot, self.index.snapshot)
        self.assertEqual(self.index.generation, scans)
        self.assertEqual(self.dashboards_read(snapshot), 0)
        health = self.index.health()
        self.assertEqual(health["withheld_refresh_count"], 0)
        self.assertIsNone(health["last_refresh_failure_category"])
        self.assertFalse(self.index._withheld_retry_pending())

    async def test_an_explicit_refresh_joining_a_background_refresh_publishes(self):
        await self.assert_joined_publishes(lambda: self.index.get(refresh=True))

    async def test_a_hard_expired_read_joining_a_background_refresh_publishes(self):
        async def join():
            self.clock.now += HARD_TTL
            return await self.index.get()

        await self.assert_joined_publishes(join)

    async def test_an_invalidated_read_joining_a_background_refresh_publishes(self):
        # HAMCP-962: that refresh began before the drop, so the read waits for
        # it, builds once more and is served from its own build.
        async def join():
            self.index.invalidate()
            return await self.index.get()

        await self.assert_joined_publishes(join, scans=3)

    async def test_a_fenced_read_joining_before_the_scan_starts_publishes(self):
        # The fence opens before the background build reads, so that build
        # satisfies it and the fenced read joins it.
        fence = []

        async def join():
            return await self.index.get(min_source_epoch=fence[0])

        current = await self.start_held_background()
        fence.append(self.index.open_source_fence())
        caller = asyncio.create_task(join())
        await self.provider.started.wait()
        for _ in range(5):
            await asyncio.sleep(0)
        self.provider.gate.set()
        snapshot, refreshed, _ = await caller
        self.assertTrue(refreshed)
        self.assertEqual(self.provider.scan_count, 2)
        self.assertIsNot(snapshot, current)
        self.assertEqual(self.index.generation, 2)
        self.assertEqual(self.index.health()["withheld_refresh_count"], 0)

    async def test_a_fenced_read_after_the_scan_started_rebuilds_and_publishes(self):
        # A build that read before the fence cannot satisfy it: the fenced read
        # waits for it, adopts nothing from it, and builds again. The held
        # background refresh is withheld on its own terms; the rebuild
        # publishes.
        current = await self.start_held_background()
        await self.provider.started.wait()
        caller = asyncio.create_task(
            self.index.get(min_source_epoch=self.index.open_source_fence()))
        for _ in range(5):
            await asyncio.sleep(0)
        self.provider.gate.set()
        snapshot, refreshed, _ = await caller
        self.assertTrue(refreshed)
        self.assertEqual(self.provider.scan_count, 3)
        self.assertIsNot(snapshot, current)
        self.assertIs(snapshot, self.index.snapshot)
        self.assertEqual(self.index.generation, 2)
        self.assertFalse(self.index._withheld_retry_pending())


class UnusableCurrentTests(RefreshGuardCase):
    """R1-01: a background refresh does not protect a generation that is no
    longer usable when it finishes (invalidated or hard-expired meanwhile);
    the next read would rebuild it anyway. Mutant: the guard ignores the
    current generation's usability; each case fails."""

    async def assert_publishes_after(self, change):
        current = await self.build_current()
        self.provider.gate = asyncio.Event()
        self.provider.started.clear()
        self.provider.next_global = dashboards(listed=LISTED, read=0)
        self.clock.now += SOFT_TTL + 1
        await self.index.get()
        task = self.index._build_task
        await self.provider.started.wait()
        change()
        self.provider.gate.set()
        snapshot = await task
        self.assertIsNot(snapshot, current)
        self.assertIs(self.index.snapshot, snapshot)
        self.assertEqual(self.index.generation, 2)
        self.assertEqual(self.index.health()["withheld_refresh_count"], 0)

    async def test_invalidated_during_the_scan(self):
        await self.assert_publishes_after(self.index.invalidate)

    async def test_hard_expired_during_the_scan(self):
        def expire():
            self.clock.now += HARD_TTL

        await self.assert_publishes_after(expire)


class AuthorityBeforeGuardTests(RefreshGuardCase):
    """R1-06: a refresh whose build authority lapsed, or whose Core semantics
    changed, fails as that, not as an unread dashboard phase, and keeps the
    immediate retry. Mutant: the guard runs before the authority checks;
    each case fails."""

    async def assert_not_withheld(self, category):
        health = self.index.health()
        self.assertEqual(health["withheld_refresh_count"], 0)
        self.assertEqual(health["last_refresh_failure_category"], category)
        self.assertFalse(self.index._withheld_retry_pending())
        self.assertEqual(self.index.generation, 1)

    async def test_lapsed_build_authority_is_not_counted_as_dashboards_unread(self):
        lapsed = {"value": False}

        def require_current():
            if lapsed["value"]:
                raise HomeAssistantUnavailableError("synthetic authority lapse")

        @contextmanager
        def scope(deadline):
            yield require_current

        self.index.build_scope = scope
        await self.build_current()
        lapsed["value"] = True
        _, scans = await self.background_refresh(list_failed())
        self.assertEqual(scans, 1)
        await self.assert_not_withheld(index_module._failure_category(
            HomeAssistantUnavailableError("synthetic")))
        lapsed["value"] = False
        _, scans = await self.background_refresh(dashboards(listed=LISTED, read=LISTED), advance=1)
        self.assertEqual(scans, 1)
        self.assertEqual(self.index.generation, 2)

    async def test_changed_core_semantics_are_not_counted_as_dashboards_unread(self):
        stale = object()
        await self.build_current()
        self.provider.next_semantic_evidence = stale
        with patch.object(index_module, "semantic_evidence_current",
                          lambda evidence, version: evidence is not stale):
            _, scans = await self.background_refresh(dashboards(listed=LISTED, read=0))
        self.assertEqual(scans, 1)
        await self.assert_not_withheld(index_module.DependencyFenceError.category)


class GovernedFollowupTests(RefreshGuardCase):
    """R1-01 through its production trigger (governance/helper_dependency.py,
    ``HelperDependencyRiskService.assess``): the snapshot crosses the soft TTL
    between the identity check and the read, so the read starts a background
    refresh and returns the stale snapshot, and the follow-up explicit refresh
    joins that same build. The follow-up must get a published generation, not
    a failed binding. Mutant: the guard keeps the joined build's background
    mode; fails."""

    async def test_the_followup_refresh_binds_a_published_generation(self):
        current = await self.build_current()
        self.provider.next_global = dashboards(listed=LISTED, read=0)
        identity = self.index.active_identity

        def identity_then_soft_expiry():
            observed = identity()
            self.clock.now += SOFT_TTL + 1
            return observed

        self.index.active_identity = identity_then_soft_expiry
        service = HelperDependencyRiskService(
            self.index, binding_builder=lambda snapshot, **_: {"completeness": "complete"})
        result = await service.assess("input_boolean.synthetic_helper")
        provenance = result["provenance"]
        self.assertNotIn("failure_category", provenance)
        self.assertEqual(provenance["completeness"], "complete")
        self.assertEqual(provenance["generation"], 2)
        self.assertTrue(provenance["refreshed"])
        self.assertEqual(self.provider.scan_count, 2)
        self.assertIsNot(self.index.snapshot, current)
        self.assertEqual(self.index.health()["withheld_refresh_count"], 0)


class StillWithheldTests(RefreshGuardCase):
    """R2-01: the companions of the R1-01 and R1-06 publish cases. Each keeps
    a background refresh that read nothing withheld where only the new
    branch's boundary separates it from a publish."""

    async def test_current_dashboards_under_current_authority_still_hold_a_refresh(self):
        # Production snapshots carry a callable authority (the dashboard
        # reader's ``current``), not None. Mutant: every callable authority
        # counts as retired; fails.
        authority = {"current": True}
        current = await self.build_current(replace(dashboards(listed=LISTED, read=LISTED),
                                                   authority_current=lambda: authority["current"]))
        served, scans = await self.background_refresh(dashboards(listed=LISTED, read=0))
        self.assertEqual(scans, 1)
        self.assertIs(served, current)
        self.assertIs(self.index.snapshot, current)
        self.assertEqual(self.index.generation, 1)
        self.assertEqual(self.index.health()["withheld_refresh_count"], 1)
        authority["current"] = False
        _, scans = await self.background_refresh(dashboards(listed=LISTED, read=0))
        self.assertEqual(scans, 1)
        self.assertIsNot(self.index.snapshot, current)
        self.assertEqual(self.index.generation, 2)
        self.assertEqual(self.index.health()["withheld_refresh_count"], 1)

    async def test_a_second_stale_read_does_not_join_a_background_refresh_as_in_call(self):
        # A soft-expired read during a held background refresh reuses it as a
        # background read, not an in-call one. Mutant: every caller that finds
        # a build in flight marks it joined; fails.
        current = await self.build_current()
        self.provider.gate = asyncio.Event()
        self.provider.started.clear()
        self.provider.next_global = dashboards(listed=LISTED, read=0)
        self.clock.now += SOFT_TTL + 1
        await self.index.get()
        background = self.index._build_task
        await self.provider.started.wait()
        served, refreshed, _ = await self.index.get()
        self.assertFalse(refreshed)
        self.assertIs(served, current)
        self.assertIs(self.index._build_task, background)
        self.provider.gate.set()
        await asyncio.gather(background, return_exceptions=True)
        self.assertEqual(self.provider.scan_count, 2)
        self.assertIs(self.index.snapshot, current)
        self.assertEqual(self.index.generation, 1)
        health = self.index.health()
        self.assertEqual(health["withheld_refresh_count"], 1)
        self.assertEqual(health["last_refresh_failure_category"], "dashboards_unread")

    async def test_a_joined_build_does_not_exempt_a_later_background_refresh(self):
        # The joined mark belongs to one build. After a joined explicit refresh
        # publishes, a rich generation is rebuilt on the same index and a later
        # background refresh that read nothing is withheld again. Mutant: the
        # mark is not cleared when the next build starts; fails.
        await self.build_current()
        self.provider.gate = asyncio.Event()
        self.provider.started.clear()
        self.provider.next_global = dashboards(listed=LISTED, read=0)
        self.clock.now += SOFT_TTL + 1
        await self.index.get()
        await self.provider.started.wait()
        caller = asyncio.create_task(self.index.get(refresh=True))
        for _ in range(5):
            await asyncio.sleep(0)
        self.provider.gate.set()
        _, refreshed, _ = await caller
        self.assertTrue(refreshed)
        self.assertEqual(self.index.generation, 2)
        self.provider.gate = None
        rich = await self.build_current(dashboards(listed=LISTED, read=LISTED))
        self.assertEqual(self.index.generation, 3)
        served, scans = await self.background_refresh(dashboards(listed=LISTED, read=0))
        self.assertEqual(scans, 1)
        self.assertIs(served, rich)
        self.assertIs(self.index.snapshot, rich)
        self.assertEqual(self.index.generation, 3)
        self.assertEqual(self.index.health()["withheld_refresh_count"], 1)


if __name__ == "__main__":
    unittest.main()
