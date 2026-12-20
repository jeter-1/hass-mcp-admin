"""HAMCP-809 (2.19.0 A2 d): native add-on update through the gateway.

An update plan binds the installed and latest versions Supervisor reported
(as of its last store refresh; Engineering never reloads the store). Apply
refuses on drift before anything is sent, takes an add-on-only backup
through Core's ``backup/generate`` first, waits for it, and only then sends
one ``POST /store/addons/{slug}/update`` with ``backup: false`` and
``background: false``. Read-back compares four versions. Rollback is by
hand: no restore is reachable. Synthetic Supervisor and Core fixtures only.
"""

from __future__ import annotations

import inspect
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.governance import (  # noqa: E402
    operational_lifecycle as lifecycle_module,
)
from ha_mcp_engineering.governance.operational import (  # noqa: E402
    OperationalGatewayError,
)
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    ADDON_UPDATE_BACKUP_WAIT_SECONDS,
    MANUAL_RESTORE_TEXT,
    UNBOUND_TARGET_WINDOW_TEXT,
    LifecycleGatewayError,
    OperationalLifecycleGateway,
)
from ha_mcp_engineering.providers import native_operational  # noqa: E402
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    BACKUP_AGENT_CORE,
    BACKUP_AGENT_SUPERVISED,
    NativeAddonBackupResult,
    NativeBackupInputs,
    NativeOperationalError,
    NativeOperationalProvider,
    addon_backup_payload,
)
from ha_mcp_engineering.providers.supervisor_self import (  # noqa: E402
    SelfAddonIdentityError,
)

from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    SELF,
    UPSTREAM_HOST,
    UPSTREAM_SLUG,
    FakeSupervisor,
    info,
    run,
)


SLUG = "core_vlc"
SYNTHETIC_PASSWORD = "synthetic-hamcp809-backup-key"


def record(*, version="1.0.0", latest="1.1.0", available=True, **changes):
    item = info(SLUG, version=version, state="started")
    item["version_latest"] = latest
    item["update_available"] = available
    item.update(changes)
    return item


class UpdatingSupervisor(FakeSupervisor):
    """An update POST installs ``install`` (default: the latest version)."""

    def __init__(self, addons=None) -> None:
        super().__init__(addons)
        self.install: str | None = None
        self.update_installs = True

    async def __call__(self, request):
        result = await super().__call__(request)
        if (
            request.method == "POST"
            and request.route_key == "update"
            and self.post_failure is None
            and self.update_installs
        ):
            item = self.addons[request.values[0]]
            item["version"] = self.install or item["version_latest"]
            item["update_available"] = False
        return result


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


def backup_details(backup_id="synthetic-backup-1", **changes):
    """A synthetic Core 2026.12.0 ``backup/details`` answer (ManagerBackup)."""

    backup = {
        "addons": [{"name": "Synthetic VLC", "slug": SLUG, "version": "1.0.0"}],
        "agents": {BACKUP_AGENT_SUPERVISED: {"protected": True, "size": 1024}},
        "backup_id": backup_id,
        "date": "2026-12-01T00:00:00+00:00",
        "database_included": False,
        "extra_metadata": {},
        "failed_addons": [],
        "failed_agent_ids": [],
        "failed_folders": [],
        "folders": [],
        "homeassistant_included": False,
        "homeassistant_version": None,
        "name": "Engineering pre-update core_vlc",
        "with_automatic_settings": False,
    }
    backup.update(changes)
    return {"agent_errors": {}, "agent_error_translations": {}, "backup": backup}


class DetailsSocket:
    """Answers ``backup/details`` only; the real provider normalizes it."""

    def __init__(self, native: "FakeNative") -> None:
        self.native = native

    async def command(self, payload):
        self.native.events.append("backup:details")
        self.native.details_requests.append(payload)
        if self.native.details_failure is not None:
            raise self.native.details_failure
        assert payload["type"] == "backup/details"
        return self.native.details


