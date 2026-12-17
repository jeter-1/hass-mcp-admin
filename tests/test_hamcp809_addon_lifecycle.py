"""HAMCP-809 (2.19.0 A2): native add-on lifecycle through the gateway.

Synthetic Supervisor fixtures only: the client runs over an in-process fake
transport that records every request and never touches a network.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))

from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    UPSTREAM_PROVIDER_CONTRACT_FIELDS,
    LifecycleGatewayError,
    OperationalLifecycleGateway,
)
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.providers.supervisor_self import (  # noqa: E402
    SelfAddonIdentityError,
    SupervisorSelfAddonIdentity,
)


SELF = SupervisorSelfAddonIdentity(
    slug="abcd1234_engineering_synthetic",
    name="Synthetic Engineering",
    version="2.19.0",
    repository="abcd1234",
)
UPSTREAM_SLUG = "abcd1234_ha_mcp_synthetic"
UPSTREAM_HOST = "abcd1234-ha-mcp-synthetic"
LEGACY_PROVIDER = "upstream_operational_lifecycle"


def ok(data) -> bytes:
    return json.dumps({"result": "ok", "data": data}).encode()


def info(slug: str, *, state: str = "started", version: str = "1.0.0",
         name: str | None = None, repository: str = "local") -> dict:
    return {
        "slug": slug,
        "name": name or f"Synthetic {slug}",
        "description": "Synthetic add-on",
        "repository": repository,
        "state": state,
        "version": version,
        "version_latest": version,
        "update_available": False,
        "options": {"password": "synthetic-hamcp809-lifecycle-secret"},
    }


class FakeSupervisor:
    """Answers info reads from ``addons``; POSTs answer ``post_status``."""

    def __init__(self, addons: dict[str, dict] | None = None) -> None:
        self.addons = dict(addons or {})
        self.requests: list[sa.AddonRequest] = []
        self.post_status = 200
        self.post_failure: Exception | None = None
        self.events: list[str] = []

    async def __call__(self, request: sa.AddonRequest):
        self.requests.append(request)
        self.events.append(f"{request.method}:{request.template}")
        if request.method == "POST":
            if self.post_failure is not None:
                raise self.post_failure
            return self.post_status, ok({})
        if request.route_key == "info":
            item = self.addons.get(request.values[0])
            if item is None:
                return 404, json.dumps(
                    {"result": "error", "message": "synthetic"}
                ).encode()
            return 200, ok(item)
        raise AssertionError(f"unexpected read {request.route_key}")

    @property
    def posts(self) -> list[tuple[str, tuple[str, ...]]]:
        return [(r.template, r.values) for r in self.requests if r.method == "POST"]


LEGACY_EVIDENCE = {
    field: f"synthetic-{field}" for field in UPSTREAM_PROVIDER_CONTRACT_FIELDS
} | {
    "provider": LEGACY_PROVIDER,
    "argument_constraints": {
        "action": "restart",
        "other_actions_allowed": False,
        "arbitrary_arguments_allowed": False,
    },
}
UPSTREAM_BINDING = {
    "status": "bound",
    "slug": UPSTREAM_SLUG,
    "name": "Synthetic ha-mcp",
    "installed_version": "7.0.0",
    "repository": "abcd1234",
    "endpoint_host": UPSTREAM_HOST,
    "identity_source": "configured_endpoint_supervisor_dns_and_reviewed_admission",
    "inventory_arguments": {"source": "installed", "include_stats": False},
    "admission_evidence": dict(LEGACY_EVIDENCE),
}


class LegacyProvider:
    """The reviewed ha-mcp provider; records that it was used."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def probe(self, operation: str):
        self.calls.append(("probe", operation))
        return SimpleNamespace(as_dict=lambda: dict(LEGACY_EVIDENCE))

    async def get_addon(self, slug: str):
        self.calls.append(("get_addon", slug))
        upstream = slug == UPSTREAM_SLUG
        return {
            "slug": slug,
            "name": "Synthetic ha-mcp" if upstream else f"Synthetic {slug}",
            "version": "7.0.0" if upstream else "1.0.0",
            "repository": "abcd1234" if upstream else "local",
            "state": "started",
            "upstream_addon_identity": dict(UPSTREAM_BINDING),
        }

    async def restart_addon(self, slug: str, *, before_dispatch):
        self.calls.append(("restart_addon", slug))
        raise AssertionError("legacy dispatch is not under test here")


def run(coro):
    return asyncio.run(coro)


