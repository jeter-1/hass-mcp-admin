"""Bounded, single-flight dependency index with explicit evidence freshness."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import time
from typing import Any

from ..bulk_executor import BULK_EXECUTOR
from ..errors import client_error_category
from ..observability import METRICS
from ..sanitization import ReferenceMarkerRegistry
from .authority import BUILD_TIMEOUT_SECONDS
from .models import (
    DependencyFinding,
    DependencyObligation,
    DependencyIndexSnapshot,
    DynamicReference,
    TargetMembership,
    TargetReferences,
    bind_sanitizer_registry,
    dynamic_reference_fingerprint,
    obligation_fingerprint,
    snapshot_fingerprint,
)
from .extraction import make_coverage_failure_obligation
from .provider import DependencySourceProvider
from .semantic_registry import semantic_evidence_current


DEFAULT_SOFT_TTL_SECONDS = 600.0
DEFAULT_HARD_TTL_SECONDS = 3600.0
MAX_AUTOMATION_ACTION_PROFILES = 1_000
MAX_AUTOMATION_READ_FAILURES = 1_000
MAX_DYNAMIC_REFERENCES = 1_000
MAX_DEPENDENCY_OBLIGATIONS = 10_000
# A fenced refresh normally needs one rebuild.  The bound keeps a pathological
# invalidation storm from looping instead of failing closed.
MAX_FENCED_BUILD_ATTEMPTS = 8
#: HAMCP-801/804 (E1-C5): after a background refresh is withheld because its
#: dashboard phase read nothing, the next background attempt waits at least
#: this long, so the same load cannot start a rebuild storm. Only a withheld
#: refresh sets it; other refresh failures keep the immediate retry.
WITHHELD_REFRESH_RETRY_SECONDS = 60.0


class DependencyRefreshWithheld(RuntimeError):
    """A background refresh did not replace a generation with richer dashboard
    evidence (HAMCP-801/804 S3); the previous generation stays served."""

    category = "dashboards_unread"


def _dashboard_answered(profile: dict[str, Any]) -> int:
    """Dashboards answered: read, or the default with no saved configuration."""

    counts = profile.get("outcome_counts")
    if not isinstance(counts, dict):
        return 0
    return sum(value for key in ("read", "no_saved_configuration")
               if isinstance(value := counts.get(key), int) and not isinstance(value, bool))


def _dashboard_profile(global_sources: Any) -> dict[str, Any] | None:
    profile = getattr(global_sources, "profile", None)
    dashboard = profile.get("dashboard") if isinstance(profile, dict) else None
    return dashboard if isinstance(dashboard, dict) else None


def _authority_current(global_sources: Any) -> bool:
    authority = getattr(global_sources, "authority_current", None)
    if authority is None:
        return True
    try:
        return bool(authority())
    except Exception:  # noqa: BLE001 - uncertain authority answers nothing.
        return False


def withheld_refresh(new_global_sources: Any, current_global_sources: Any) -> dict[str, Any] | None:
    """The S3 rule (E1-C6, architect Q-E1a/b/c): why a background refresh must
    not replace the current generation, or ``None`` when it publishes.

    Withheld only when the admitted dashboard reader read nothing (its list
    failed, its collection raised, or it listed dashboards and answered none)
    while the current generation answered at least one. No reader is
    configuration, not a failed read, and publishes. Current dashboard
    evidence whose provider authority is no longer current is already hidden
    (``GlobalSourceDiagnostics.visible``), so it answers none here (R1-06)."""

    dashboard = _dashboard_profile(new_global_sources)
    if dashboard is None or dashboard.get("reader") not in ("admitted", "failed"):
        return None
    listed = dashboard.get("listed")
    listed = listed if isinstance(listed, int) and not isinstance(listed, bool) else 0
    answered = _dashboard_answered(dashboard)
    if dashboard["reader"] == "failed":
        phase = "collection_failed"
    elif dashboard.get("inventory_read") is not True:
        phase = "list_failed"
    elif listed > 0 and answered == 0:
        phase = "read_nothing"
    else:
        return None
    current = _dashboard_profile(current_global_sources)
    current_answered = (_dashboard_answered(current)
                        if current is not None and _authority_current(current_global_sources) else 0)
    if current_answered <= 0:
        return None
    return {
        "reason": DependencyRefreshWithheld.category,
        "dashboards_listed": listed,
        "dashboards_read": answered,
        "current_dashboards_read": current_answered,
        "dashboard_phase": phase,
    }


class DependencyFenceError(RuntimeError):
    """A governed post-lock refresh could not be satisfied after the fence."""

    category = "dependency_fence_unsatisfied"


def _dynamic_reference_sort_key(
    item: DynamicReference,
) -> tuple[str, str, str, str, str, str]:
    return (
        item.source_type,
        item.source_entity_id or "",
        item.source_id,
        item.config_path,
        item.evidence_id,
        dynamic_reference_fingerprint(item),
    )


def _dynamic_reference_overflow_fingerprint(
    items: list[DynamicReference],
) -> str | None:
    if not items:
        return None
    encoded = json.dumps(
        [dynamic_reference_fingerprint(item) for item in items],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _obligation_sort_key(
    item: DependencyObligation,
) -> tuple[str, str, str, str, str, str]:
    return (
        item.source_type,
        item.source_entity_id or "",
        item.source_id,
        item.config_path,
        item.evidence_id,
        obligation_fingerprint(item),
    )


def _obligation_overflow_fingerprint(
    items: list[DependencyObligation],
) -> str | None:
    if not items:
        return None
    encoded = json.dumps(
        [obligation_fingerprint(item) for item in items],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


_CATEGORY = re.compile(r"[a-z][a-z0-9_]{0,63}")


def _failure_category(exc: BaseException) -> str:
    # HAMCP-570: an Engineering snake_case category, else a closed category;
    # never a Python class name.
    value = getattr(exc, "category", None)
    if isinstance(value, str) and _CATEGORY.fullmatch(value):
        return value
    return client_error_category(exc)


class DependencyIndex:
    """Keep the last good snapshot while refreshing it through one shared task."""

    def __init__(
        self,
        provider: DependencySourceProvider,
        *,
        soft_ttl_seconds: float = DEFAULT_SOFT_TTL_SECONDS,
        hard_ttl_seconds: float = DEFAULT_HARD_TTL_SECONDS,
        ttl_seconds: float | None = None,
        max_edges: int = 10_000,
    ):
        # ``ttl_seconds`` remains an internal construction alias for older tests and
        # integrations. It now means soft TTL; the hard bound is always greater.
        if ttl_seconds is not None:
            soft_ttl_seconds = ttl_seconds
            hard_ttl_seconds = max(hard_ttl_seconds, float(ttl_seconds) + 1.0)
        self.soft_ttl_seconds = max(1.0, float(soft_ttl_seconds))
        self.hard_ttl_seconds = max(
            self.soft_ttl_seconds + 1.0, float(hard_ttl_seconds)
        )
        self.ttl_seconds = self.soft_ttl_seconds  # compatibility/diagnostic alias
        self.provider = provider
        # The generic index also supports isolated, non-runtime providers. The
        # composition root always binds this scope, even if Core is unavailable.
        self.build_scope: Callable[
            [float], AbstractContextManager[Callable[[], None]]
        ] | None = None
        self._closed = False
        self.max_edges = max(100, min(max_edges, 50_000))
        self.snapshot: DependencyIndexSnapshot | None = None
        self.generation = 0
        self.invalidated = False
        self._invalidation_reason = "process_restart"
        # Monotonic source-read epoch.  Both configuration invalidation and a
        # governed lock fence open a new epoch, so "read after this point" is
        # expressible without depending on wall-clock time or on task identity.
        self._source_epoch = 0
        # Epoch opened by the most recent invalidation.  A build may clear the
        # invalidated flag only when its own source read began at or after it,
        # so an in-flight build cannot erase a later invalidation.
        self._invalidation_epoch = 0
        self._last_fence_reason: str | None = None
        # Epoch at which the in-flight build's provider scan began.  ``None``
        # means the build exists but has not read any source yet, so its read
        # is still guaranteed to begin at or after the current epoch.
        self._build_scan_epoch: int | None = None
        self._build_task: asyncio.Task[DependencyIndexSnapshot] | None = None
        self._build_mode: str | None = None
        self._build_started_at: str | None = None
        self._build_completed_at: str | None = None
        self._last_build_failure_category: str | None = None
        self._background_refresh_started_at: str | None = None
        self._last_refresh_completed_at: str | None = None
        self._last_refresh_failure_category: str | None = None
        self._withheld_refresh_count = 0
        self._last_withheld_refresh: dict[str, Any] | None = None
        self._withheld_at_monotonic: float | None = None
        # R1-01: an in-call read joined the build in flight, so it publishes
        # whatever mode it started in.
        self._build_joined_in_call = False
        self._prewarm_state = "disabled"
        self._prewarm_started_at: str | None = None
        self._prewarm_completed_at: str | None = None
        self._prewarm_failure_category: str | None = None
        self._prewarm_attempt_count = 0
        self._next_prewarm_retry_at: str | None = None

    def configure_prewarm(self, *, enabled: bool) -> None:
        self._prewarm_state = "scheduled" if enabled else "disabled"
        if not enabled:
            self._next_prewarm_retry_at = None

    def note_prewarm_retry(self, delay_seconds: float) -> None:
        self._next_prewarm_retry_at = (
            datetime.now(timezone.utc) + timedelta(seconds=max(1.0, delay_seconds))
        ).isoformat()

    async def prewarm(self, connectivity_check) -> bool:
        """Attempt one nonblocking-runtime prewarm through the normal build path."""

        # An on-demand caller may have completed the shared build during the
        # startup delay. Treat that current generation as a successful prewarm
        # instead of launching a redundant refresh.
        if self._is_current(self._age()):
            self._prewarm_state = "complete"
            self._prewarm_completed_at = _utc_now()
            self._prewarm_failure_category = None
            self._next_prewarm_retry_at = None
            return True
        self._prewarm_attempt_count += 1
        self._prewarm_state = "checking_connectivity"
        self._prewarm_started_at = _utc_now()
        self._prewarm_completed_at = None
        self._prewarm_failure_category = None
        self._next_prewarm_retry_at = None
        try:
            await connectivity_check()
        except Exception:
            self._prewarm_state = "failed"
            self._prewarm_failure_category = "connectivity_not_ready"
            self._prewarm_completed_at = _utc_now()
            return False
        self._prewarm_state = "building"
        try:
            await self.get(refresh=self.snapshot is not None)
        except Exception:
            self._prewarm_state = "failed"
            self._prewarm_failure_category = "build_failed"
            self._prewarm_completed_at = _utc_now()
            return False
        self._prewarm_state = "complete"
        self._prewarm_completed_at = _utc_now()
        return True

    def disable_prewarm(self) -> None:
        self.configure_prewarm(enabled=False)

    def _age(self, snapshot: DependencyIndexSnapshot | None = None) -> float | None:
        value = snapshot if snapshot is not None else self.snapshot
        if value is None:
            return None
        return max(0.0, time.monotonic() - value.built_at_monotonic)

    def open_source_fence(self, reason: str = "governed_lock_fence") -> int:
        """Open a new source-read epoch and return its fence token.

        A governed caller opens the fence while it holds the complete lock
        set.  Evidence produced by a scan that started before the fence
        describes a pre-lock world and must not satisfy the post-lock
        refresh, even when that scan is still running.
        """

        self._source_epoch += 1
        self._last_fence_reason = reason
        return self._source_epoch

    def _build_can_satisfy(self, fence: int) -> bool:
        """Return whether the in-flight build's read began after ``fence``."""

        return self._build_scan_epoch is None or self._build_scan_epoch >= fence

    def _is_current(self, age: float | None) -> bool:
        return bool(
            self.snapshot
            and semantic_evidence_current(self.snapshot.semantic_evidence, self.snapshot.home_assistant_version)
            and not self.invalidated
            and age is not None
            and age < self.soft_ttl_seconds
        )

    def current_snapshot(self) -> DependencyIndexSnapshot | None:
        """The current snapshot, or ``None``; never builds or refreshes.

        HAMCP-071 R1-M1: a caller bounded to its declared reads uses only
        evidence the index already holds, and discloses the gap otherwise.
        """

        if self._closed or not self._is_current(self._age()):
            return None
        return self.snapshot

    def _is_usable(self, age: float | None) -> bool:
        return bool(
            self.snapshot
            and semantic_evidence_current(self.snapshot.semantic_evidence, self.snapshot.home_assistant_version)
            and not self.invalidated
            and age is not None
            and age < self.hard_ttl_seconds
        )

    async def get(
        self,
        *,
        refresh: bool = False,
        min_source_epoch: int | None = None,
    ) -> tuple[DependencyIndexSnapshot, bool, float]:
        """Return current/stale-usable evidence or await one mandatory build.

        Soft-expired evidence is returned immediately while a manager-owned refresh
        runs. Awaiters are shielded so cancelling one caller cannot cancel the shared
        build.

        ``min_source_epoch`` carries a fence token from
        :meth:`open_source_fence`.  It forces a refresh and accepts only a
        snapshot whose provider scan began at or after that fence, so a build
        already in flight when the lock was taken can never satisfy the
        governed post-lock refresh.

        A read that starts while the index is dropped takes the drop as its
        fence in the same way (HAMCP-962).
        """

        if self._closed:
            raise RuntimeError("dependency_index_shutdown")
        lookup_started = time.perf_counter()
        if min_source_epoch is not None:
            refresh = True
        age = self._age()
        if self._is_current(age) and not refresh:
            METRICS.record_dependency_cache_hit()
            return self.snapshot, False, (time.perf_counter() - lookup_started) * 1000

        METRICS.record_dependency_cache_miss()
        if self._is_usable(age) and not refresh:
            if not self._withheld_retry_pending():
                self._ensure_build(mode="background_refresh")
            return self.snapshot, False, (time.perf_counter() - lookup_started) * 1000

        reason = "explicit_refresh" if refresh else (
            "configuration_changed" if self.invalidated else "age_expired"
        )
        if min_source_epoch is not None:
            reason = "fenced_refresh"
        elif self.invalidated:
            # HAMCP-962: a build that began before the last drop has not read
            # what changed. The bound is fixed here, once: a later drop does
            # not move it, so writes that go on cannot keep this read waiting.
            min_source_epoch = self._invalidation_epoch
        for _ in range(MAX_FENCED_BUILD_ATTEMPTS):
            task = self._build_task
            if (
                min_source_epoch is not None
                and task is not None
                and not task.done()
                and not self._build_can_satisfy(min_source_epoch)
            ):
                # This build read source before the fence.  Let it finish for
                # every other awaiter, adopt nothing from it, then rebuild.
                await asyncio.shield(
                    asyncio.gather(task, return_exceptions=True)
                )
                continue
            task = self._ensure_build(
                mode=(
                    "foreground_refresh"
                    if self.snapshot is not None
                    else "initial"
                ),
                reason=reason,
            )
            snapshot = await asyncio.shield(task)
            if (
                min_source_epoch is None
                or snapshot.source_epoch >= min_source_epoch
            ):
                return (
                    snapshot,
                    True,
                    (time.perf_counter() - lookup_started) * 1000,
                )
        raise DependencyFenceError(
            "fenced dependency refresh did not observe a post-fence scan"
        )

    def _withheld_retry_pending(self) -> bool:
        """E1-C5: a withheld refresh holds the next background attempt for
        ``WITHHELD_REFRESH_RETRY_SECONDS``; in-call builds are never held."""

        return (self._withheld_at_monotonic is not None
                and time.monotonic() - self._withheld_at_monotonic < WITHHELD_REFRESH_RETRY_SECONDS)

    def _ensure_build(
        self,
        *,
        mode: str,
        reason: str | None = None,
    ) -> asyncio.Task[DependencyIndexSnapshot]:
        # A fenced waiter can wake after shutdown cancels the older scan. It
        # must not start another build while continuing its existing get().
        if self._closed:
            raise RuntimeError("dependency_index_shutdown")
        task = self._build_task
        if task is not None and not task.done():
            if mode != "background_refresh":
                self._build_joined_in_call = True
            return task
        self._build_joined_in_call = False
        if reason:
            self._invalidation_reason = reason
        self._build_mode = mode
        if mode == "background_refresh":
            self._background_refresh_started_at = _utc_now()
        # The new build has not read any source yet, so its read is guaranteed
        # to begin at or after the epoch in force right now.
        self._build_scan_epoch = None
        task = asyncio.create_task(self._build(mode), name="dependency-index-build")
        self._build_task = task
        task.add_done_callback(self._consume_background_result)
        return task

    @staticmethod
    def _consume_background_result(task: asyncio.Task[DependencyIndexSnapshot]) -> None:
        # Retrieve the result even when no foreground caller awaits a soft refresh.
        # Awaiters can still observe the same result or exception.
        if task.cancelled():
            return
        try:
            task.exception()
        except (asyncio.CancelledError, Exception):
            pass

    async def _build(self, mode: str) -> DependencyIndexSnapshot:
        build_started = time.perf_counter()
        self._build_started_at = _utc_now()
        self._last_build_failure_category = None
        METRICS.record_dependency_index_build()
        try:
            deadline = time.monotonic() + BUILD_TIMEOUT_SECONDS
            scope = (
                self.build_scope(deadline)
                if self.build_scope is not None
                else nullcontext(None)
            )
            async with asyncio.timeout(BUILD_TIMEOUT_SECONDS):
                with scope as require_current:
                    return await self._build_snapshot(build_started, require_current, mode)
        except asyncio.CancelledError:
            self._last_build_failure_category = "cancelled"
            self._last_refresh_failure_category = "cancelled"
            self._build_completed_at = _utc_now()
            raise
        except Exception as exc:
            METRICS.record_dependency_index_failure()
            category = _failure_category(exc)
            self._last_build_failure_category = category
            self._last_refresh_failure_category = category
            self._build_completed_at = _utc_now()
            raise
        finally:
            if mode == "background_refresh":
                self._last_refresh_completed_at = _utc_now()
            self._build_mode = None
            self._build_scan_epoch = None

    async def _build_snapshot(
        self, build_started: float, require_current: Callable[[], None] | None,
        mode: str = "initial",
    ) -> DependencyIndexSnapshot:
        # HAMCP-191 D4: one identity record per build, bound for the scan and
        # published with the snapshot it produced.
        registry = ReferenceMarkerRegistry()
        with bind_sanitizer_registry(registry):
            return await self._build_bound_snapshot(
                build_started, require_current, registry, mode
            )

    async def _build_bound_snapshot(
        self,
        build_started: float,
        require_current: Callable[[], None] | None,
        registry: ReferenceMarkerRegistry,
        mode: str = "initial",
    ) -> DependencyIndexSnapshot:
        # The epoch is captured immediately before the source read, so a
        # fence opened after this point is provably not covered by it.
        source_epoch = self._source_epoch
        self._build_scan_epoch = source_epoch
        scan = await self.provider.scan()
        # R1-06: a lapsed build authority or changed Core semantics fails as
        # that (immediate retry), never as an unread dashboard phase.
        if require_current is not None:
            require_current()
        if not semantic_evidence_current(scan.semantic_evidence, scan.home_assistant_version):
            raise DependencyFenceError("core_semantic_authority_changed")
        # HAMCP-801/804 S3: only a background refresh no in-call read joined
        # is withheld, and only while the generation it would replace is still
        # usable (R1-01). In-call builds (first, explicit, hard-expired,
        # invalidated, fenced) publish with their existing disclosure.
        if (
            mode == "background_refresh"
            and not self._build_joined_in_call
            and self.snapshot is not None
            and self._is_usable(self._age())
        ):
            withheld = withheld_refresh(scan.global_sources, self.snapshot.global_sources)
            if withheld is not None:
                self._withheld_refresh_count += 1
                self._last_withheld_refresh = {**withheld, "withheld_at": _utc_now()}
                self._withheld_at_monotonic = time.monotonic()
                raise DependencyRefreshWithheld("dashboard phase read nothing")
        next_generation = self.generation + 1
        findings = sorted(scan.findings, key=lambda item: item.evidence_id)[: self.max_edges]
        findings_truncated = len(scan.findings) > self.max_edges
        profiles = sorted(
            scan.automation_action_profiles,
            key=lambda item: (
                item.source_entity_id or "",
                item.source_id,
            ),
        )[:MAX_AUTOMATION_ACTION_PROFILES]
        profiles_truncated = (
            len(scan.automation_action_profiles)
            > MAX_AUTOMATION_ACTION_PROFILES
        )
        read_failures = sorted(
            scan.automation_read_failures,
            key=lambda item: (
                item.source_entity_id or "",
                item.source_id,
                item.reason_code,
            ),
        )[:MAX_AUTOMATION_READ_FAILURES]
        read_failures_truncated = (
            len(scan.automation_read_failures)
            > MAX_AUTOMATION_READ_FAILURES
        )
        ordered_dynamic_references = sorted(
            scan.dynamic_references,
            key=_dynamic_reference_sort_key,
        )
        dynamic_references = ordered_dynamic_references[
            :MAX_DYNAMIC_REFERENCES
        ]
        dynamic_reference_overflow = ordered_dynamic_references[
            MAX_DYNAMIC_REFERENCES:
        ]
        dynamic_references_truncated = bool(
            dynamic_reference_overflow
        )
        dynamic_reference_overflow_count = len(
            dynamic_reference_overflow
        )
        dynamic_reference_overflow_fingerprint = (
            _dynamic_reference_overflow_fingerprint(
                dynamic_reference_overflow
            )
        )
        ordered_obligations = sorted(
            scan.obligations,
            key=_obligation_sort_key,
        )
        obligation_overflow: list[DependencyObligation] = []
        if len(ordered_obligations) > MAX_DEPENDENCY_OBLIGATIONS:
            # Reserve one retained terminal that explicitly prevents an
            # overflow from looking like complete absence.
            obligation_overflow = ordered_obligations[
                MAX_DEPENDENCY_OBLIGATIONS - 1:
            ]
            obligations = ordered_obligations[
                :MAX_DEPENDENCY_OBLIGATIONS - 1
            ]
        else:
            obligations = ordered_obligations
        obligations_truncated = bool(obligation_overflow)
        obligation_overflow_count = len(obligation_overflow)
        obligation_overflow_fingerprint = (
            _obligation_overflow_fingerprint(obligation_overflow)
        )
        if obligations_truncated:
            obligations.append(
                make_coverage_failure_obligation(
                    source_type="automation",
                    source_id="dependency_index",
                    source_entity_id=None,
                    config_path="$",
                    relation="other_structured_reference",
                    reason_code="dependency_obligation_index_overflow",
                    configuration_fingerprint=(
                        obligation_overflow_fingerprint
                    ),
                    limit_exceeded=True,
                )
            )
        coverage = list(scan.coverage)
        if (
            findings_truncated
            or profiles_truncated
            or read_failures_truncated
            or dynamic_references_truncated
            or obligations_truncated
        ):
            METRICS.record_dependency_truncation()
            # HAMCP-227: any truncation keeps automation partial, as before,
            # and every other source with dropped evidence is partial too.
            truncated_sources = {"automation"} | {
                item.source_type
                for item in (
                    *sorted(scan.findings, key=lambda item: item.evidence_id)[self.max_edges:],
                    *dynamic_reference_overflow,
                    *obligation_overflow,
                )
            }
            coverage = [
                replace(
                    item,
                    completeness=(
                        "partial"
                        if item.source_type in truncated_sources
                        and item.completeness == "complete"
                        else item.completeness
                    ),
                    warnings=(
                        [
                            *item.warnings,
                            f"{item.source_type.capitalize()} dependency evidence exceeded the bounded index payload.",
                        ]
                        if item.source_type in truncated_sources
                        else list(item.warnings)
                    ),
                )
                for item in coverage
            ]
        fingerprint = snapshot_fingerprint(
            findings,
            coverage,
            next_generation,
            profiles,
            read_failures,
            dynamic_references=dynamic_references,
            dynamic_reference_overflow_count=(
                dynamic_reference_overflow_count
            ),
            dynamic_reference_overflow_fingerprint=(
                dynamic_reference_overflow_fingerprint
            ),
            label_membership_fingerprints=(
                scan.label_membership_fingerprints
            ),
            label_membership_complete=(
                scan.label_membership_complete
            ),
            label_membership_truncated=(
                scan.label_membership_truncated
            ),
            label_registry_complete=(
                scan.label_registry_complete
            ),
            label_selector_authority=(
                scan.label_selector_authority
            ),
            obligations=obligations,
            obligation_overflow_count=obligation_overflow_count,
            obligation_overflow_fingerprint=(
                obligation_overflow_fingerprint
            ),
            obligation_ledger_model=scan.obligation_ledger_model,
            home_assistant_version=scan.home_assistant_version,
            semantic_evidence=scan.semantic_evidence,
            home_assistant_version_status=(
                scan.home_assistant_version_status
            ),
        )
        build_duration_ms = (time.perf_counter() - build_started) * 1000
        replacement = DependencyIndexSnapshot(
            fingerprint=fingerprint,
            generation=next_generation,
            built_at_monotonic=time.monotonic(),
            built_at=_utc_now(),
            findings=tuple(findings),
            dynamic_references=tuple(dynamic_references),
            target_metadata=scan.target_metadata,
            coverage=tuple(coverage),
            build_duration_ms=build_duration_ms,
            build_profile=dict(scan.profile),
            automation_action_profiles=tuple(profiles),
            automation_read_failures=tuple(read_failures),
            dynamic_reference_overflow_count=(
                dynamic_reference_overflow_count
            ),
            dynamic_reference_overflow_fingerprint=(
                dynamic_reference_overflow_fingerprint
            ),
            label_memberships=dict(scan.label_memberships),
            label_membership_fingerprints=dict(
                scan.label_membership_fingerprints
            ),
            label_membership_complete=dict(
                scan.label_membership_complete
            ),
            label_membership_truncated=tuple(
                scan.label_membership_truncated
            ),
            label_registry_complete=bool(
                scan.label_registry_complete
            ),
            label_selector_authority=dict(
                scan.label_selector_authority
            ),
            obligations=tuple(obligations),
            obligation_overflow_count=(
                obligation_overflow_count
            ),
            obligation_overflow_fingerprint=(
                obligation_overflow_fingerprint
            ),
            obligation_ledger_model=scan.obligation_ledger_model,
            home_assistant_version=scan.home_assistant_version,
            home_assistant_version_status=(
                scan.home_assistant_version_status
            ),
            source_epoch=source_epoch,
            semantic_evidence=scan.semantic_evidence,
            script_diagnostics=(scan.script_diagnostics.visible() if scan.script_diagnostics is not None else None),
            global_sources=scan.global_sources,
            state_trigger_values=tuple(scan.state_trigger_values),
            expand_snapshot_evidence=scan.expand_snapshot_evidence,
            service_references=scan.service_references,
            target_references=scan.target_references,
            sanitizer_registry=registry,
        )
        # Revalidate after the last read and all parsing, before publishing.
        # The synchronous publication keeps the existing invalidation/fence
        # checks below: a pre-invalidation scan cannot become current.
        if require_current is not None:
            require_current()
        if not semantic_evidence_current(scan.semantic_evidence, scan.home_assistant_version):
            raise DependencyFenceError("core_semantic_authority_changed")
        # Publish the complete replacement atomically after every build step.
        self.snapshot = replacement
        self.generation = next_generation
        # An invalidation raised after this build began reading describes
        # configuration this build never saw, so completing must not clear
        # it.  Only a read that began at or after the invalidation may.
        if self._invalidation_epoch <= source_epoch:
            self.invalidated = False
            self._invalidation_reason = "within_ttl"
        self._build_completed_at = _utc_now()
        self._last_refresh_completed_at = self._build_completed_at
        self._last_refresh_failure_category = None
        self._withheld_at_monotonic = None
        METRICS.set_dependency_index_state(
            source_count=len(coverage),
            edge_count=len(findings),
            unresolved_count=len(scan.dynamic_references),
            built_at=replacement.built_at,
        )
        return replacement

    async def shutdown(self) -> None:
        self._closed = True
        task = self._build_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def invalidate(self, reason: str = "configuration_changed") -> None:
        self.invalidated = True
        self._invalidation_reason = reason
        self._source_epoch += 1
        self._invalidation_epoch = self._source_epoch
        METRICS.record_dependency_invalidation()

    def active_identity(self) -> dict[str, object]:
        """Return committed identity without building or refreshing it."""

        age = self._age()
        usable = self._is_usable(age)
        current = self._is_current(age)
        return {
            "generation": self.snapshot.generation if self.snapshot else 0,
            "fingerprint": self.snapshot.fingerprint if self.snapshot else None,
            # Compatibility: cursor validity means usable within the hard bound.
            "valid": usable,
            "current": current,
            "cursor_usable": usable,
            "invalidated": self.invalidated,
            "build_state": self._build_state(age),
            "validity_reason": self._validity_reason(age),
            "freshness": self._freshness(age),
            "evidence_stale": bool(usable and not current),
            "evidence_age_seconds": round(age, 3) if age is not None else None,
        }

    def _build_state(self, age: float | None) -> str:
        building = self._build_task is not None and not self._build_task.done()
        if building:
            if self._build_mode == "background_refresh" and self._is_usable(age):
                return "stale_refreshing"
            return "building"
        if self.snapshot is None:
            return "failed_without_index" if self._last_build_failure_category else "unbuilt"
        if self.invalidated:
            return "invalidated"
        if age is not None and age >= self.hard_ttl_seconds:
            return "hard_expired"
        if age is not None and age >= self.soft_ttl_seconds:
            if self._last_refresh_failure_category:
                return "refresh_failed_stale_available"
            return "stale_available"
        return "valid"

    def _freshness(self, age: float | None) -> str:
        if self.snapshot is None:
            return "unavailable"
        if self.invalidated:
            return "invalidated"
        if age is not None and age >= self.hard_ttl_seconds:
            return "hard_expired"
        if age is not None and age >= self.soft_ttl_seconds:
            return "stale_within_hard_ttl"
        return "current"

    def _validity_reason(self, age: float | None) -> str:
        state = self._build_state(age)
        if state == "valid":
            return "within_ttl"
        if state in {"stale_refreshing", "stale_available", "refresh_failed_stale_available", "hard_expired"}:
            return "age_expired"
        if state == "failed_without_index":
            return "build_failed"
        if state == "unbuilt":
            return "process_restart"
        return self._invalidation_reason

    @staticmethod
    def _expiry(built_at: str | None, seconds: float) -> str | None:
        if not built_at:
            return None
        return (datetime.fromisoformat(built_at) + timedelta(seconds=seconds)).isoformat()

    def evidence_metadata(self, snapshot: DependencyIndexSnapshot) -> dict[str, Any]:
        age = self._age(snapshot)
        current = bool(
            snapshot is self.snapshot and self._is_current(age)
        )
        usable = bool(
            snapshot is self.snapshot and self._is_usable(age)
        )
        return {
            "build_state": self._build_state(age),
            "validity_reason": self._validity_reason(age),
            "freshness": self._freshness(age),
            "soft_ttl_seconds": self.soft_ttl_seconds,
            "hard_ttl_seconds": self.hard_ttl_seconds,
            "soft_expires_at": self._expiry(snapshot.built_at, self.soft_ttl_seconds),
            "hard_expires_at": self._expiry(snapshot.built_at, self.hard_ttl_seconds),
            "background_refresh_active": bool(
                self._build_task is not None
                and not self._build_task.done()
                and self._build_mode == "background_refresh"
            ),
            "background_refresh_started_at": self._background_refresh_started_at,
            "last_refresh_completed_at": self._last_refresh_completed_at,
            "last_refresh_failure_category": self._last_refresh_failure_category,
            "serving_previous_generation": bool(usable and not current),
            "evidence_stale": bool(usable and not current),
            "evidence_age_seconds": round(age, 3) if age is not None else None,
            "maximum_evidence_age_seconds": self.hard_ttl_seconds,
        }

    def health(self) -> dict[str, Any]:
        age = self._age()
        state = self._build_state(age)
        built_at = self.snapshot.built_at if self.snapshot else None
        return {
            "configured": True,
            "build_state": state,
            "validity_reason": self._validity_reason(age),
            "freshness": self._freshness(age),
            "ttl_seconds": self.soft_ttl_seconds,
            "soft_ttl_seconds": self.soft_ttl_seconds,
            "hard_ttl_seconds": self.hard_ttl_seconds,
            "generation": self.snapshot.generation if self.snapshot else 0,
            "fingerprint": self.snapshot.fingerprint[:12] if self.snapshot else None,
            "built_at": built_at,
            "expires_at": self._expiry(built_at, self.soft_ttl_seconds),
            "soft_expires_at": self._expiry(built_at, self.soft_ttl_seconds),
            "hard_expires_at": self._expiry(built_at, self.hard_ttl_seconds),
            "age_seconds": round(age, 3) if age is not None else None,
            "valid": self._is_usable(age),
            "invalidated": self.invalidated,
            "build_started_at": self._build_started_at,
            "build_completed_at": self._build_completed_at,
            "build_duration_ms": round(self.snapshot.build_duration_ms, 3) if self.snapshot else None,
            "last_build_failure_category": self._last_build_failure_category,
            "build_progress": (
                {"phase": "network_inventory", "shared_callers": True}
                if state in {"building", "stale_refreshing"}
                else None
            ),
            "last_build_profile": dict(self.snapshot.build_profile) if self.snapshot else None,
            "background_refresh_active": bool(
                self._build_task is not None
                and not self._build_task.done()
                and self._build_mode == "background_refresh"
            ),
            "background_refresh_started_at": self._background_refresh_started_at,
            "last_refresh_completed_at": self._last_refresh_completed_at,
            "last_refresh_failure_category": self._last_refresh_failure_category,
            # HAMCP-801/804 S3: refreshes withheld because their dashboard
            # phase read nothing; counts and closed reasons only.
            "withheld_refresh_count": self._withheld_refresh_count,
            "last_withheld_refresh": (dict(self._last_withheld_refresh)
                                      if self._last_withheld_refresh is not None else None),
            # E1-C4: the bounded bulk pool, counts only.
            "bulk_executor": BULK_EXECUTOR.stats(),
            "serving_previous_generation": state in {
                "stale_refreshing", "stale_available", "refresh_failed_stale_available"
            },
            "evidence_stale": self._freshness(age) == "stale_within_hard_ttl",
            "evidence_age_seconds": round(age, 3) if age is not None else None,
            "maximum_evidence_age_seconds": self.hard_ttl_seconds,
            "prewarm_state": self._prewarm_state,
            "prewarm_started_at": self._prewarm_started_at,
            "prewarm_completed_at": self._prewarm_completed_at,
            "prewarm_failure_category": self._prewarm_failure_category,
            "prewarm_attempt_count": self._prewarm_attempt_count,
            "next_prewarm_retry_at": self._next_prewarm_retry_at,
        }