class FakeNative:
    """Core's backup reads and the one add-on backup send."""

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.details = backup_details()
        self.details_failure: Exception | None = None
        self.details_requests: list[dict] = []
        self.inputs = NativeBackupInputs(
            agent_id=BACKUP_AGENT_SUPERVISED, password=SYNTHETIC_PASSWORD
        )
        self.read_failure: NativeOperationalError | None = None
        self.send_failure: NativeOperationalError | None = None
        self.sent: list[tuple[str, str]] = []
        self.on_send = None

    async def read_backup_inputs(self):
        self.events.append("backup:inputs")
        if self.read_failure is not None:
            raise self.read_failure
        return self.inputs

    async def create_addon_backup(self, name, slug, *, before_dispatch, inputs):
        assert inputs is self.inputs
        # Like the provider's _send, an awaitable hook is awaited.
        prepared = before_dispatch()
        if inspect.isawaitable(prepared):
            await prepared
        self.events.append("backup:send")
        if self.send_failure is not None:
            raise self.send_failure
        self.sent.append((name, slug))
        if self.on_send is not None:
            self.on_send()
        return NativeAddonBackupResult(operation_id="synthetic-job-1", name=name)

    async def read_addon_backup_contents(self, backup_id, slug):
        # A2-R1-01: the real normalization runs on the scripted answer.
        return await NativeOperationalProvider(
            DetailsSocket(self)
        ).read_addon_backup_contents(backup_id, slug)


class FakeBackups:
    """Core's backup inventory; ``verdicts`` script the read-back."""

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.operation_state = "idle"
        self.verdicts: list[str] = ["verified"]
        self.verify_calls: list[dict] = []
        self.inventory_failure: OperationalGatewayError | None = None

    async def read_inventory(self):
        self.events.append("backup:inventory")
        if self.inventory_failure is not None:
            raise self.inventory_failure
        return {
            "backups": [{"backup_id": "old-backup", "name": "Old"}],
            "operation_state": self.operation_state,
        }

    async def verify_full_backup(self, **kwargs):
        self.events.append("backup:verify")
        self.verify_calls.append(kwargs)
        status = self.verdicts.pop(0) if len(self.verdicts) > 1 else self.verdicts[0]
        if status == "unreadable":
            raise OperationalGatewayError("provider_unavailable")
        evidence = {"provider_operation_id": kwargs.get("operation_id")}
        if status == "verified":
            evidence["backup_id"] = "synthetic-backup-1"
        return {"status": status, "mismatch_fields": [], "evidence": evidence}


class Harness:
    def __init__(self, **addon) -> None:
        self.supervisor = UpdatingSupervisor({SLUG: record(**addon)})
        self.events = self.supervisor.events
        self.native = FakeNative(self.events)
        self.backups = FakeBackups(self.events)
        self.clock = Clock()
        self.dispatch_marks = 0
        self.self_identity = SELF

    def gateway(self) -> OperationalLifecycleGateway:
        async def resolve():
            if self.self_identity is None:
                raise SelfAddonIdentityError("synthetic")
            return self.self_identity

        async def no_validation():
            raise AssertionError("add-on update never validates configuration")

        return OperationalLifecycleGateway(
            None,
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            configuration_validator=no_validation,
            runtime_snapshot=lambda: {},
            process_instance_id="synthetic-hamcp809-process",
            self_addon_identity_resolver=resolve,
            native=self.native,  # type: ignore[arg-type]
            addons=sa.SupervisorAddonClient(transport=self.supervisor),
            upstream_addon_host=UPSTREAM_HOST,
            addon_backups=self.backups,  # type: ignore[arg-type]
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
        )

    def plan(self, target: str = SLUG) -> dict:
        return run(self.gateway().planning_evidence("update_addon", target))

    def before_dispatch(self) -> None:
        self.dispatch_marks += 1
        self.events.append("before_dispatch")

    def dispatch(self, baseline: dict, target: str = SLUG):
        return run(
            self.gateway().dispatch_addon_update(
                target,
                baseline=baseline,
                before_dispatch=self.before_dispatch,
                provider=sa.PROVIDER_ID,
            )
        )

    def verify(self, baseline: dict, *, received: bool = True,
               backup_id: str | None = "synthetic-backup-1",
               sent: bool = True) -> dict:
        return run(
            self.gateway().verify_addon_update(
                SLUG,
                baseline=baseline,
                provider_response_received=received,
                backup_id=backup_id,
                update_sent=sent,
            )
        )

    @property
    def update_posts(self):
        return [
            request for request in self.supervisor.requests
            if request.method == "POST" and request.route_key == "update"
        ]