def gateway(
    supervisor: FakeSupervisor | None,
    *,
    legacy: LegacyProvider | None = None,
    upstream_host: str | None = UPSTREAM_HOST,
    self_identity: SupervisorSelfAddonIdentity | None = SELF,
) -> OperationalLifecycleGateway:
    async def resolve():
        if self_identity is None:
            raise SelfAddonIdentityError("synthetic")
        return self_identity

    async def no_validation():
        raise AssertionError("add-on planning never validates configuration")

    return OperationalLifecycleGateway(
        legacy,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        configuration_validator=no_validation,
        runtime_snapshot=lambda: {},
        process_instance_id="synthetic-hamcp809-process",
        self_addon_identity_resolver=resolve,
        addons=(
            sa.SupervisorAddonClient(transport=supervisor)
            if supervisor is not None
            else None
        ),
        upstream_addon_host=upstream_host,
    )


class NativeRestartPlanningTests(unittest.TestCase):
    def test_new_plan_for_another_addon_binds_the_native_provider(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        legacy = LegacyProvider()
        evidence = run(
            gateway(supervisor, legacy=legacy).planning_evidence(
                "restart_addon", "core_vlc"
            )
        )
        self.assertEqual(evidence["provider"], sa.provider_evidence("restart"))
        baseline = evidence["baseline"]
        self.assertEqual(
            baseline["addon"],
            {"slug": "core_vlc", "name": "Synthetic core_vlc",
             "version": "1.0.0", "state": "started"},
        )
        self.assertEqual(baseline["target_class"], "other_addon")
        self.assertEqual(
            baseline["target_identity"],
            {
                "requested_slug": "core_vlc",
                "resolved_slug": "core_vlc",
                "resolved_name": "Synthetic core_vlc",
                "resolved_version": "1.0.0",
                "resolved_repository": "local",
                "identity_source": "supervisor_addon_info",
                "authoritative_self_match": False,
                "authoritative_upstream_match": False,
                "target_class": "other_addon",
            },
        )
        self.assertNotIn("upstream_addon_identity", baseline)
        self.assertEqual(legacy.calls, [])
        self.assertEqual(supervisor.posts, [])
        self.assertNotIn("synthetic-hamcp809-lifecycle-secret", json.dumps(evidence))

    def test_native_hint_plans_natively(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        evidence = run(
            gateway(supervisor).planning_evidence(
                "restart_addon", "core_vlc", provider=sa.PROVIDER_ID
            )
        )
        self.assertEqual(evidence["provider"]["provider"], sa.PROVIDER_ID)

    def test_legacy_plan_keeps_the_legacy_provider(self):
        """A plan persisted by beta.23 names the ha-mcp provider (ruling)."""

        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        legacy = LegacyProvider()
        evidence = run(
            gateway(supervisor, legacy=legacy).planning_evidence(
                "restart_addon", "core_vlc", provider=LEGACY_PROVIDER
            )
        )
        self.assertEqual(evidence["provider"]["provider"], LEGACY_PROVIDER)
        self.assertIn(("get_addon", "core_vlc"), legacy.calls)
        self.assertEqual(supervisor.requests, [])

    def test_unknown_provider_hint_is_refused_without_a_read(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        legacy = LegacyProvider()
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor, legacy=legacy).planning_evidence(
                    "restart_addon", "core_vlc", provider="other_provider"
                )
            )
        self.assertEqual(caught.exception.category, "provider_identity_mismatch")
        self.assertEqual((supervisor.requests, legacy.calls), ([], []))

    def test_without_a_native_client_restart_stays_legacy(self):
        legacy = LegacyProvider()
        evidence = run(
            gateway(None, legacy=legacy).planning_evidence(
                "restart_addon", "core_vlc"
            )
        )
        self.assertEqual(evidence["provider"]["provider"], LEGACY_PROVIDER)

    def test_native_hint_without_a_native_client_is_unavailable(self):
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(None, legacy=LegacyProvider()).planning_evidence(
                    "restart_addon", "core_vlc", provider=sa.PROVIDER_ID
                )
            )
        self.assertEqual(caught.exception.category, "provider_unavailable")