#: HAMCP-619: the entities one membership query resolves (the target and its
#: group and template intermediates), as ``MAX_INDIRECT_RESULTS``.
MAX_TARGET_QUERY_ENTITIES = 500


def _area_keys(membership: TargetMembership, area_id: str | None, keys: set) -> None:
    if not area_id:
        return
    keys.add(("area", area_id))
    area = membership.areas.get(area_id)
    if area is not None:
        keys.update(("label", label) for label in area.labels)
        if area.floor_id:
            keys.add(("floor", area.floor_id))


def target_keys(
    membership: TargetMembership, entity_id: str, *, exclude: bool = False
) -> frozenset[tuple[str, str]]:
    """The device, area, floor and label selections whose call reaches ``entity_id``.

    HAMCP-619, Core 2026.12.2 ``_async_extract_referenced_entity_ids`` for a
    service call (``primary_entities_only``), inverted per entity:

    * a label reaches its entities unless hidden (category and disabled kept);
    * a device, or a labeled device, reaches its and its direct children's
      enabled entities that are not hidden and have no ``entity_category``;
    * an area (or a floor's or a labeled area) reaches entities with that own
      area that are not hidden and have no ``entity_category``, and the
      enabled ones with no own area whose device's effective area it is (a
      child device with no area takes its parent's).

    ``exclude`` resolves an exclude block, which keeps hidden and category
    entities.  An entity not in the entity registry is reached by none.
    """

    member = membership.entities.get(entity_id)
    if member is None:
        return frozenset()
    keys: set[tuple[str, str]] = set()
    included = exclude or (not member.hidden and member.primary)
    if exclude or not member.hidden:
        keys.update(("label", label) for label in member.labels)
    device = membership.devices.get(member.device_id) if member.device_id else None
    parent = (
        membership.devices.get(device.parent_device_id)
        if device is not None and device.parent_device_id
        else None
    )
    if member.device_id and included and not member.disabled:
        keys.add(("device", member.device_id))
        if device is not None:
            keys.update(("label", label) for label in device.labels)
            if device.parent_device_id:
                keys.add(("device", device.parent_device_id))
                if parent is not None:
                    keys.update(("label", label) for label in parent.labels)
    if member.area_id:
        if included:
            _area_keys(membership, member.area_id, keys)
    elif device is not None and included and not member.disabled:
        area_id = device.area_id
        if area_id is None and parent is not None and parent.parent_device_id is None:
            area_id = parent.area_id
        _area_keys(membership, area_id, keys)
    return frozenset(keys)