class AddonUpdatePlanningTests(unittest.TestCase):
    def test_plan_binds_both_versions_and_discloses_the_window(self):
        harness = Harness()
        evidence = harness.plan()
        self.assertEqual(evidence["provider"], sa.provider_evidence("update"))
        baseline = evidence["baseline"]
        self.assertEqual(baseline["installed_version"], "1.0.0")
        self.assertEqual(baseline["latest_version"], "1.1.0")
        self.assertEqual(baseline["version_relation"], "newer_available")
        self.assertEqual(baseline["store_freshness"], "unknown")
        self.assertEqual(
            baseline["latest_version_source"], "supervisor_last_store_refresh"
        )
        self.assertEqual(baseline["unbound_target_window"], UNBOUND_TARGET_WINDOW_TEXT)
        self.assertEqual(
            baseline["pre_update_backup"],
            {
                "command": "backup/generate",
                "agent_id": BACKUP_AGENT_SUPERVISED,
                "include_addons": [SLUG],
                "include_homeassistant": False,
                "include_database": False,
                "restore": "manual_only",
            },
        )
        self.assertEqual(baseline["target_class"], "other_addon")
        self.assertNotIn("update_available", baseline)
        self.assertEqual(harness.supervisor.posts, [])
        self.assertEqual(harness.native.sent, [])

    def test_only_an_available_update_is_planned(self):
        cases = {
            "equal": dict(latest="1.0.0", available=False),
            "store_older": dict(latest="0.9.0", available=True),
            "unknown_latest": dict(latest=None, available=True),
            "flag_false": dict(latest="1.1.0", available=False),
        }
        for name, addon in cases.items():
            with self.subTest(case=name):
                harness = Harness(**addon)
                with self.assertRaises(LifecycleGatewayError) as caught:
                    harness.plan()
                self.assertEqual(caught.exception.category, "target_state_invalid")
                self.assertEqual(harness.supervisor.posts, [])

    def test_a_non_numeric_version_pair_is_planned_with_its_relation(self):
        harness = Harness(version="dev-a", latest="dev-b", available=True)
        baseline = harness.plan()["baseline"]
        self.assertEqual(baseline["version_relation"], "not_comparable")

    def test_self_and_upstream_are_refused_before_any_request(self):
        for target, code in (
            ("self", "self_target_refused"),
            ("SELF", "self_target_refused"),
            (SELF.slug, "self_target_refused"),
            (UPSTREAM_SLUG, "upstream_addon_identity_unavailable"),
        ):
            with self.subTest(target=target):
                harness = Harness()
                with self.assertRaises(LifecycleGatewayError) as caught:
                    harness.plan(target)
                self.assertEqual(caught.exception.category, code)
                self.assertEqual(harness.supervisor.requests, [])

    def test_a_record_indistinguishable_from_engineering_is_refused(self):
        # Another slug with Engineering's name, version and repository could
        # be Engineering itself: fail closed rather than update it.
        harness = Harness(
            version=SELF.version, latest="2.20.0", name=SELF.name,
            repository=SELF.repository,
        )
        with self.assertRaises(LifecycleGatewayError) as caught:
            harness.plan()
        self.assertEqual(
            caught.exception.category, "self_addon_identity_unavailable"
        )
        self.assertEqual(harness.supervisor.posts, [])
        self.assertEqual(harness.native.sent, [])

    def test_unknown_self_identity_fails_closed(self):
        harness = Harness()
        harness.self_identity = None
        with self.assertRaises(LifecycleGatewayError) as caught:
            harness.plan()
        self.assertEqual(
            caught.exception.category, "self_addon_identity_unavailable"
        )
        self.assertEqual(harness.supervisor.requests, [])


