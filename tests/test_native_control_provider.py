"""HAMCP-638: the native Core provider behind the typed fan, power and helper controls.

One provider class per family sits on ``NativeControlProvider``.  These tests
hold the shared boundary: one closed ``call_service`` payload, sent once after
``before`` and ``mark_provider_send``, never retried, and a classified refusal
for every failure (no raw exception, no upstream text).  The families' own
behavior (governance, receipts, readback) is covered by their typed test modules.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from ha_mcp_engineering.errors import (
    AuthorizationError, EntityNotFoundError, HomeAssistantApiError,
    HomeAssistantTimeoutError, HomeAssistantUnavailableError)
from ha_mcp_engineering.fan.authority import FanCoreAuthority
from ha_mcp_engineering.fan.contracts import (
    FAN_CONTRACTS, FAN_NATIVE_CONTRACT, FanRefusal, FanRequest)
from ha_mcp_engineering.helper_value.contracts import (
    HELPER_NATIVE_CONTRACT, HELPER_SEMANTIC_CONTRACTS, HelperRefusal, HelperRequest)
from ha_mcp_engineering.power.contracts import (
    POWER_NATIVE_CONTRACT, PowerRefusal, PowerRequest)
from ha_mcp_engineering.providers import native_control
from ha_mcp_engineering.providers.upstream_fan import FanProvider
from ha_mcp_engineering.providers.upstream_helper_value import HelperProvider
from ha_mcp_engineering.providers.upstream_power import PowerProvider
from tests.native_control_fixtures import SECRET, FakeHomeAssistant

OPERATION = "1790000000-" + "a" * 32


def fan_request(action="turn_on", percentage=50):
    return FanRequest(entity_id="fan.synthetic", action=action, percentage=percentage, operation_id=OPERATION)


def power_request(action="turn_off"):
    return PowerRequest(entity_id="switch.synthetic", action=action, operation_id=OPERATION)


def helper_request():
    return HelperRequest(entity_id="input_number.synthetic", action="set_value", value=3,
                         operation_id=OPERATION)


FAMILIES = {
    "fan": (FanProvider, FanRefusal, fan_request, "fan.synthetic"),
    "power": (PowerProvider, PowerRefusal, power_request, "switch.synthetic"),
    "helper": (HelperProvider, HelperRefusal, helper_request, "input_number.synthetic"),
}


def category(exc):
    return exc.exception.details["category"]


class Home(FakeHomeAssistant):
    def __init__(self):
        super().__init__()
        self.add_fan()
        self.add_switch()
        self.add_helper("input_number.synthetic", "1", min=0, max=10, step=1)


class Sent:
    """Records the order of ``before`` and the send marker around one dispatch."""

    def __init__(self, home):
        self.events = []
        home.before = self.note

    async def note(self, operation):
        self.events.append(operation)

    def before(self):
        self.events.append("before")

    def marker(self):
        self.events.append("mark")


class EachFamily(unittest.IsolatedAsyncioTestCase):
    def each(self):
        for name, (cls, refusal, make, entity) in FAMILIES.items():
            home = Home()
            yield name, cls, refusal, make, entity, home, home.provider(cls)


class DispatchTests(EachFamily):
    async def test_one_closed_payload_is_sent_once_after_before_and_the_send_mark(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                order = Sent(home)
                request = make()
                with patch.object(native_control, "mark_provider_send", order.marker):
                    await provider.dispatch(request, order.before)
                # before() and the mark both precede the single send.
                self.assertEqual(order.events, ["before", "mark", "call_service"])
                self.assertEqual(home.writes, 1)
                payload = home.sent[0]
                self.assertEqual(payload, provider.payload(request))
                self.assertEqual(set(payload) - {"service_data"}, {"type", "domain", "service", "target"})
                self.assertEqual(payload["type"], "call_service")
                # The entity is the target, never service data.
                self.assertEqual(payload["target"], {"entity_id": entity})
                self.assertNotIn("entity_id", payload.get("service_data", {}))
                # The sent frame carries only what the receipt's own arguments name.
                arguments = request.arguments()
                self.assertEqual((payload["domain"], payload["service"]),
                                 (arguments["domain"], arguments["service"]))
                self.assertEqual(payload.get("service_data", {}), arguments["data"] or {})

    async def test_a_failing_before_means_nothing_is_sent(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                order = Sent(home)
                marked = []

                def before():
                    raise RuntimeError("intent could not be committed")
                with patch.object(native_control, "mark_provider_send", lambda: marked.append(1)):
                    with self.assertRaises(RuntimeError):
                        await provider.dispatch(make(), before)
                self.assertEqual((home.writes, marked, home.sent), (0, [], []))
                self.assertNotIn("call_service", order.events)

    async def test_an_async_before_is_awaited_before_the_send(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                order = Sent(home)

                async def before():
                    order.events.append("before")
                await provider.dispatch(make(), before)
                self.assertEqual(order.events[:2], ["before", "call_service"])

    async def test_every_post_send_failure_is_classified_and_never_retried(self):
        expected = {"timeout": "provider_dispatch_uncertain", "lost": "provider_dispatch_uncertain",
                    "transport": "provider_dispatch_uncertain", "malformed": "provider_dispatch_uncertain",
                    "rejected": "provider_rejected",
                    # An error with no proof that Core answered is never a rejection.
                    "api_unanswered": "provider_dispatch_uncertain",
                    "denied_unanswered": "provider_dispatch_uncertain"}
        for name, cls, refusal, make, entity, home, provider in self.each():
            for mode, suffix in expected.items():
                with self.subTest(family=name, mode=mode):
                    home.mode, home.writes, home.sent = mode, 0, []
                    with self.assertRaises(refusal) as caught:
                        await provider.dispatch(make(), lambda: None)
                    self.assertEqual(caught.exception.details["category"], name + "_" + suffix)
                    # One send, no retry, and no upstream text leaves the provider.
                    self.assertEqual(home.writes, 1)
                    self.assertNotIn(SECRET, repr(caught.exception.details))
                    self.assertNotIn(SECRET, str(caught.exception))

    async def test_a_frame_the_client_proves_was_never_written_is_denied_not_uncertain(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                home.mode = "not_sent"
                with self.assertRaises(refusal) as caught:
                    await provider.dispatch(make(), lambda: None)
                self.assertEqual(caught.exception.details["category"], name + "_provider_denied")
                self.assertIs(caught.exception.call_not_sent, True)
                self.assertEqual(home.writes, 1)

    async def test_a_core_acknowledgement_without_effect_is_left_to_the_readback(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                home.mode = "ack_only"
                before = dict(home.states[entity])
                await provider.dispatch(make(), lambda: None)
                self.assertEqual(home.states[entity]["state"], before["state"])
                self.assertEqual(home.writes, 1)

    async def test_a_service_outside_the_family_table_is_never_sent(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                provider.service_table = {}
                with self.assertRaises(refusal) as caught:
                    await provider.dispatch(make(), lambda: None)
                self.assertEqual(caught.exception.details["category"], name + "_service_unreviewed")
                self.assertEqual(home.writes, 0)

    async def test_a_request_that_bypassed_the_schema_is_revalidated(self):
        provider = Home().provider(FanProvider)
        forged = fan_request().model_copy(update={"action": "set_percentage", "percentage": None})
        with self.assertRaises(FanRefusal):
            await provider.dispatch(forged, lambda: None)


    async def test_a_forged_request_the_schema_refuses_never_reaches_core(self):
        # model_copy skips validation; only the provider's own revalidation stops it.
        for name, cls, refusal, make, entity, home, provider in self.each():
            forged = make().model_copy(update={"entity_id": "sensor.forged"})
            for label, call in (("dispatch", lambda: provider.dispatch(forged, lambda: None)),
                                ("services", lambda: provider.services(forged, lambda: None))):
                with self.subTest(family=name, call=label):
                    home.calls.clear()
                    with self.assertRaises(ValueError):
                        await call()
                    self.assertEqual(home.calls, [])
                    self.assertEqual(home.writes, 0)


class ReadTests(EachFamily):
    async def test_state_is_one_rest_read_of_the_exact_entity(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                home.calls.clear()
                state = await provider.state(entity, lambda: None)
                self.assertEqual(home.calls, [("get_state", entity)])
                self.assertEqual(state["entity_id"], entity)
                self.assertEqual(home.writes, 0)

    async def test_authorize_runs_before_and_after_each_read(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                seen = []
                home.before = None
                await provider.state(entity, lambda: seen.append(len(home.calls)))
                # once before the read began (no call yet) and once after it returned
                self.assertEqual(seen, [0, 1])

    async def test_every_read_failure_is_classified(self):
        faults = {
            "not_found": (EntityNotFoundError(), "target_not_found"),
            "denied": (AuthorizationError(), "provider_denied"),
            "timeout": (HomeAssistantTimeoutError(SECRET), "provider_timeout"),
            "unavailable": (HomeAssistantUnavailableError(SECRET), "provider_unavailable"),
            "api": (HomeAssistantApiError(details={"status": 500}), "provider_error"),
            "api_401": (HomeAssistantApiError(details={"status": 401}), "provider_denied"),
            "type": (TypeError(SECRET), "provider_unavailable"),
            "value": (ValueError(SECRET), "provider_unavailable"),
            "os": (OSError(SECRET), "provider_unavailable"),
        }
        for name, cls, refusal, make, entity, home, provider in self.each():
            for label, (fault, suffix) in faults.items():
                with self.subTest(family=name, fault=label):
                    home.read_error = fault
                    with self.assertRaises(refusal) as caught:
                        await provider.state(entity, lambda: None)
                    self.assertEqual(caught.exception.details["category"], name + "_" + suffix)
                    self.assertNotIn(SECRET, repr(caught.exception.details))
                    self.assertEqual(home.writes, 0)

    async def test_an_absent_entity_is_target_not_found(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                del home.states[entity]
                with self.assertRaises(refusal) as caught:
                    await provider.state(entity, lambda: None)
                self.assertEqual(caught.exception.details["category"], name + "_target_not_found")

    async def test_a_malformed_entity_id_never_reaches_core(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                home.calls.clear()
                with self.assertRaises(refusal) as caught:
                    await provider.state("../config", lambda: None)
                self.assertEqual(caught.exception.details["category"], name + "_target_identity_unproven")
                self.assertEqual(home.calls, [])

    async def test_a_non_object_state_is_malformed(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                async def request(method, path, *args, **kwargs):
                    return ["not", "an", "object"]
                home.rest.request = request
                with self.assertRaises(refusal) as caught:
                    await provider.state(entity, lambda: None)
                self.assertEqual(caught.exception.details["category"],
                                 name + "_provider_response_malformed")

    async def test_unnamed_attributes_never_leave_the_provider(self):
        home = Home()
        home.states["fan.synthetic"]["attributes"]["secret_note"] = SECRET
        state = await home.provider(FanProvider).state("fan.synthetic", lambda: None)
        self.assertNotIn(SECRET, repr(state))


    async def test_the_provider_itself_projects_only_the_named_attributes(self):
        # Observe the projection before the family's own checked_state filters it.
        for name, cls, refusal, make, entity, home, provider in self.each():
            home.states[entity].setdefault("attributes", {})["secret_note"] = SECRET
            with self.subTest(family=name), patch.object(
                    cls, "checked_state", staticmethod(lambda raw, entity_id: raw)):
                projected = await provider.state(entity, lambda: None)
                self.assertNotIn(SECRET, repr(projected))
                self.assertLessEqual(set(projected.get("attributes") or {}),
                                     set(cls.state_keys(entity)))


class ServiceTableTests(EachFamily):
    async def test_the_reviewed_service_must_exist_in_the_core_table(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                self.assertEqual(await provider.services(make(), lambda: None), cls.native_contract)
                home.mode = "missing_service"
                with self.assertRaises(refusal) as caught:
                    await provider.services(make(), lambda: None)
                self.assertEqual(caught.exception.details["category"], name + "_service_unavailable")
                self.assertEqual(home.writes, 0)

    async def test_every_table_failure_is_classified(self):
        faults = {"denied": (AuthorizationError(), "provider_denied"),
                  "timeout": (HomeAssistantTimeoutError(SECRET), "provider_timeout"),
                  "unavailable": (HomeAssistantUnavailableError(SECRET), "provider_unavailable"),
                  "type": (TypeError(SECRET), "provider_unavailable")}
        for name, cls, refusal, make, entity, home, provider in self.each():
            for label, (fault, suffix) in faults.items():
                with self.subTest(family=name, fault=label):
                    home.services_error = fault
                    with self.assertRaises(refusal) as caught:
                        await provider.services(make(), lambda: None)
                    self.assertEqual(caught.exception.details["category"], name + "_" + suffix)
                    self.assertNotIn(SECRET, repr(caught.exception.details))

    async def test_a_malformed_or_oversize_table_is_refused(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            for label, table in (("list", []), ("oversize", {"d%d" % i: {} for i in range(513)})):
                with self.subTest(family=name, table=label):
                    home.services = table
                    with self.assertRaises(refusal) as caught:
                        await provider.services(make(), lambda: None)
                    self.assertEqual(caught.exception.details["category"],
                                     name + "_provider_response_malformed")


class ContractTests(EachFamily):
    LEGACY = {"fan": FAN_CONTRACTS[0], "helper": tuple(HELPER_SEMANTIC_CONTRACTS.values())[0]}

    def test_native_contracts_are_distinct_from_every_legacy_contract(self):
        self.assertEqual(FanProvider.native_contract, FAN_NATIVE_CONTRACT)
        self.assertEqual(PowerProvider.native_contract, POWER_NATIVE_CONTRACT)
        self.assertEqual(HelperProvider.native_contract, HELPER_NATIVE_CONTRACT)
        for cls in (FanProvider, PowerProvider, HelperProvider):
            self.assertNotIn(cls.native_contract, cls.legacy_contracts)

    async def test_a_legacy_receipt_is_readable_but_never_prepared_or_dispatched(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            legacy = cls.legacy_contracts[0]
            with self.subTest(family=name):
                # Recovery keeps reading the entity named by an old receipt.
                self.assertEqual((await provider.state(entity, lambda: None, contract=legacy))["entity_id"], entity)
                for attempt in (provider.services(make(), lambda: None, contract=legacy),
                                provider.dispatch(make(), lambda: None, contract=legacy)):
                    with self.assertRaises(refusal) as caught:
                        await attempt
                    self.assertEqual(caught.exception.details["category"], name + "_contract_retired")
                self.assertEqual(home.writes, 0)

    async def test_an_unknown_contract_is_refused_everywhere(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                for attempt in (provider.state(entity, lambda: None, contract="made-up-v9"),
                                provider.services(make(), lambda: None, contract="made-up-v9"),
                                provider.dispatch(make(), lambda: None, contract="made-up-v9")):
                    with self.assertRaises(refusal) as caught:
                        await attempt
                    self.assertEqual(caught.exception.details["category"], name + "_contract_unknown")
                self.assertEqual(home.writes, 0)

    async def test_the_native_contract_dispatches(self):
        for name, cls, refusal, make, entity, home, provider in self.each():
            with self.subTest(family=name):
                await provider.dispatch(make(), lambda: None, contract=cls.native_contract)
                self.assertEqual(home.writes, 1)


class LegacyFanBranchTests(unittest.IsolatedAsyncioTestCase):
    """S2 A: the legacy fan branch serves legacy receipts only."""

    class Runtime:
        def __init__(self, available):
            self.available, self.acquired = available, []

        async def reconcile_once(self, trigger):
            return None

        def route_status(self, requirements):
            return {"available": self.available}

        def acquire(self, requirements, **kwargs):
            self.acquired.append((tuple(requirements), kwargs))
            return object()

    class Prepared:
        def __init__(self, contract):
            self.provider_contract, self.core_binding, self.target = contract, None, None

    async def test_a_new_command_with_no_signed_route_never_takes_the_legacy_branch(self):
        runtime = self.Runtime(available=False)
        authority = FanCoreAuthority(runtime)
        self.assertIsNone(await authority.acquire(self.Prepared(None)))
        self.assertIsNone(await authority.acquire(self.Prepared(FAN_NATIVE_CONTRACT)))
        self.assertEqual(runtime.acquired, [])

    async def test_a_legacy_receipt_still_takes_it_for_recovery(self):
        runtime = self.Runtime(available=False)
        self.assertIsNotNone(await FanCoreAuthority(runtime).acquire(self.Prepared(FAN_CONTRACTS[0])))
        self.assertEqual(len(runtime.acquired), 1)


class ClassSweepTests(unittest.TestCase):
    def test_the_three_provider_modules_name_no_ha_mcp_tool(self):
        from pathlib import Path
        import ha_mcp_engineering.providers as providers
        root = Path(providers.__file__).parent
        for module in ("native_control", "upstream_fan", "upstream_power", "upstream_helper_value"):
            text = (root / (module + ".py")).read_text()
            for name in ("ha_get_state", "ha_list_services", "ha_call_service", "REQUIRED_TOOLS",
                         "authority_token", "UpstreamReadGateway"):
                self.assertNotIn(name, text, (module, name))


if __name__ == "__main__":
    unittest.main()