def target_query_entities(
    findings, target: str, *, include_indirect: bool, max_depth: int
) -> tuple[str, ...]:
    """The target and, when indirect, its group and template intermediates.

    HAMCP-619: the same intermediates ``traverse_indirect_dependencies``
    walks, so a membership finding for an intermediate reaches the indirect
    result as any other finding does.  Bounded by ``MAX_TARGET_QUERY_ENTITIES``.
    """

    entities = [target]
    if not include_indirect:
        return tuple(entities)
    seen = {target}
    frontier = [target]
    for _ in range(max(0, max_depth)):
        current = set(frontier)
        frontier = []
        for item in findings:
            if (
                item.target_entity_id in current
                and item.source_type in {"group", "template"}
                and item.source_entity_id
            ):
                intermediate = item.source_entity_id.lower()
                if intermediate in seen:
                    continue
                if len(entities) >= MAX_TARGET_QUERY_ENTITIES:
                    return tuple(entities)
                seen.add(intermediate)
                entities.append(intermediate)
                frontier.append(intermediate)
        if not frontier:
            break
    return tuple(entities)


def target_membership_findings(
    references: TargetReferences | None, entity_ids, *, step_visible=None
) -> list[DependencyFinding]:
    """Query-time findings: each step whose literal target reaches an entity.

    HAMCP-619 (E4a F): membership is resolved per query from the snapshot's
    registry fields, so the findings never enter ``snapshot.findings`` or the
    snapshot fingerprint.  A step reaches an entity when one of its
    selections is among ``target_keys`` and none of its excludes is among the
    exclude-mode keys or the entity itself.  Exclude group expansion is not
    resolved.  One finding per step and matched selection; ``step_visible``
    withholds the steps of a read whose authority was withdrawn.
    """

    if references is None or not references.steps:
        return []
    findings: list[DependencyFinding] = []
    for entity_id in entity_ids:
        keys = target_keys(references.membership, entity_id)
        if not keys:
            continue
        candidates = sorted({
            index for key in keys for index in references.by_key.get(key, ())
        })
        excluded: frozenset[tuple[str, str]] | None = None
        for index in candidates:
            step = references.steps[index]
            if step_visible is not None and not step_visible(step):
                continue
            if step.excludes:
                if excluded is None:
                    excluded = target_keys(references.membership, entity_id, exclude=True) | {
                        ("entity", entity_id)
                    }
                if any(
                    (kind, item.lower() if kind == "entity" else item) in excluded
                    for kind, item in step.excludes
                ):
                    continue
            for kind, item in step.selections:
                if (kind, item) not in keys:
                    continue
                digest = hashlib.sha256(
                    "|".join(
                        (step.source_type, step.source_id, step.config_path, kind, item, entity_id)
                    ).encode()
                ).hexdigest()[:24]
                findings.append(DependencyFinding(
                    evidence_id="tgt_" + digest,
                    target_entity_id=entity_id,
                    source_type=step.source_type,
                    source_id=step.source_id,
                    source_entity_id=step.source_entity_id,
                    source_name=step.source_name,
                    relation=f"target_{kind}_member",
                    config_path=step.config_path,
                    match_type="target_membership",
                    evidence_summary=f"Service call {kind} target reaches this entity.",
                ))
    return findings