class AddonUpdateDispatchTests(unittest.TestCase):
    def planned(self, **addon):
        harness = Harness(**addon)
        return harness, harness.plan()["baseline"]

    def test_backup_first_then_one_update_post(self):
        harness, baseline = self.planned()
        harness.events.clear()
        result = harness.dispatch(baseline)
        self.assertEqual(result.outcome, "update_accepted")
        self.assertTrue(result.update_sent)
        self.assertTrue(result.provider_response_received)
        self.assertEqual(harness.dispatch_marks, 1)
        sends = [
            event for event in harness.events
            if event in {"before_dispatch", "backup:send"}
            or event.startswith("POST:")
        ]
        self.assertEqual(
            sends,
            ["before_dispatch", "backup:send", "POST:/store/addons/{}/update"],
        )
        self.assertEqual(len(harness.update_posts), 1)
        self.assertEqual(
            harness.update_posts[0].body, {"backup": False, "background": False}
        )
        self.assertEqual(harness.update_posts[0].values, (SLUG,))
        self.assertEqual(
            result.backup,
            {
                "backup_id": "synthetic-backup-1",
                "operation_id": "synthetic-job-1",
                "name": harness.native.sent[0][0],
                "content_check": "holds_installed_version",
            },
        )
        self.assertEqual(harness.native.sent[0][1], SLUG)
        self.assertEqual(
            harness.native.details_requests,
            [{"type": "backup/details", "backup_id": "synthetic-backup-1"}],
        )

    def test_latest_drift_at_apply_sends_nothing(self):
        harness, baseline = self.planned()
        harness.supervisor.addons[SLUG]["version_latest"] = "1.2.0"
        harness.events.clear()
        with self.assertRaises(LifecycleGatewayError) as caught:
            harness.dispatch(baseline)
        self.assertEqual(caught.exception.category, "target_drift")
        self.assertFalse(caught.exception.dispatched)
        self.assertEqual(harness.update_posts, [])
        self.assertEqual(harness.native.sent, [])
        self.assertEqual(harness.dispatch_marks, 0)
        self.assertNotIn("backup:inputs", harness.events)

    def test_a_changed_addon_at_apply_sends_nothing(self):
        for field, value in (("version", "1.0.1"), ("name", "Other")):
            with self.subTest(field=field):
                harness, baseline = self.planned()
                harness.supervisor.addons[SLUG][field] = value
                with self.assertRaises(LifecycleGatewayError) as caught:
                    harness.dispatch(baseline)
                self.assertEqual(caught.exception.category, "stale_baseline")
                self.assertFalse(caught.exception.dispatched)
                self.assertEqual(harness.update_posts, [])
                self.assertEqual(harness.native.sent, [])

    def test_core_down_refuses_before_any_send(self):
        # e3: no unencrypted Supervisor fallback when Core cannot back up.
        harness, baseline = self.planned()
        harness.native.read_failure = NativeOperationalError(
            "provider_unavailable"
        )
        with self.assertRaises(LifecycleGatewayError) as caught:
            harness.dispatch(baseline)
        self.assertEqual(caught.exception.category, "provider_unavailable")
        self.assertFalse(caught.exception.dispatched)
        self.assertEqual(harness.dispatch_marks, 0)
        self.assertEqual(harness.supervisor.posts, [])
        self.assertNotIn(
            "/backups/new/partial",
            [request.template for request in harness.supervisor.requests],
        )

    def test_only_the_supervisor_backup_agent_is_used(self):
        harness, baseline = self.planned()
        harness.native.inputs = NativeBackupInputs(
            agent_id=BACKUP_AGENT_CORE, password=SYNTHETIC_PASSWORD
        )
        with self.assertRaises(LifecycleGatewayError) as caught:
            harness.dispatch(baseline)
        self.assertEqual(caught.exception.category, "backup_unavailable")
        self.assertEqual(harness.dispatch_marks, 0)
        self.assertEqual(harness.supervisor.posts, [])

    def test_a_busy_backup_manager_refuses_before_any_send(self):
        harness, baseline = self.planned()
        harness.backups.operation_state = "create_backup"
        with self.assertRaises(LifecycleGatewayError) as caught:
            harness.dispatch(baseline)
        self.assertEqual(caught.exception.category, "backup_busy")
        self.assertEqual(harness.dispatch_marks, 0)
        self.assertEqual(harness.native.sent, [])

    def test_a_failed_backup_send_never_updates(self):
        harness, baseline = self.planned()
        harness.native.send_failure = NativeOperationalError(
            "operation_rejected", dispatched=True
        )
        result = harness.dispatch(baseline)
        self.assertEqual(result.outcome, "pre_update_backup_failed")
        self.assertFalse(result.update_sent)
        self.assertEqual(harness.update_posts, [])

    def test_an_unanswered_backup_send_is_unconfirmed_and_never_updates(self):
        harness, baseline = self.planned()
        harness.native.send_failure = NativeOperationalError(
            "indeterminate_dispatch", dispatched=True
        )
        result = harness.dispatch(baseline)
        self.assertEqual(result.outcome, "pre_update_backup_unconfirmed")
        self.assertFalse(result.update_sent)
        self.assertEqual(harness.update_posts, [])
        self.assertEqual(harness.backups.verify_calls, [])

    def test_a_backup_that_fails_never_updates(self):
        harness, baseline = self.planned()
        harness.backups.verdicts = ["pending", "failed"]
        result = harness.dispatch(baseline)
        self.assertEqual(result.outcome, "pre_update_backup_failed")
        self.assertFalse(result.update_sent)
        self.assertEqual(result.backup["operation_id"], "synthetic-job-1")
        self.assertEqual(harness.update_posts, [])

    def test_a_backup_never_confirmed_stops_at_the_bound(self):
        harness, baseline = self.planned()
        harness.backups.verdicts = ["pending"]
        result = harness.dispatch(baseline)
        self.assertEqual(result.outcome, "pre_update_backup_unconfirmed")
        self.assertFalse(result.update_sent)
        self.assertEqual(harness.update_posts, [])
        self.assertLessEqual(
            sum(harness.clock.sleeps), ADDON_UPDATE_BACKUP_WAIT_SECONDS
        )
        self.assertGreater(len(harness.clock.sleeps), 1)

    def test_an_unreadable_inventory_waits_like_pending(self):
        harness, baseline = self.planned()
        harness.backups.verdicts = ["unreadable", "verified"]
        result = harness.dispatch(baseline)
        self.assertEqual(result.outcome, "update_accepted")
        self.assertEqual(len(harness.update_posts), 1)

    def test_backup_waits_on_the_named_new_backup(self):
        harness, baseline = self.planned()
        harness.dispatch(baseline)
        call = harness.backups.verify_calls[0]
        self.assertEqual(call["requested_name"], harness.native.sent[0][0])
        self.assertEqual(call["baseline_ids"], ["old-backup"])
        self.assertEqual(call["operation_id"], "synthetic-job-1")

    def test_drift_during_the_backup_keeps_the_backup_and_never_updates(self):
        harness, baseline = self.planned()

        def store_refreshed():
            harness.supervisor.addons[SLUG]["version_latest"] = "1.2.0"

        harness.native.on_send = store_refreshed
        result = harness.dispatch(baseline)
        self.assertEqual(result.outcome, "target_drift")
        self.assertFalse(result.update_sent)
        self.assertEqual(result.backup["backup_id"], "synthetic-backup-1")
        self.assertEqual(harness.update_posts, [])

    def test_a_lost_update_response_is_never_retried(self):
        harness, baseline = self.planned()
        harness.supervisor.post_failure = sa.TransportFailure(sent=True)
        result = harness.dispatch(baseline)
        self.assertEqual(result.outcome, "indeterminate_dispatch")
        self.assertTrue(result.update_sent)
        self.assertFalse(result.provider_response_received)
        self.assertEqual(len(harness.update_posts), 1)

    def test_a_rejected_update_is_confirmed(self):
        harness, baseline = self.planned()
        harness.supervisor.post_status = 400
        harness.supervisor.update_installs = False
        result = harness.dispatch(baseline)
        self.assertTrue(result.update_sent)
        self.assertTrue(result.provider_response_received)
        self.assertNotEqual(result.outcome, "update_accepted")
        self.assertEqual(len(harness.update_posts), 1)

    def test_self_is_refused_at_dispatch_before_any_send(self):
        harness, baseline = self.planned()
        with self.assertRaises(LifecycleGatewayError) as caught:
            harness.dispatch(baseline, target="self")
        self.assertEqual(caught.exception.category, "self_target_refused")
        self.assertEqual(harness.dispatch_marks, 0)
        self.assertEqual(harness.supervisor.requests[1:], [])

    def test_only_the_supervisor_provider_dispatches(self):
        harness, baseline = self.planned()
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                harness.gateway().dispatch_addon_update(
                    SLUG,
                    baseline=baseline,
                    before_dispatch=harness.before_dispatch,
                    provider="upstream_operational_lifecycle",
                )
            )
        self.assertEqual(caught.exception.category, "provider_identity_mismatch")
        self.assertEqual(harness.dispatch_marks, 0)