class UpstreamAddonStaysLegacyTests(unittest.TestCase):
    """e8: the upstream ha-mcp add-on keeps today's class rules."""

    def test_new_plan_for_the_upstream_addon_uses_the_legacy_provider(self):
        supervisor = FakeSupervisor({UPSTREAM_SLUG: info(UPSTREAM_SLUG)})
        legacy = LegacyProvider()
        evidence = run(
            gateway(supervisor, legacy=legacy).planning_evidence(
                "restart_addon", UPSTREAM_SLUG
            )
        )
        self.assertEqual(evidence["provider"]["provider"], LEGACY_PROVIDER)
        self.assertEqual(evidence["baseline"]["target_class"], "upstream_ha_mcp_addon")
        self.assertIn(("get_addon", UPSTREAM_SLUG), legacy.calls)
        self.assertEqual(supervisor.requests, [])

    def test_unrecognised_upstream_host_keeps_every_new_restart_legacy(self):
        for host in ("192.0.2.10", "ha-mcp.example.invalid", "", "UPPER_case"):
            with self.subTest(host=host):
                supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
                legacy = LegacyProvider()
                evidence = run(
                    gateway(
                        supervisor, legacy=legacy, upstream_host=host
                    ).planning_evidence("restart_addon", "core_vlc")
                )
                self.assertEqual(evidence["provider"]["provider"], LEGACY_PROVIDER)
                self.assertEqual(supervisor.requests, [])

    def test_no_upstream_configured_plans_natively(self):
        supervisor = FakeSupervisor({UPSTREAM_SLUG: info(UPSTREAM_SLUG)})
        evidence = run(
            gateway(supervisor, upstream_host=None).planning_evidence(
                "restart_addon", UPSTREAM_SLUG
            )
        )
        self.assertEqual(evidence["provider"]["provider"], sa.PROVIDER_ID)

    def test_native_plan_whose_target_is_now_the_upstream_addon_is_refused(self):
        for host in (UPSTREAM_HOST, "192.0.2.10"):
            with self.subTest(host=host):
                supervisor = FakeSupervisor({UPSTREAM_SLUG: info(UPSTREAM_SLUG)})
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(supervisor, upstream_host=host).planning_evidence(
                            "restart_addon", UPSTREAM_SLUG, provider=sa.PROVIDER_ID
                        )
                    )
                self.assertEqual(
                    caught.exception.category, "upstream_addon_identity_unavailable"
                )
                self.assertEqual(supervisor.requests, [])


class NativeRestartRefusalTests(unittest.TestCase):
    def test_self_identity_unavailable_fails_closed_before_any_read(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor, self_identity=None).planning_evidence(
                    "restart_addon", "core_vlc"
                )
            )
        self.assertEqual(caught.exception.category, "self_addon_identity_unavailable")
        self.assertEqual(supervisor.requests, [])

    def test_self_targets_are_refused_on_the_slug_path(self):
        supervisor = FakeSupervisor({SELF.slug: info(SELF.slug)})
        for target in (SELF.slug, "self", "SELF", "Self"):
            for hint in (None, sa.PROVIDER_ID):
                with self.subTest(target=target, hint=hint):
                    with self.assertRaises(LifecycleGatewayError) as caught:
                        run(
                            gateway(supervisor).planning_evidence(
                                "restart_addon", target, provider=hint
                            )
                        )
                    self.assertEqual(caught.exception.category, "self_target_refused")
        self.assertEqual(supervisor.requests, [])

    def test_self_lookalike_is_refused(self):
        lookalike = info(
            "other_engineering", name=SELF.name, version=SELF.version,
            repository="abcd1234",
        )
        supervisor = FakeSupervisor({"other_engineering": lookalike})
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor).planning_evidence(
                    "restart_addon", "other_engineering"
                )
            )
        self.assertEqual(caught.exception.category, "self_addon_identity_unavailable")
        self.assertEqual(supervisor.posts, [])

    def test_supervisor_read_failures_are_bounded_categories(self):
        supervisor = FakeSupervisor({})
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(gateway(supervisor).planning_evidence("restart_addon", "core_vlc"))
        self.assertEqual(caught.exception.category, "addon_not_found")
        self.assertFalse(caught.exception.dispatched)

    def test_unsafe_slug_is_refused_before_any_request(self):
        supervisor = FakeSupervisor({})
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(gateway(supervisor).planning_evidence("restart_addon", "../x"))
        self.assertEqual(caught.exception.category, "invalid_request")
        self.assertEqual(supervisor.requests, [])