#: HAMCP-619: unknown target ids listed per kind in a coverage row or note.
MAX_TARGET_UNKNOWN_IDS = 20
_TARGET_ID_TEXT = re.compile(r"[A-Za-z0-9_-]{1,64}\Z", re.ASCII)


def target_step_visible(withheld: frozenset[str], reader: frozenset[str] | None = None):
    """Whether a step's read may lend it current authority.

    A YAML step is withheld while its YAML source type's read is withheld.
    ``reader`` holds the scripts the current script reader analysed, or is
    ``None`` where the reader's targets are not used or its authority was
    withdrawn: a ``script_reader`` step is then withheld.  A YAML script the
    current reader analysed is the reader's, as in ``partition_findings``.
    """

    def visible(step) -> bool:
        if step.origin == "script_reader":
            return reader is not None
        if step.origin != "yaml":
            return True
        if step.source_type in withheld:
            return False
        return not (reader and step.source_type == "script" and step.source_id in reader)

    return visible


def target_reference_summary(
    references: TargetReferences,
    requested,
    *,
    withheld: frozenset[str] = frozenset(),
    reader_scripts: int = 0,
    reader: frozenset[str] | None = None,
    dashboard_documents: int | None = 0,
) -> dict[str, Any]:
    """The counts and reasons behind the target coverage row and note.

    HAMCP-619.  Only steps whose source type is requested and whose read is
    not withheld count (``target_step_visible`` with ``reader``).  ``reasons``
    names what keeps the read partial: a registry not read (its kind and
    status, such as a failed read, which is not re-sent in the build, are
    named in the warning), a dynamic target,
    a walk gap, a device id no listed device has, a withheld YAML read,
    ``reader_scripts`` script-reader scripts whose targets the caller does
    not use, or, when dashboards are requested, dashboard card actions, which
    are not read for targets (Q-B4-3; HAMCP-771 in 2.19).
    ``dashboard_documents`` is the number of dashboard documents read, or
    ``None`` when that read was not complete; only ``0`` proves no card
    action exists.  An unknown area, floor or label id matches nothing in Core
    either, so it is listed but is not a reason.  Unknown ids are listed up to
    ``MAX_TARGET_UNKNOWN_IDS`` per kind when they are plain identifiers, and
    counted in full.
    """

    visible = target_step_visible(withheld, reader)
    steps = [
        item for item in references.steps
        if item.source_type in requested and visible(item)
    ]
    selections: dict[str, set[str]] = {kind: set() for kind in ("device", "area", "floor", "label")}
    for item in steps:
        for kind, value in item.selections:
            selections[kind].add(value)
    registries = references.registries
    membership = references.membership
    known = {
        "device": membership.devices, "area": membership.areas,
        "floor": membership.floors, "label": membership.labels,
    }
    unread = sorted(
        kind for kind, values in selections.items()
        if values and registries.get(kind) != "read"
    )
    if any(selections.values()) and registries.get("entity") != "read":
        unread.insert(0, "entity")
    unknown = {
        kind: sorted(value for value in values if value not in known[kind])
        for kind, values in selections.items()
        if registries.get(kind) == "read"
    }
    dynamic = sum(1 for item in steps if item.dynamic)
    yaml_withheld = sorted(
        source_type for source_type in withheld
        if source_type in requested
        and references.documents.get(f"yaml_{source_type}", 0)
    )
    reasons = []
    if unread:
        reasons.append("target_registry_not_read")
    if dynamic:
        reasons.append("dynamic_target")
    if references.gaps:
        reasons.append("target_walk_gap")
    if unknown.get("device"):
        reasons.append("unknown_device_target")
    if yaml_withheld:
        reasons.append("yaml_targets_withheld")
    if "script" in requested and reader_scripts:
        reasons.append("script_targets_not_read")
    dashboards = dashboard_documents if "dashboard" in requested else 0
    if dashboards != 0:
        reasons.append("dashboard_action_targets_not_read")
    return {
        "steps": len(steps),
        "dynamic_steps": dynamic,
        "selections": {kind: len(values) for kind, values in selections.items()},
        "unread_registries": unread,
        "unread_statuses": {kind: registries.get(kind) or "not_read" for kind in unread},
        "unknown": {kind: len(values) for kind, values in unknown.items()},
        "unknown_ids": {
            kind: [value for value in values if _TARGET_ID_TEXT.match(value)][:MAX_TARGET_UNKNOWN_IDS]
            for kind, values in unknown.items()
            if values
        },
        "gaps": dict(sorted(references.gaps.items())),
        "yaml_withheld": yaml_withheld,
        "reader_scripts": reader_scripts if "script" in requested else 0,
        "dashboard_documents": dashboards,
        "reasons": reasons,
    }