class AddonUpdateReadBackTests(unittest.TestCase):
    """The four versions: plan-installed, plan-latest, post-installed, post-latest."""

    def outcome(self, *, installed, latest, received=True, **changes):
        harness = Harness()
        baseline = harness.plan()["baseline"]
        item = harness.supervisor.addons[SLUG]
        item["version"] = installed
        item["version_latest"] = latest
        item.update(changes)
        return harness.verify(baseline, received=received)

    def test_each_mismatch_class_has_its_own_outcome(self):
        cases = {
            "updated": (dict(installed="1.1.0", latest="1.1.0"), "verified", []),
            "updated_store_moved": (
                dict(installed="1.1.0", latest="1.2.0"), "verified", []
            ),
            "unchanged": (
                dict(installed="1.0.0", latest="1.1.0"),
                "failed", ["installed_version_unchanged"],
            ),
            "unchanged_unconfirmed": (
                dict(installed="1.0.0", latest="1.1.0", received=False),
                "pending", ["installed_version_unchanged"],
            ),
            "unchanged_store_moved": (
                dict(installed="1.0.0", latest="1.2.0"),
                "failed",
                ["installed_version_unchanged", "latest_version_changed"],
            ),
            "other_version": (
                dict(installed="1.2.0", latest="1.2.0"),
                "failed", ["installed_version_unexpected"],
            ),
            "addon_changed": (
                dict(installed="1.1.0", latest="1.1.0", name="Other"),
                "failed", ["addon_identity"],
            ),
        }
        for name, (changes, status, mismatch) in cases.items():
            with self.subTest(case=name):
                result = self.outcome(**changes)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["mismatch_fields"], mismatch)
                evidence = result["evidence"]
                self.assertEqual(evidence["outcome_class"], name)
                self.assertEqual(
                    evidence["read_back"],
                    {
                        "plan_installed": "1.0.0",
                        "plan_latest": "1.1.0",
                        "post_installed": changes["installed"],
                        "post_latest": changes["latest"],
                    },
                )
                self.assertEqual(
                    evidence["pre_update_backup_id"], "synthetic-backup-1"
                )
                self.assertEqual(
                    evidence["unbound_target_window"], UNBOUND_TARGET_WINDOW_TEXT
                )
                self.assertFalse(evidence["redispatch_performed"])
                if status != "verified":
                    self.assertEqual(evidence["rollback"], MANUAL_RESTORE_TEXT)

    def test_an_update_never_sent_fails_whatever_the_versions(self):
        for installed in ("1.0.0", "1.1.0"):
            with self.subTest(installed=installed):
                harness = Harness()
                baseline = harness.plan()["baseline"]
                harness.supervisor.addons[SLUG]["version"] = installed
                result = harness.verify(baseline, received=False, sent=False)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["mismatch_fields"], ["update_not_sent"])
                evidence = result["evidence"]
                self.assertEqual(evidence["outcome_class"], "update_not_sent")
                self.assertFalse(evidence["update_sent"])
                self.assertEqual(evidence["rollback"], MANUAL_RESTORE_TEXT)

    def test_an_unreadable_addon_is_pending(self):
        harness = Harness()
        baseline = harness.plan()["baseline"]
        del harness.supervisor.addons[SLUG]
        result = harness.verify(baseline)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["mismatch_fields"], ["addon_unavailable"])

    def test_the_read_back_never_sends(self):
        harness = Harness()
        baseline = harness.plan()["baseline"]
        harness.verify(baseline)
        self.assertEqual(harness.supervisor.posts, [])
        self.assertEqual(harness.native.sent, [])