class NativeRestartDispatchTests(unittest.TestCase):
    def test_native_dispatch_sends_one_post_after_the_intent(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})

        def before():
            supervisor.events.append("before_dispatch")

        result = run(
            gateway(supervisor).dispatch_addon_restart(
                "core_vlc", before_dispatch=before, provider=sa.PROVIDER_ID
            )
        )
        self.assertEqual(supervisor.posts, [("/addons/{}/restart", ("core_vlc",))])
        self.assertEqual(supervisor.events, ["before_dispatch", "POST:/addons/{}/restart"])
        self.assertTrue(result.provider_response_received)
        self.assertEqual(result.response["provider"], sa.PROVIDER_ID)
        self.assertEqual(len(result.response["response_evidence_hash"]), 64)

    def test_legacy_hint_dispatches_through_the_legacy_provider(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        legacy = LegacyProvider()
        with self.assertRaises(AssertionError):
            run(
                gateway(supervisor, legacy=legacy).dispatch_addon_restart(
                    "core_vlc", before_dispatch=lambda: None,
                    provider=LEGACY_PROVIDER,
                )
            )
        self.assertEqual(legacy.calls, [("restart_addon", "core_vlc")])
        self.assertEqual(supervisor.requests, [])

    def test_dispatch_without_a_hint_is_refused(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        for hint in (None, "other_provider"):
            with self.subTest(hint=hint):
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(supervisor).dispatch_addon_restart(
                            "core_vlc", before_dispatch=lambda: None, provider=hint
                        )
                    )
                self.assertEqual(
                    caught.exception.category, "provider_identity_mismatch"
                )
                self.assertFalse(caught.exception.dispatched)
        self.assertEqual(supervisor.requests, [])

    def test_self_slug_dispatch_is_refused_with_zero_posts(self):
        supervisor = FakeSupervisor({})
        for target in (SELF.slug, "self", "SELF"):
            with self.assertRaises(LifecycleGatewayError) as caught:
                run(
                    gateway(supervisor).dispatch_addon_restart(
                        target, before_dispatch=lambda: None,
                        provider=sa.PROVIDER_ID,
                    )
                )
            self.assertEqual(caught.exception.category, "self_target_refused")
        self.assertEqual(supervisor.requests, [])

    def test_indeterminate_send_is_dispatched_and_never_retried(self):
        supervisor = FakeSupervisor({})
        supervisor.post_failure = sa.TransportFailure(sent=True, timeout=True)
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor).dispatch_addon_restart(
                    "core_vlc", before_dispatch=lambda: None,
                    provider=sa.PROVIDER_ID,
                )
            )
        self.assertEqual(caught.exception.category, "indeterminate_dispatch")
        self.assertTrue(caught.exception.dispatched)
        self.assertEqual(len(supervisor.posts), 1)

    def test_supervisor_refusal_is_a_confirmed_dispatched_failure(self):
        for status, category in ((400, "operation_rejected"), (403, "permission_failure")):
            with self.subTest(status=status):
                supervisor = FakeSupervisor({})
                supervisor.post_status = status
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(supervisor).dispatch_addon_restart(
                            "core_vlc", before_dispatch=lambda: None,
                            provider=sa.PROVIDER_ID,
                        )
                    )
                self.assertEqual(caught.exception.category, category)
                self.assertTrue(caught.exception.dispatched)
                self.assertEqual(len(supervisor.posts), 1)

    def test_upstream_addon_is_never_dispatched_natively(self):
        supervisor = FakeSupervisor({})
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor).dispatch_addon_restart(
                    UPSTREAM_SLUG, before_dispatch=lambda: None,
                    provider=sa.PROVIDER_ID,
                )
            )
        self.assertEqual(caught.exception.category, "upstream_addon_identity_unavailable")
        self.assertEqual(supervisor.requests, [])


class NativeRestartVerificationTests(unittest.TestCase):
    def baseline(self, supervisor) -> dict:
        return run(
            gateway(supervisor).planning_evidence("restart_addon", "core_vlc")
        )["baseline"]

    def verify(self, supervisor, baseline, *, received=True):
        return run(
            gateway(supervisor).verify_addon_restart(
                "core_vlc",
                baseline=baseline,
                provider_response_received=received,
                provider_evidence=sa.provider_evidence("restart"),
            )
        )

    def test_acknowledged_restart_of_the_same_addon_is_verified(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        baseline = self.baseline(supervisor)
        result = self.verify(supervisor, baseline)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["evidence"]["restart_proof"], "provider_acknowledgement")
        self.assertIs(result["evidence"]["redispatch_performed"], False)
        self.assertEqual(supervisor.posts, [])

    def test_unacknowledged_restart_is_pending(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        result = self.verify(supervisor, self.baseline(supervisor), received=False)
        self.assertEqual(result["status"], "pending")

    def test_not_started_is_pending_and_changed_identity_is_failed(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        baseline = self.baseline(supervisor)
        supervisor.addons["core_vlc"] = info("core_vlc", state="stopped")
        self.assertEqual(self.verify(supervisor, baseline)["status"], "pending")
        supervisor.addons["core_vlc"] = info("core_vlc", version="1.0.1")
        result = self.verify(supervisor, baseline)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["mismatch_fields"], ["addon_identity"])

    def test_unreachable_supervisor_is_pending_without_a_resend(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        baseline = self.baseline(supervisor)
        supervisor.addons.clear()
        result = self.verify(supervisor, baseline)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["mismatch_fields"], ["addon_unavailable"])
        self.assertEqual(supervisor.posts, [])


if __name__ == "__main__":
    unittest.main()