_TARGET_REASON_WARNINGS = {
    "target_registry_not_read": "A registry these targets resolve by was not read ({unread}); a target through it can reach an entity with no finding.",
    "dynamic_target": "{dynamic_steps} service calls have a templated or malformed target, which is never rendered.",
    "target_walk_gap": "The action walk stopped early ({gaps}); a target past it is not read.",
    # R1-M1: the device list carries no pre-migration composite id, which Core
    # still resolves to its split devices.  Resolving one is HAMCP-786 (2.19).
    "unknown_device_target": "A device target names a device id the device registry list does not have: a missing device, or a pre-migration composite id that Core still resolves to its split devices. This read cannot tell them apart.",
    "yaml_targets_withheld": "YAML {yaml_withheld} targets are withheld: the YAML read's authority changed.",
    "script_targets_not_read": "Targets in the {reader_scripts} scripts the script reader supplies are not read.",
    "dashboard_action_targets_not_read": "Dashboard card actions are not read for targets ({dashboards}); a card action through a device, area, floor or label can reach this entity with no finding.",
}


def target_withheld_yaml(global_sources) -> frozenset[str]:
    """The YAML source types whose visible read is unavailable (HAMCP-619)."""

    return frozenset(
        source_type for source_type in ("template", "script")
        if global_sources is None
        or (row := global_sources.coverage_for(source_type)) is None
        or row.completeness == "unavailable"
    )