class AddonBackupPayloadTests(unittest.TestCase):
    def test_the_one_closed_addon_only_payload(self):
        self.assertEqual(
            addon_backup_payload(
                "Engineering pre-update core_vlc",
                SLUG,
                agent_id=BACKUP_AGENT_SUPERVISED,
                password=SYNTHETIC_PASSWORD,
            ),
            {
                "type": "backup/generate",
                "name": "Engineering pre-update core_vlc",
                "agent_ids": [BACKUP_AGENT_SUPERVISED],
                "include_addons": [SLUG],
                "include_all_addons": False,
                "include_homeassistant": False,
                "include_database": False,
                "password": SYNTHETIC_PASSWORD,
            },
        )

    def test_refusals(self):
        cases = {
            "core_agent": ("Name", SLUG, BACKUP_AGENT_CORE, SYNTHETIC_PASSWORD),
            "self_slug": ("Name", "self", BACKUP_AGENT_SUPERVISED, SYNTHETIC_PASSWORD),
            "bad_slug": ("Name", "../x", BACKUP_AGENT_SUPERVISED, SYNTHETIC_PASSWORD),
            "bad_name": ("../x", SLUG, BACKUP_AGENT_SUPERVISED, SYNTHETIC_PASSWORD),
            "no_password": ("Name", SLUG, BACKUP_AGENT_SUPERVISED, ""),
        }
        for name, (backup_name, slug, agent, password) in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(NativeOperationalError) as caught:
                    addon_backup_payload(
                        backup_name, slug, agent_id=agent, password=password
                    )
                self.assertEqual(caught.exception.category, "invalid_request")

    def test_the_provider_sends_exactly_that_payload(self):
        sent = []

        class Socket:
            async def command(self, payload):
                sent.append(payload)
                return {"backup_job_id": "synthetic-job-1"}

        marks = []
        provider = NativeOperationalProvider(Socket())
        result = run(
            provider.create_addon_backup(
                "Engineering pre-update core_vlc",
                SLUG,
                before_dispatch=lambda: marks.append("marked"),
                inputs=NativeBackupInputs(
                    agent_id=BACKUP_AGENT_SUPERVISED, password=SYNTHETIC_PASSWORD
                ),
            )
        )
        self.assertEqual(marks, ["marked"])
        self.assertEqual(
            sent,
            [
                addon_backup_payload(
                    "Engineering pre-update core_vlc",
                    SLUG,
                    agent_id=BACKUP_AGENT_SUPERVISED,
                    password=SYNTHETIC_PASSWORD,
                )
            ],
        )
        self.assertEqual(result.operation_id, "synthetic-job-1")
        self.assertNotIn(SYNTHETIC_PASSWORD, repr(result))


class PreUpdateBackupContentsTests(unittest.TestCase):
    """A2-R1-01: only a protected copy of the installed add-on lets it send."""

    def planned(self):
        harness = Harness()
        return harness, harness.plan()["baseline"]

    def assert_stopped(self, details=None, *, failure=None,
                       outcome="pre_update_backup_incomplete", check=None):
        harness, baseline = self.planned()
        if details is not None:
            harness.native.details = details
        harness.native.details_failure = failure
        result = harness.dispatch(baseline)
        self.assertEqual(result.outcome, outcome)
        self.assertFalse(result.update_sent)
        self.assertEqual(harness.update_posts, [])
        self.assertEqual(result.backup["backup_id"], "synthetic-backup-1")
        self.assertEqual(result.backup["content_check"], check)
        self.assertEqual(len(harness.native.details_requests), 1)
        return result

    def test_the_protected_installed_copy_is_the_success_control(self):
        harness, baseline = self.planned()
        result = harness.dispatch(baseline)
        self.assertEqual(result.outcome, "update_accepted")
        self.assertEqual(len(harness.update_posts), 1)
        self.assertLess(
            harness.events.index("backup:details"),
            harness.events.index("POST:/store/addons/{}/update"),
        )

    def test_a_target_in_failed_addons_never_updates(self):
        self.assert_stopped(
            backup_details(
                addons=[],
                failed_addons=[
                    {"name": "Synthetic VLC", "slug": SLUG, "version": "1.0.0"}
                ],
            ),
            check="addon_failed",
        )

    def test_a_target_both_listed_and_failed_never_updates(self):
        entry = {"name": "Synthetic VLC", "slug": SLUG, "version": "1.0.0"}
        self.assert_stopped(
            backup_details(failed_addons=[entry]), check="addon_failed"
        )

    def test_a_backup_without_the_target_never_updates(self):
        self.assert_stopped(
            backup_details(
                addons=[{"name": "Other", "slug": "core_other", "version": "1.0.0"}]
            ),
            check="addon_missing",
        )

    def test_another_version_or_an_ambiguous_listing_never_updates(self):
        for addons in (
            [{"name": "Synthetic VLC", "slug": SLUG, "version": "1.1.0"}],
            [{"name": "Synthetic VLC", "slug": SLUG, "version": None}],
            [
                {"name": "Synthetic VLC", "slug": SLUG, "version": "1.0.0"},
                {"name": "Synthetic VLC", "slug": SLUG, "version": "1.0.0"},
            ],
        ):
            with self.subTest(addons=addons):
                self.assert_stopped(
                    backup_details(addons=addons), check="addon_version_mismatch"
                )

    def test_an_unprotected_copy_never_updates(self):
        for agent in ({"protected": False, "size": 1}, {"size": 1}):
            with self.subTest(agent=agent):
                self.assert_stopped(
                    backup_details(agents={BACKUP_AGENT_SUPERVISED: agent}),
                    check="unprotected",
                )

    def test_a_copy_off_the_supervisor_agent_never_updates(self):
        for changes in (
            {"agents": {BACKUP_AGENT_CORE: {"protected": True, "size": 1}}},
            {"failed_agent_ids": [BACKUP_AGENT_SUPERVISED]},
        ):
            with self.subTest(changes=changes):
                self.assert_stopped(
                    backup_details(**changes), check="agent_missing"
                )

    def test_a_backup_core_does_not_know_never_updates(self):
        self.assert_stopped(
            {"agent_errors": {}, "agent_error_translations": {}, "backup": None},
            check="backup_missing",
        )

    def test_unreadable_or_malformed_details_never_update(self):
        cases = [
            (None, NativeOperationalError("provider_unavailable")),
            ([], None),
            ({"backup": []}, None),
            (backup_details(backup_id="synthetic-backup-2"), None),
            (backup_details(addons="core_vlc"), None),
            (backup_details(addons=[{"slug": 7}]), None),
            (backup_details(failed_addons=None), None),
            (backup_details(agents=[]), None),
            (backup_details(agents={BACKUP_AGENT_SUPERVISED: "yes"}), None),
            (backup_details(agents={BACKUP_AGENT_SUPERVISED: {"protected": "true"}}), None),
            (backup_details(failed_agent_ids=None), None),
            (backup_details(addons=[{"slug": SLUG, "version": "1.0.0"}] * 1001), None),
        ]
        for details, failure in cases:
            with self.subTest(details=repr(details)[:80], failure=failure):
                self.assert_stopped(
                    details,
                    failure=failure,
                    outcome="pre_update_backup_unconfirmed",
                    check="unreadable",
                )

    def test_the_read_refuses_unsafe_arguments_without_a_request(self):
        native = FakeNative([])
        provider = NativeOperationalProvider(DetailsSocket(native))
        for backup_id, slug in (("../x", SLUG), ("synthetic-backup-1", "../x")):
            with self.subTest(backup_id=backup_id, slug=slug):
                with self.assertRaises(NativeOperationalError) as caught:
                    run(provider.read_addon_backup_contents(backup_id, slug))
                self.assertEqual(caught.exception.category, "invalid_request")
        self.assertEqual(native.details_requests, [])

    def test_the_read_keeps_only_bounded_facts(self):
        native = FakeNative([])
        native.details = backup_details(
            extra_metadata={"synthetic": "x" * 4000},
            name="n" * 4000,
        )
        contents = run(
            NativeOperationalProvider(DetailsSocket(native))
            .read_addon_backup_contents("synthetic-backup-1", SLUG)
        )
        self.assertEqual(contents.addon_versions, ("1.0.0",))
        self.assertTrue(contents.protected)
        self.assertNotIn("x" * 100, repr(contents))
        self.assertNotIn("n" * 100, repr(contents))


class NoRestoreReachableTests(unittest.TestCase):
    def test_no_restore_or_reload_route_exists(self):
        self.assertFalse(
            [key for key in sa.ROUTES if "restore" in key or "reload" in key]
        )
        for module in (native_operational, sa, lifecycle_module):
            with self.subTest(module=module.__name__):
                source = inspect.getsource(module)
                self.assertNotIn("backup/restore", source)
                self.assertNotIn("/store/reload", source)
                self.assertNotIn("/backups/new/partial", source)


if __name__ == "__main__":
    unittest.main()