def target_dashboard_documents(global_sources) -> int | None:
    """Dashboard documents read, or ``None`` when the read was not complete.

    HAMCP-619 (Q-B4-3).  The dashboard partition keeps entity references only,
    not card actions, so any document read may hold an action that targets a
    device, area, floor or label.  ``0`` from a complete read (no dashboard, or
    only an auto-generated default) is the one proof that none exists.
    """

    row = global_sources.coverage_for("dashboard") if global_sources is not None else None
    if row is None or row.completeness != "complete":
        return None
    documents = global_sources.profile.get("dashboard", {}).get("successful_documents")
    return documents if type(documents) is int and documents >= 0 else None


def target_reader_ids(snapshot) -> frozenset[str] | None:
    """The scripts the current script reader analysed, whose targets it read.

    HAMCP-619: ``None`` when there is no reader, its authority was withdrawn
    (a withdrawn view carries no targets) or the build read no targets.
    """

    scripts = getattr(snapshot, "script_diagnostics", None)
    scripts = scripts.visible() if scripts is not None else None
    if scripts is None or scripts.target_references is None:
        return None
    return frozenset(item for item, _ in scripts.source_providers)


def target_reader_scripts(snapshot) -> int:
    """The scripts the current script reader supplies, for a caller not using their targets."""

    scripts = getattr(snapshot, "script_diagnostics", None)
    scripts = scripts.visible() if scripts is not None else None
    if scripts is None or scripts.coverage is None or scripts.coverage.completeness == "unavailable":
        return 0
    return len(scripts.source_providers)


def target_summary_warnings(summary: dict[str, Any]) -> list[str]:
    """Coverage warnings for a ``target_reference_summary``, at most ten."""

    values = {
        "unread": ", ".join(
            f"{kind} {summary['unread_statuses'][kind].replace('_', ' ')}"
            for kind in summary["unread_registries"]
        ),
        "dynamic_steps": summary["dynamic_steps"],
        "gaps": ", ".join(f"{code} {count}" for code, count in summary["gaps"].items()),
        "yaml_withheld": " and ".join(summary["yaml_withheld"]),
        "reader_scripts": summary["reader_scripts"],
        "dashboards": (
            "dashboard read not complete" if summary["dashboard_documents"] is None
            else f"{summary['dashboard_documents']} dashboards read"
        ),
    }
    selections = summary["selections"]
    warnings = [
        f"{summary['steps']} service calls with targets read: {selections['device']} device, "
        f"{selections['area']} area, {selections['floor']} floor and {selections['label']} label ids."
    ]
    warnings.extend(
        _TARGET_REASON_WARNINGS[reason].format(**values) for reason in summary["reasons"]
    )
    for kind, ids in summary["unknown_ids"].items():
        warnings.append(f"Unknown {kind} ids ({summary['unknown'][kind]}): {', '.join(ids)}")
    return warnings[:10]
