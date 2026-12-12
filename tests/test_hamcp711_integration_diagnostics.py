"""HAMCP-711 (B11, J4): ``list_config_entries include_diagnostics``.

ha-mcp's ``ha_get_integration`` returns a config entry's diagnostics with
``diagnostics_data_path``, offset and limit; this is the native twin. Core
2026.12.2 serves the download on REST only and only to an administrator
(``diagnostics/__init__.py`` ``DownloadDiagnosticsView``, ``@http.require_admin``),
so a non-admin token is the classified reason ``admin_required`` and a 404
is ``diagnostics_not_available``. The whole payload is sanitized before any
window of it is shown. The call holds ``core.integration_diagnostics_read``
only when it opts in with an ``entry_id``, and the session sends only the
diagnostics GET it declared. Synthetic values only.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest
from urllib.parse import quote, unquote
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import BUDGET, ID_SECRET, SECRET, Base, SyntheticRest  # noqa: E402
from ha_mcp_engineering import paging  # noqa: E402
from ha_mcp_engineering.clients import paths  # noqa: E402
from ha_mcp_engineering.clients.rest import ExpectedHttpStatus  # noqa: E402
from ha_mcp_engineering.clients.single_read import SINGLE_READ  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError, ErrorCode, GovernanceError, HomeAssistantApiError, HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.ha_core_readmission import profiles, routes, source  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.probe_profiles import CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, diagnostics, service  # noqa: E402
from ha_mcp_engineering.sanitization import sanitize_untrusted_data  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search.core_reads import ReadResult  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402
from ha_mcp_engineering.tools.search import SEARCH  # noqa: E402
from tests.test_hamcp592_device_reads import core_device, core_entity  # noqa: E402

PROFILE = "core.integration_diagnostics_read"
# Computed from this branch's compiled contract.  A change to the contract
# text moves it (tests/test_hamcp329_298_profiles.py leaves the profile out of
# its release-tip digest and points here).
PINNED_FINGERPRINT = "sha256:f00c998db374ccf8b62f5af1b20c5fac4d78dd99ee05ab7c248b7f70815b1776"
ENTRY = "01SYNTHETICENTRYAAAAAAAAAA"
OTHER = "01SYNTHETICENTRYBBBBBBBBBB"
DEVICE = "0123456789abcdef0123456789abcdef"
ENTRY_ROUTE = f"/diagnostics/config_entry/{ENTRY}"
DEVICE_ROUTE = f"/diagnostics/config_entry/{ENTRY}/device/{DEVICE}"
TEMPLATES = frozenset({"/diagnostics/config_entry/{}", "/diagnostics/config_entry/{}/device/{}"})
PASSWORD_NEEDLE = "synthetic-diagnostics-password-needle"
ADMIN_CHECK = "auth/current_user"


def current_user(is_admin):
    # Core 2026.12.2 ``auth/current_user`` reply shape; synthetic values only.
    return {"id": "0123456789abcdef0123456789abcdee", "name": "Synthetic caller", "is_owner": False,
            "is_admin": is_admin, "credentials": [], "mfa_modules": []}


def entry(entry_id, **extra):
    row = {"entry_id": entry_id, "domain": "synthetic_integration", "title": f"Synthetic {entry_id[-3:]}",
           "state": "loaded", "reason": None, "disabled_by": None, "source": "user"}
    row.update(extra)
    return row


def payload(**data):
    # Core 2026.12.2 ``_async_get_json_file_response`` top-level keys.
    body = {
        "home_assistant": {"installation_type": "Synthetic", "version": "2026.12.2"},
        "custom_components": {},
        "integration_manifest": {"domain": "synthetic_integration", "name": "Synthetic"},
        "setup_times": {},
        "data": data or {"entry": {"title": "Synthetic", "data": {"host": "**REDACTED**"}},
                         "nodes": [{"node_id": index, "status": "alive"} for index in range(3)]},
        "issues": [],
    }
    return body


class DiagnosticsRest(SyntheticRest):
    """``SyntheticRest`` that honours ``expected_statuses`` (an int value is
    that HTTP status) and records the keyword arguments of every request."""

    def __init__(self, values, calls):
        super().__init__(values, calls)
        self.kwargs: list = []
        self.single_read: list = []

    async def request(self, method, path, **kwargs):
        self.kwargs.append(kwargs)
        self.single_read.append(SINGLE_READ.get())
        value = self.values.get(str(path))
        if type(value) is int:
            self.calls.append(("rest", method, str(path)))
            if value in kwargs.get("expected_statuses", ()):
                return ExpectedHttpStatus(value)
            raise HomeAssistantApiError("synthetic status")
        return await super().request(method, path, **kwargs)


class DiagnosticsBase(Base):
    def setUp(self):
        super().setUp()
        self.rest = DiagnosticsRest(self.values, self.calls)
        self.values["config_entries/get"] = [entry(ENTRY), entry(OTHER)]
        self.values["logger/log_info"] = []
        self.values[ENTRY_ROUTE] = payload()
        # R713-02: the admin check every diagnostics read sends first.
        self.values[ADMIN_CHECK] = current_user(True)
        self.sessions: list = []

    def factory(self, reads):
        self.sessions.append(tuple(reads))
        return super().factory(reads)

    async def run_list(self, budget=BUDGET, **arguments):
        request = contracts.validate_list_arguments(arguments, contracts.CONFIG_ENTRIES)
        return await service.list_config_entries(request, session_factory=self.factory,
                                                 known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                                 budget=budget)

    def rest_sent(self):
        return [call[1:] for call in self.calls if call[0] == "rest"]

    def assertRefused(self, reason, error):
        self.assertIs(type(error.exception), GovernanceError)
        self.assertEqual(error.exception.details, {"reason": reason})


class ArgumentTests(unittest.TestCase):
    def validate(self, **arguments):
        return contracts.validate_list_arguments(arguments, contracts.CONFIG_ENTRIES)

    def test_paths_are_json_pointers_and_nothing_else(self):
        for path in ("", "/", "/data", "/data/nodes/0", "/data/a.b", "/data/a~1b", "/data/~0", "/data/ space"):
            with self.subTest(path=path):
                self.assertEqual(self.validate(include_diagnostics=True, diagnostics_path=path)
                                 .get("diagnostics_path"), path)
        for path in ("data", "/a~2", "/a~", "/a\x00", "/a\n", "/a\x7f", "/x" * 33, "/" + "a" * 1024, 7, ["/data"]):
            with self.subTest(path=path), self.assertRaises(GovernanceError):
                self.validate(include_diagnostics=True, diagnostics_path=path)

    def test_offset_and_limit_are_bounded_integers(self):
        top = contracts.MAX_DIAGNOSTICS_OFFSET
        self.assertEqual(self.validate(diagnostics_offset=0).get("diagnostics_offset"), "0")
        self.assertEqual(self.validate(diagnostics_offset=top).get("diagnostics_offset"), str(top))
        self.assertEqual(self.validate(diagnostics_limit=1).get("diagnostics_limit"), "1")
        self.assertEqual(self.validate(diagnostics_limit=top).get("diagnostics_limit"), str(top))
        for name, value in (("diagnostics_offset", -1), ("diagnostics_offset", top + 1),
                            ("diagnostics_limit", 0), ("diagnostics_limit", top + 1),
                            ("diagnostics_offset", True), ("diagnostics_limit", False),
                            ("diagnostics_offset", "1"), ("diagnostics_limit", 1.0)):
            with self.subTest(name=name, value=value), self.assertRaises(GovernanceError):
                self.validate(**{name: value})

    def test_include_diagnostics_is_a_boolean(self):
        self.assertEqual(self.validate(include_diagnostics=False).get("include_diagnostics"), "false")
        for value in ("true", 1, 0):
            with self.subTest(value=value), self.assertRaises(GovernanceError):
                self.validate(include_diagnostics=value)

    def test_the_offset_and_limit_patterns_never_match(self):
        # Bounded filters are checked by type and range only; their pattern is a
        # never-matching sentinel, so a string can never pass as a number.
        self.assertIsNone(contracts.UNUSED.fullmatch(""))
        self.assertIsNone(contracts.UNUSED.fullmatch("1"))

    def test_device_id_grammar_is_core_random_uuid_hex(self):
        self.assertEqual(core.diagnostics_arguments(ENTRY, DEVICE), (ENTRY, DEVICE))
        self.assertEqual(core.diagnostics_arguments(ENTRY), (ENTRY, None))
        for entry_id, device_id in ((ENTRY, DEVICE.upper()), (ENTRY, DEVICE[:-1]), (ENTRY, DEVICE + "0"),
                                    (ENTRY, "../" + DEVICE[3:]), ("a/b", None), ("", None), (7, None),
                                    (ENTRY, 7), ("a" * 65, None)):
            with self.subTest(entry_id=entry_id, device_id=device_id), self.assertRaises(core.CoreReadError):
                core.diagnostics_arguments(entry_id, device_id)


class LeaseTests(unittest.TestCase):
    def test_the_call_holds_the_profile_only_when_it_opts_in_with_an_entry(self):
        plain = routes.static_tool_requirements("list_config_entries", {})
        self.assertNotIn(PROFILE, plain)
        self.assertEqual(routes.static_tool_requirements("list_config_entries",
                                                         {"entry_id": ENTRY, "include_diagnostics": True}),
                         (*plain, PROFILE))
        for arguments in ({"include_diagnostics": True}, {"entry_id": ENTRY},
                          {"entry_id": ENTRY, "include_diagnostics": False},
                          {"entry_id": ENTRY, "include_diagnostics": "true"},
                          {"entry_id": "", "include_diagnostics": True}, None):
            with self.subTest(arguments=arguments):
                self.assertEqual(routes.static_tool_requirements("list_config_entries", arguments), plain)

    def test_the_reads_name_only_the_diagnostics_profile_and_rest_get(self):
        for name in ("config_entry_diagnostics", "device_diagnostics"):
            read = core.READS[name]
            with self.subTest(name=name):
                self.assertEqual((read.transport, read.requirement, read.attested), ("rest", PROFILE, False))
                self.assertTrue(read.command.startswith("GET /diagnostics/config_entry/"))
                self.assertEqual(core.requirements_for((name,)), (PROFILE,))
        self.assertEqual(core.REQUIREMENT_ORDER[-1], PROFILE)

    def test_the_profile_is_a_runtime_inspection_profile_admitted_on_two_checks(self):
        (profile,) = profiles.CORE_INTEGRATION_DIAGNOSTICS_PROFILES
        self.assertIn(profile, profiles.CORE_RUNTIME_CAPABILITY_PROFILES)
        self.assertEqual(profile.capability_id, PROFILE)
        self.assertEqual(profile.capability_class.value, "integration_inspection_metadata_read")
        self.assertEqual(profile.adapter_id, "compiled-core-integration-diagnostics-read-v1")
        self.assertEqual(profile.required_checks,
                         ("rest_config_version_match", "rest_config_components_include_diagnostics"))
        self.assertEqual(profile.contract_fingerprint, PINNED_FINGERPRINT)
        self.assertEqual(profile.profile_id, "core_integration_diagnostics_read_v1")
        self.assertFalse(profile.capability_class.mutation_capable)
        others = [p for p in profiles.CORE_RUNTIME_CAPABILITY_PROFILES if p.capability_id != PROFILE]
        self.assertNotIn(PINNED_FINGERPRINT, {p.contract_fingerprint for p in others})

    def test_the_profile_is_never_compiled_or_signed_authority(self):
        self.assertNotIn(PROFILE, {p.capability_id for p in profiles.CORE_CAPABILITY_PROFILES})
        # Listed in the F3 entry set only so it stays "compiled minus shipped";
        # no F3 identity requires it.
        self.assertIn(PROFILE, routes.F3_ENTRY_ADMISSION_PROFILES)
        for version, _commit, _digest in profiles.SUPPORTED_CORE_RELEASES:
            with self.subTest(version=version):
                self.assertNotIn(PROFILE, {item.capability_ids[0]
                                           for item in profiles.compiled_exact_authority(version)})


class AdmissionTests(unittest.TestCase):
    def evidence(self, rest_config):
        version = "2026.12.2"
        return source.capability_evidence_for_probes(
            version=version, probe_profile=CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE,
            include_entity_metadata=True, rest_config=rest_config,
            websocket_config={"version": version},
            states=[{"entity_id": "sensor.synthetic", "state": "ready", "attributes": {}}],
            services=[{"domain": "input_boolean", "services": {}}],
            websocket_results={})

    def ids(self, rest_config):
        return [item["capability_id"] for item in self.evidence(rest_config)]

    def test_admitted_by_the_loaded_diagnostics_component(self):
        evidence = [item for item in self.evidence({"version": "2026.12.2", "components": ["diagnostics"]})
                    if item["capability_id"] == PROFILE]
        self.assertEqual(len(evidence), 1)
        (profile,) = profiles.CORE_INTEGRATION_DIAGNOSTICS_PROFILES
        self.assertEqual(evidence[0]["passed_checks"], list(profile.required_checks))
        self.assertEqual(evidence[0]["semantic_fingerprint"], profile.contract_fingerprint)

    def test_not_admitted_without_the_component_or_a_matching_version(self):
        for rest_config in ({"version": "2026.12.2"}, {"version": "2026.12.2", "components": []},
                            {"version": "2026.12.2", "components": "diagnostics"},
                            {"version": "2026.12.2", "components": ["diagnostics_x", "frontend"]},
                            {"version": "2026.12.1", "components": ["diagnostics"]}):
            with self.subTest(rest_config=rest_config):
                self.assertNotIn(PROFILE, self.ids(rest_config))


class SessionTests(DiagnosticsBase):
    async def test_the_session_sends_exactly_its_declared_get_once(self):
        session = self.factory(("config_entry_diagnostics",))
        result = await session.diagnostics(ENTRY)
        self.assertEqual(result.status, core.COMPLETE)
        self.assertEqual(self.rest_sent(), [("GET", ENTRY_ROUTE)])
        self.assertEqual(self.rest.kwargs, [{"expected_statuses": frozenset({401, 403, 404})}])
        self.assertEqual(self.rest.single_read, [True])
        self.assertFalse(SINGLE_READ.get())

    async def test_the_device_route_is_sent_for_a_device(self):
        self.values[DEVICE_ROUTE] = payload()
        result = await self.factory(("device_diagnostics",)).diagnostics(ENTRY, DEVICE)
        self.assertEqual(result.status, core.COMPLETE)
        self.assertEqual(self.rest_sent(), [("GET", DEVICE_ROUTE)])

    async def test_an_undeclared_read_sends_nothing(self):
        for reads, device in ((("config_entry_diagnostics",), DEVICE), (("device_diagnostics",), None),
                              (("config_entries",), None)):
            with self.subTest(reads=reads, device=device):
                session = self.factory(reads)
                with self.assertRaises(Exception):
                    await session.diagnostics(ENTRY, device)
        self.assertEqual(self.rest_sent(), [])

    async def test_bad_arguments_send_nothing(self):
        session = self.factory(("config_entry_diagnostics", "device_diagnostics"))
        for entry_id, device in (("a/b", None), (ENTRY, "x" * 32), (ENTRY, DEVICE.upper())):
            with self.subTest(entry_id=entry_id, device=device), self.assertRaises(core.CoreReadError):
                await session.diagnostics(entry_id, device)
        self.assertEqual(self.rest_sent(), [])

    async def test_refusals_are_classified(self):
        for status, reason in ((401, "permission_failure"), (403, "permission_failure"),
                               (404, "diagnostics_not_available")):
            with self.subTest(status=status):
                self.values[ENTRY_ROUTE] = status
                result = await self.factory(("config_entry_diagnostics",)).diagnostics(ENTRY)
                self.assertEqual((result.status, result.reason), (core.UNAVAILABLE, reason))

    async def test_any_other_status_is_unavailable_not_a_crash(self):
        self.values[ENTRY_ROUTE] = 500
        result = await self.factory(("config_entry_diagnostics",)).diagnostics(ENTRY)
        self.assertEqual(result.status, core.UNAVAILABLE)

    async def test_a_payload_without_data_is_invalid_and_extra_keys_are_drift(self):
        self.values[ENTRY_ROUTE] = {"home_assistant": {}}
        result = await self.factory(("config_entry_diagnostics",)).diagnostics(ENTRY)
        self.assertEqual((result.status, result.reason), (core.UNAVAILABLE, "invalid_response"))
        self.values[ENTRY_ROUTE] = ["data"]
        result = await self.factory(("config_entry_diagnostics",)).diagnostics(ENTRY)
        self.assertEqual((result.status, result.reason), (core.UNAVAILABLE, "invalid_response"))
        self.values[ENTRY_ROUTE] = {**payload(), "synthetic_new_key": 1}
        result = await self.factory(("config_entry_diagnostics",)).diagnostics(ENTRY)
        self.assertEqual((result.status, set(result.partial)), (core.PARTIAL, {"field_drift"}))

    async def test_the_profile_must_be_admitted_before_a_session_exists(self):
        self.core.unavailable = {PROFILE}
        with self.assertRaises(core.CoreReadError) as error:
            self.factory(("config_entry_diagnostics",))
        self.assertEqual(error.exception.reason, "authority_unavailable")
        self.assertEqual(self.rest_sent(), [])


class ServiceTests(DiagnosticsBase):
    async def test_the_default_listing_reads_no_diagnostics(self):
        reply = await self.run_list(entry_id=ENTRY)
        self.assertNotIn("diagnostics", reply)
        self.assertEqual(self.rest_sent(), [])
        self.assertTrue(all("config_entry_diagnostics" not in reads for reads in self.sessions))
        reply = await self.run_list(entry_id=ENTRY, include_diagnostics=False)
        self.assertNotIn("diagnostics", reply)
        self.assertEqual(self.rest_sent(), [])

    async def test_one_entrys_whole_payload_is_returned_sanitized(self):
        reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True)
        block = reply["diagnostics"]
        self.assertEqual(reply["total"], 1)
        self.assertEqual((block["status"], block["partial_reasons"]), ("complete", []))
        self.assertEqual((block["entry_id"], block["device_id"], block["path"]), (ENTRY, None, ""))
        self.assertEqual((block["kind"], block["total"], block["offset"], block["next_offset"]),
                         ("object", 6, 0, None))
        self.assertEqual(block["value"], payload())
        self.assertEqual(block["omitted"], [])
        self.assertEqual(block["redaction"]["core_redacted_field_count"], 1)
        text = json.dumps(payload(), separators=(",", ":"))
        self.assertEqual(block["payload_sha256"], hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(block["payload_chars"], len(text))
        self.assertEqual(self.rest_sent(), [("GET", ENTRY_ROUTE)])
        self.assertIn(("config_entry_diagnostics",), self.sessions)

    async def test_an_opt_in_without_an_entry_or_a_window_without_opt_in_is_refused(self):
        for arguments in ({"include_diagnostics": True},
                          {"entry_id": ENTRY, "diagnostics_path": "/data"},
                          {"entry_id": ENTRY, "diagnostics_offset": 0},
                          {"entry_id": ENTRY, "diagnostics_limit": 1},
                          {"entry_id": ENTRY, "include_diagnostics": False, "diagnostics_path": "/data"}):
            with self.subTest(arguments=arguments), self.assertRaises(GovernanceError) as error:
                await self.run_list(**arguments)
            self.assertRefused("invalid_arguments", error)
        self.assertEqual(self.rest_sent(), [])

    async def test_an_unknown_entry_reads_nothing(self):
        reply = await self.run_list(entry_id="01SYNTHETICENTRYZZZZZZZZZZ", include_diagnostics=True)
        self.assertEqual(reply["diagnostics"]["status"], "not_applicable")
        self.assertEqual(reply["diagnostics"]["reason"], "entry_not_found")
        self.assertEqual(self.rest_sent(), [])

    async def test_a_non_admin_token_is_admin_required_and_the_rows_are_served(self):
        for status in (401, 403):
            with self.subTest(status=status):
                self.values[ENTRY_ROUTE] = status
                reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True)
                self.assertEqual(reply["total"], 1)
                self.assertEqual(reply["config_entries"][0]["entry_id"], ENTRY)
                self.assertEqual((reply["diagnostics"]["status"], reply["diagnostics"]["reason"]),
                                 ("unavailable", "admin_required"))
                self.assertIn("diagnostics_unavailable", reply["partial_reasons"])

    async def test_not_found_is_diagnostics_not_available(self):
        self.values[ENTRY_ROUTE] = 404
        reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True)
        self.assertEqual(reply["diagnostics"]["reason"], "diagnostics_not_available")
        self.assertIn("diagnostics_unavailable", reply["partial_reasons"])

    async def test_an_unadmitted_profile_is_authority_unavailable_and_sends_nothing(self):
        self.core.unavailable = {PROFILE}
        reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True)
        self.assertEqual(reply["total"], 1)
        self.assertEqual((reply["diagnostics"]["status"], reply["diagnostics"]["reason"]),
                         ("unavailable", "authority_unavailable"))
        self.assertEqual(self.rest_sent(), [])

    async def test_a_transport_failure_is_unavailable_with_a_closed_reason(self):
        self.values[ENTRY_ROUTE] = HomeAssistantApiError("synthetic failure")
        reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True)
        block = reply["diagnostics"]
        self.assertEqual(block["status"], "unavailable")
        self.assertIn(block["reason"], diagnostics.UNAVAILABLE_REASONS)
        self.assertEqual(self.rest_sent(), [("GET", ENTRY_ROUTE)])

    async def test_secrets_anywhere_in_the_payload_never_reach_the_reply(self):
        self.values[ENTRY_ROUTE] = payload(
            config={"password": PASSWORD_NEEDLE, "nested": [{"note": f"value {SECRET}"}]})
        reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True,
                                    diagnostics_path="/data/config/nested/0")
        text = json.dumps(reply)
        self.assertNotIn(PASSWORD_NEEDLE, text)
        self.assertNotIn(SECRET, text)
        block = reply["diagnostics"]
        self.assertEqual(block["status"], "partial")
        self.assertIn("redacted_by_policy", block["partial_reasons"])
        # The counts cover the whole payload, not only the window.
        self.assertGreaterEqual(block["redaction"]["redacted_field_count"], 2)
        self.assertIn("diagnostics_partial", reply["partial_reasons"])

    async def test_the_digest_is_of_the_sanitized_payload_and_stable_across_pages(self):
        self.values[ENTRY_ROUTE] = payload(config={"password": PASSWORD_NEEDLE})
        first = (await self.run_list(entry_id=ENTRY, include_diagnostics=True,
                                     diagnostics_path="/data"))["diagnostics"]
        second = (await self.run_list(entry_id=ENTRY, include_diagnostics=True,
                                      diagnostics_path="/home_assistant"))["diagnostics"]
        self.assertEqual(first["payload_sha256"], second["payload_sha256"])
        raw = json.dumps(self.values[ENTRY_ROUTE], separators=(",", ":"))
        self.assertNotEqual(first["payload_sha256"], hashlib.sha256(raw.encode()).hexdigest())
        self.values[ENTRY_ROUTE]["data"]["config"]["port"] = 1
        third = (await self.run_list(entry_id=ENTRY, include_diagnostics=True,
                                     diagnostics_path="/data"))["diagnostics"]
        self.assertNotEqual(first["payload_sha256"], third["payload_sha256"])

    async def test_paths_reach_keys_with_dots_slashes_and_list_items(self):
        self.values[ENTRY_ROUTE] = payload(**{"a.b": {"c/d": ["zero", "one"], "~t": 3}})
        cases = (("/data/a.b/c~1d/1", "one"), ("/data/a.b/~0t", 3), ("/data/a.b/c~1d", ["zero", "one"]))
        for path, value in cases:
            with self.subTest(path=path):
                block = (await self.run_list(entry_id=ENTRY, include_diagnostics=True,
                                             diagnostics_path=path))["diagnostics"]
                self.assertEqual((block["status"], block["value"]), ("complete", value))

    async def test_a_missing_path_and_an_offset_past_the_end_are_named(self):
        for path in ("/data/missing", "/data/nodes/3", "/data/nodes/01", "/data/nodes/-1", "/data/entry/title/x"):
            with self.subTest(path=path):
                block = (await self.run_list(entry_id=ENTRY, include_diagnostics=True,
                                             diagnostics_path=path))["diagnostics"]
                self.assertEqual((block["status"], block["reason"]), ("unavailable", "path_not_found"))
        block = (await self.run_list(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data/nodes",
                                     diagnostics_offset=4))["diagnostics"]
        self.assertEqual((block["status"], block["reason"]), ("unavailable", "offset_out_of_range"))
        block = (await self.run_list(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data/nodes",
                                     diagnostics_offset=3))["diagnostics"]
        self.assertEqual((block["status"], block["value"], block["next_offset"]), ("complete", [], None))

    async def test_offset_and_limit_page_a_list_and_a_mapping(self):
        block = (await self.run_list(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data/nodes",
                                     diagnostics_offset=1, diagnostics_limit=1))["diagnostics"]
        self.assertEqual((block["kind"], block["total"], block["offset"], block["next_offset"]),
                         ("array", 3, 1, 2))
        self.assertEqual(block["value"], [{"node_id": 1, "status": "alive"}])
        block = (await self.run_list(entry_id=ENTRY, include_diagnostics=True,
                                     diagnostics_offset=4, diagnostics_limit=1))["diagnostics"]
        self.assertEqual((block["kind"], block["total"], block["next_offset"]), ("object", 6, 5))
        self.assertEqual(block["value"], {"data": payload()["data"]})

    async def test_a_large_list_pages_inside_the_budget_and_covers_every_item(self):
        nodes = [{"node_id": index, "text": "x" * 400} for index in range(300)]
        self.values[ENTRY_ROUTE] = payload(nodes=nodes)
        seen, offset, pages = [], 0, 0
        while offset is not None:
            reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data/nodes",
                                        diagnostics_offset=offset)
            self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), BUDGET)
            block = reply["diagnostics"]
            self.assertEqual(block["offset"], offset)
            seen.extend(block["value"])
            offset, pages = block["next_offset"], pages + 1
        self.assertEqual(seen, nodes)
        self.assertGreater(pages, 1)

    async def test_an_entry_too_large_for_any_reply_is_named_not_cut(self):
        big = "y" * 8000
        self.values[ENTRY_ROUTE] = payload(nodes=[{"i": 0}, {"blob": [big] * 10}, {"i": 2}])
        block = (await self.run_list(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data/nodes",
                                     budget=20_000))["diagnostics"]
        self.assertEqual(block["status"], "partial")
        self.assertIn("entries_omitted", block["partial_reasons"])
        self.assertEqual(block["value"], [{"i": 0}, None, {"i": 2}])
        (stub,) = block["omitted"]
        self.assertEqual((stub["at"], stub["kind"], stub["size"]), (1, "object", 1))
        self.assertGreater(stub["chars"], 20_000)
        self.assertNotIn(big, json.dumps(block))

    async def test_a_reply_too_small_for_the_block_is_refused_not_cut(self):
        with self.assertRaises(GovernanceError):
            await self.run_list(entry_id=ENTRY, include_diagnostics=True, budget=1_500)

    async def test_the_whole_reply_stays_inside_the_budget(self):
        self.values[ENTRY_ROUTE] = payload(blob="z" * 4000, more=["w" * 4000] * 40)
        for budget in (6_000, 12_000, BUDGET):
            with self.subTest(budget=budget):
                reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data",
                                            budget=budget)
                self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), budget)

    async def test_a_block_larger_than_its_room_is_refused_not_served(self):
        # The reply's own bound holds even if the block's sizing were wrong.
        async def oversized(*args, **kwargs):
            return {"status": "complete", "value": "v" * BUDGET}

        with patch.object(service.diagnostics, "read_block", oversized), \
                self.assertRaises(GovernanceError) as error:
            await self.run_list(entry_id=ENTRY, include_diagnostics=True)
        self.assertEqual(error.exception.details["reason"], "page_exceeds_response_limit")


class WindowTests(unittest.TestCase):
    HEAD = {"status": "complete", "partial_reasons": sorted(diagnostics.PARTIAL_REASONS)}

    def window(self, target, offset=0, limit=None, room=2_000):
        return diagnostics._window(target, offset, limit, room, self.HEAD, "list_config_entries")

    def test_a_scalar_is_whole_or_a_stub(self):
        self.assertEqual(self.window("short")["value"], "short")
        block = self.window("s" * 5_000)
        self.assertIsNone(block["value"])
        self.assertEqual(block["omitted"], [{"at": None, "kind": "scalar", "size": None, "chars": 5_002}])

    def test_a_page_never_stalls(self):
        block = self.window(["a" * 100] * 50)
        self.assertGreater(block["next_offset"], 0)
        self.assertLess(len(json.dumps(block, separators=(",", ":"))), 2_000)

    def base(self, kind, value):
        return len(json.dumps({**self.HEAD, "kind": kind, "total": 1, "offset": 0, "value": value,
                               "omitted": [], "next_offset": diagnostics._WORST_OFFSET},
                              separators=(",", ":")))

    def test_a_room_smaller_than_the_head_is_refused(self):
        # An empty list and a scalar have no entry that could stall the page,
        # so the head's own size is what refuses them.
        for target in ([1], [], {}, "x"):
            with self.subTest(target=target), self.assertRaises(GovernanceError):
                self.window(target, room=100)

    def test_a_first_entry_whose_stub_cannot_fit_is_refused_not_an_empty_page(self):
        room = self.base("array", []) + 10
        with self.assertRaises(GovernanceError) as error:
            self.window(["a" * 1_000], room=room)
        self.assertEqual(error.exception.details["reason"], "page_exceeds_response_limit")

    def test_the_head_is_sized_for_the_worst_next_offset(self):
        block = self.window(list(range(5_000)), room=2_000)
        worst = {**block, "next_offset": diagnostics._WORST_OFFSET}
        self.assertLessEqual(len(json.dumps(worst, separators=(",", ":"))), 2_000)

    def test_path_segments_unescape_in_rfc6901_order(self):
        self.assertEqual(diagnostics.path_segments(""), ())
        self.assertEqual(diagnostics.path_segments("/"), ("",))
        self.assertEqual(diagnostics.path_segments("/a~01"), ("a~1",))
        self.assertEqual(diagnostics.path_segments("/a~1b/c"), ("a/b", "c"))

    def test_unavailable_reasons_are_closed(self):
        self.assertEqual(diagnostics.unavailable("permission_failure", ENTRY, None)["reason"], "admin_required")
        self.assertEqual(diagnostics.unavailable("synthetic_unknown", ENTRY, None)["reason"], "source_unavailable")
        self.assertNotIn("permission_failure", diagnostics.UNAVAILABLE_REASONS)


class ReadBlockTests(unittest.IsolatedAsyncioTestCase):
    async def block(self, result, **overrides):
        session = SimpleNamespace(sources=(), diagnostics=None)

        async def read(entry_id, device_id=None):
            return result

        session.diagnostics = read
        arguments = dict(path="", offset=0, limit=None, known_secrets=(SECRET,), room=BUDGET,
                         feature="list_config_entries")
        arguments.update(overrides)
        return await diagnostics.read_block(lambda reads: session, ENTRY, None, **arguments)

    async def test_sanitization_failure_is_unavailable(self):
        result = ReadResult("config_entry_diagnostics", core.COMPLETE, value=payload())
        # A failed-closed result is refused even when it still carries a payload.
        for value in (None, payload()):
            with self.subTest(value=value), patch.object(
                    diagnostics, "sanitize_untrusted_data",
                    return_value=SimpleNamespace(failed_closed=True, value=value)):
                block = await self.block(result)
            self.assertEqual((block["status"], block["reason"]), ("unavailable", "sanitization_failed"))

    async def test_a_window_larger_than_its_room_is_refused_not_served(self):
        # The block's own bound holds even if the window's sizing were wrong.
        def oversized(target, offset, limit, room, head, feature):
            return {**head, "value": "v" * (room + 1), "omitted": []}

        result = ReadResult("config_entry_diagnostics", core.COMPLETE, value=payload())
        with patch.object(diagnostics, "_window", oversized), self.assertRaises(GovernanceError) as error:
            await self.block(result)
        self.assertEqual(error.exception.details["reason"], "page_exceeds_response_limit")

    async def test_long_text_is_truncated_and_named(self):
        result = ReadResult("config_entry_diagnostics", core.COMPLETE,
                            value=payload(text="t" * (diagnostics.MAX_DIAGNOSTICS_TEXT * 2)))
        block = await self.block(result, path="/data/text")
        self.assertIn("truncated_text", block["partial_reasons"])
        # The sanitizer keeps MAX_DIAGNOSTICS_TEXT characters and adds its own marker.
        self.assertLess(len(block["value"]), diagnostics.MAX_DIAGNOSTICS_TEXT + 64)
        self.assertTrue(block["value"].startswith("t" * diagnostics.MAX_DIAGNOSTICS_TEXT))


DEVICE_ENTITY = "light.synthetic_diagnostics"
OTHER_DEVICE = "fedcba9876543210fedcba9876543210"
OTHER_DEVICE_ROUTE = f"/diagnostics/config_entry/{OTHER}/device/{OTHER_DEVICE}"


class RouteLeaseTests(unittest.TestCase):
    """D21: exactly two diagnostics route templates, each sent only under
    its own declared read, whose lease is the diagnostics profile."""

    def test_paths_carry_exactly_the_two_diagnostics_templates(self):
        self.assertEqual({t for t in paths.ROUTE_TEMPLATES if t.startswith("/diagnostics/")}, TEMPLATES)

    def test_each_template_belongs_to_one_read_under_the_diagnostics_lease(self):
        for template, name in (("/diagnostics/config_entry/{}", "config_entry_diagnostics"),
                               ("/diagnostics/config_entry/{}/device/{}", "device_diagnostics")):
            with self.subTest(template=template):
                read = core.READS[name]
                self.assertEqual((read.transport, read.requirement), ("rest", PROFILE))
                method, route = read.command.split(" ", 1)
                self.assertEqual((method, __import__("re").sub(r"\{[a-z_]+\}", "{}", route)),
                                 ("GET", template))

    def test_list_devices_holds_the_profile_only_on_an_opted_in_exact_lookup(self):
        plain = routes.static_tool_requirements("list_devices", {"device_id": DEVICE})
        self.assertNotIn(PROFILE, plain)
        for lookup in ({"device_id": DEVICE}, {"entity_id": DEVICE_ENTITY}):
            with self.subTest(lookup=lookup):
                self.assertEqual(
                    set(routes.static_tool_requirements("list_devices", {**lookup, "include_diagnostics": True})),
                    {*routes.static_tool_requirements("list_devices", lookup), PROFILE})
        for arguments in ({"include_diagnostics": True}, {"device_id": DEVICE, "include_diagnostics": False},
                          {"device_id": DEVICE, "include_diagnostics": "true"},
                          {"device_id": "", "include_diagnostics": True},
                          {"detail_level": "full", "include_diagnostics": True}, None):
            with self.subTest(arguments=arguments):
                self.assertNotIn(PROFILE, routes.static_tool_requirements("list_devices", arguments))


class DeviceDiagnosticsBase(DiagnosticsBase):
    """``list_devices`` over the synthetic WebSocket registries and the
    REST diagnostics read, through the factory ``application.py`` configures."""

    def setUp(self):
        super().setUp()
        self.values["config/device_registry/list"] = [
            core_device(DEVICE, config_entries=[ENTRY], primary_config_entry=ENTRY),
            core_device(OTHER_DEVICE, config_entries=[ENTRY, OTHER], primary_config_entry=OTHER),
        ]
        self.values["config/entity_registry/list"] = [core_entity(DEVICE_ENTITY, DEVICE)]
        self.values[DEVICE_ROUTE] = payload()
        self.values[OTHER_DEVICE_ROUTE] = payload()

    def device(self, device_id, **changes):
        rows = self.values["config/device_registry/list"]
        for row in rows:
            if row["id"] == device_id:
                row.update(changes)

    async def call(self, **arguments):
        with patch.object(compatibility, "WEBSOCKET_CLIENT", new=self.socket), \
                patch.object(SEARCH, "session_factory", new=self.factory):
            return json.loads(await compatibility.list_devices(**arguments))

    async def call_registered(self, **arguments):
        tool = compatibility.mcp._tool_manager.get_tool("list_devices")
        with patch.object(compatibility, "WEBSOCKET_CLIENT", new=self.socket), \
                patch.object(SEARCH, "session_factory", new=self.factory):
            return json.loads(await tool.fn_metadata.call_fn_with_arg_validation(
                tool.fn, tool.is_async, arguments, None))

    async def block(self, **arguments):
        reply = await self.call(**arguments)
        self.assertIs(reply["success"], True, reply)
        return reply["data"]

    async def refused(self, field, reason, **arguments):
        reply = await self.call(**arguments)
        self.assertIs(reply["success"], False, reply)
        self.assertEqual(reply["details"], {"field": field, "reason": reason})
        self.assertEqual(self.calls, [], "a refusal happens before any Core read")


class DeviceOptInTests(DeviceDiagnosticsBase):
    async def test_never_by_default(self):
        for arguments in ({"device_id": DEVICE}, {"entity_id": DEVICE_ENTITY},
                          {"device_id": DEVICE, "include_diagnostics": False}, {}):
            with self.subTest(arguments=arguments):
                self.calls.clear()
                data = await self.block(**arguments)
                self.assertNotIn("diagnostics", data)
                self.assertEqual(self.rest_sent(), [])
                self.assertEqual(admin_checks(self.calls), [])
        self.assertEqual(self.sessions, [])

    async def test_a_lookup_reads_its_devices_download_once_under_its_declared_read(self):
        for lookup in ({"device_id": DEVICE}, {"entity_id": DEVICE_ENTITY}):
            with self.subTest(lookup=lookup):
                self.calls.clear()
                self.sessions.clear()
                data = await self.block(include_diagnostics=True, **lookup)
                self.assertEqual([row["id"] for row in data["devices"]], [DEVICE])
                block = data["diagnostics"]
                self.assertEqual((block["status"], block["entry_id"], block["device_id"], block["path"]),
                                 ("complete", ENTRY, DEVICE, ""))
                self.assertEqual(block["value"], payload())
                self.assertEqual(self.rest_sent(), [("GET", DEVICE_ROUTE)])
                self.assertEqual(self.sessions, [("device_diagnostics",)])

    async def test_the_primary_entry_is_used_for_a_device_in_several(self):
        data = await self.block(device_id=OTHER_DEVICE, include_diagnostics=True)
        self.assertEqual(data["diagnostics"]["entry_id"], OTHER)
        self.assertEqual(self.rest_sent(), [("GET", OTHER_DEVICE_ROUTE)])

    async def test_no_entry_or_an_ambiguous_one_or_no_device_reads_nothing(self):
        cases = (
            ({"config_entries": [], "primary_config_entry": None}, DEVICE, "no_config_entry"),
            ({"config_entries": [ENTRY, OTHER], "primary_config_entry": None}, DEVICE,
             "config_entry_ambiguous"),
            ({"config_entries": [ENTRY, OTHER], "primary_config_entry": "01SYNTHETICENTRYCCCCCCCCCC"},
             DEVICE, "config_entry_ambiguous"),
            ({}, "0" * 32, "device_not_found"),
        )
        for changes, device_id, reason in cases:
            with self.subTest(reason=reason, changes=changes):
                self.setUp()
                self.device(DEVICE, **changes)
                data = await self.block(device_id=device_id, include_diagnostics=True)
                self.assertEqual((data["diagnostics"]["status"], data["diagnostics"]["reason"]),
                                 ("not_applicable", reason))
                self.assertEqual(self.rest_sent(), [])
                self.assertEqual(self.sessions, [])

    async def test_a_non_admin_token_is_admin_required_and_the_row_is_served(self):
        for status in (401, 403):
            with self.subTest(status=status):
                self.values[DEVICE_ROUTE] = status
                data = await self.block(device_id=DEVICE, include_diagnostics=True)
                self.assertEqual([row["id"] for row in data["devices"]], [DEVICE])
                self.assertEqual((data["diagnostics"]["status"], data["diagnostics"]["reason"]),
                                 ("unavailable", "admin_required"))

    async def test_no_session_factory_is_authority_unavailable_and_sends_nothing(self):
        with patch.object(compatibility, "WEBSOCKET_CLIENT", new=self.socket), \
                patch.object(SEARCH, "session_factory", new=None):
            reply = json.loads(await compatibility.list_devices(device_id=DEVICE, include_diagnostics=True))
        self.assertEqual((reply["data"]["diagnostics"]["status"], reply["data"]["diagnostics"]["reason"]),
                         ("unavailable", "authority_unavailable"))
        self.assertEqual(self.rest_sent(), [])

    async def test_secrets_never_reach_the_reply(self):
        self.values[DEVICE_ROUTE] = payload(token=SECRET, nested={"password": PASSWORD_NEEDLE})
        reply = await self.call(device_id=DEVICE, include_diagnostics=True)
        text = json.dumps(reply)
        self.assertNotIn(SECRET, text)
        self.assertNotIn(PASSWORD_NEEDLE, text)
        self.assertEqual(reply["data"]["diagnostics"]["status"], "partial")

    async def test_the_calls_known_secrets_screen_plain_text(self):
        # A known secret under a key no name rule redacts: only the call's
        # known secrets (SEARCH.known_secrets, as application.py sets) catch it.
        self.values[DEVICE_ROUTE] = payload(nested=[{"note": f"value {SECRET}"}])
        with patch.object(SEARCH, "known_secrets", new=(SECRET, ID_SECRET)):
            reply = await self.call(device_id=DEVICE, include_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        self.assertNotIn(SECRET, json.dumps(reply))

    async def test_a_block_past_its_room_fails_the_read_not_the_device_row(self):
        # A block a little past the room it was given would push the device
        # row out of a page that still fits; the read fails instead.
        async def overshoot(*args, room, **kwargs):
            return {"status": "complete", "value": "v" * (room - 20)}

        with patch.object(compatibility.native_diagnostics, "read_block", overshoot):
            reply = await self.call(device_id=DEVICE, include_diagnostics=True)
        self.assertIs(reply["success"], False, reply)
        self.assertEqual(reply["details"], {"feature": "list_devices",
                                            "reason": "page_exceeds_response_limit"})

    async def test_a_path_and_window_page_the_payload(self):
        self.values[DEVICE_ROUTE] = payload(nodes=[{"node_id": index} for index in range(5)])
        data = await self.block(device_id=DEVICE, include_diagnostics=True, diagnostics_path="/data/nodes",
                                diagnostics_offset=1, diagnostics_limit=2)
        block = data["diagnostics"]
        self.assertEqual((block["kind"], block["total"], block["offset"], block["next_offset"]),
                         ("array", 5, 1, 3))
        self.assertEqual(block["value"], [{"node_id": 1}, {"node_id": 2}])

    async def test_a_large_payload_pages_inside_the_reply_budget(self):
        self.values[DEVICE_ROUTE] = payload(nodes=[{"node_id": index, "note": "n" * 400}
                                                   for index in range(400)])
        budget = compatibility.SETTINGS.response_size_limit - paging.ENVELOPE_RESERVE_CHARS
        seen, offset = [], 0
        while offset is not None:
            data = await self.block(device_id=DEVICE, include_diagnostics=True, diagnostics_path="/data/nodes",
                                    diagnostics_offset=offset)
            self.assertLessEqual(len(json.dumps(data, separators=(",", ":"))), budget)
            self.assertEqual(len(data["devices"]), 1)
            seen += [item["node_id"] for item in data["diagnostics"]["value"]]
            offset = data["diagnostics"]["next_offset"]
        self.assertEqual(seen, list(range(400)))

    async def test_a_block_larger_than_its_room_is_refused_not_served(self):
        async def oversized(*args, **kwargs):
            return {"status": "complete", "value": "x" * compatibility.SETTINGS.response_size_limit}

        with patch.object(compatibility, "_device_diagnostics", new=oversized):
            reply = await self.call(device_id=DEVICE, include_diagnostics=True)
        self.assertIs(reply["success"], False, reply)
        self.assertEqual(reply["details"], {"feature": "list_devices", "reason": "page_exceeds_response_limit"})

    async def test_the_block_gets_the_room_the_page_leaves(self):
        rooms = []

        async def record(target, **kwargs):
            rooms.append(kwargs["room"])
            return {"status": "not_applicable"}

        with patch.object(compatibility, "_device_diagnostics", new=record):
            data = await self.block(device_id=DEVICE, include_diagnostics=True)
        budget = compatibility.SETTINGS.response_size_limit - paging.ENVELOPE_RESERVE_CHARS
        page = {key: value for key, value in data.items() if key != "diagnostics"}
        self.assertEqual(rooms, [budget - len(json.dumps({**page, "diagnostics": None},
                                                         separators=(",", ":"))) + len("null")])

    async def test_with_the_matter_opt_in_both_blocks_are_served(self):
        with patch.object(compatibility, "_matter_diagnostics",
                          new=lambda target: _done({"status": "not_applicable", "reason": "not_a_matter_node"})):
            data = await self.block(device_id=DEVICE, include_diagnostics=True, include_matter_diagnostics=True)
        self.assertEqual(data["matter_diagnostics"]["reason"], "not_a_matter_node")
        self.assertEqual(data["diagnostics"]["device_id"], DEVICE)


async def _done(value):
    return value


class DeviceRefusalTests(DeviceDiagnosticsBase):
    async def test_the_opt_in_needs_an_exact_lookup_without_a_cursor(self):
        await self.refused("include_diagnostics", "requires_exact_lookup", include_diagnostics=True)
        await self.refused("include_diagnostics", "requires_exact_lookup", include_diagnostics=True,
                           detail_level="full")
        await self.refused("include_diagnostics", "requires_exact_lookup", include_diagnostics=True,
                           device_id=DEVICE, cursor="synthetic-cursor")

    async def test_a_window_without_the_opt_in_is_refused(self):
        for field, value in (("diagnostics_path", "/data"), ("diagnostics_offset", 1),
                             ("diagnostics_limit", 1)):
            with self.subTest(field=field):
                await self.refused(field, "requires_include_diagnostics", device_id=DEVICE, **{field: value})

    async def test_bad_types_and_values_are_invalid(self):
        cases = (("include_diagnostics", "true"), ("include_diagnostics", 1), ("include_diagnostics", None),
                 ("diagnostics_path", "data"), ("diagnostics_path", 1), ("diagnostics_path", "/a" * 33),
                 ("diagnostics_offset", -1), ("diagnostics_offset", True), ("diagnostics_offset", "1"),
                 ("diagnostics_offset", None), ("diagnostics_offset", contracts.MAX_DIAGNOSTICS_OFFSET + 1),
                 ("diagnostics_limit", 0), ("diagnostics_limit", True), ("diagnostics_limit", 1.0),
                 ("diagnostics_limit", contracts.MAX_DIAGNOSTICS_OFFSET + 1))
        for field, value in cases:
            with self.subTest(field=field, value=value):
                await self.refused(field, "invalid", **{"device_id": DEVICE, "include_diagnostics": True,
                                                        field: value})

    async def test_the_bounds_themselves_are_accepted(self):
        self.values[DEVICE_ROUTE] = payload(nodes=[1])
        data = await self.block(device_id=DEVICE, include_diagnostics=True, diagnostics_path="/data/nodes",
                                diagnostics_offset=1, diagnostics_limit=contracts.MAX_DIAGNOSTICS_OFFSET)
        self.assertEqual((data["diagnostics"]["offset"], data["diagnostics"]["value"]), (1, []))

    async def test_the_registered_schema_names_the_four_inputs(self):
        tool = compatibility.mcp._tool_manager.get_tool("list_devices")
        properties = tool.parameters["properties"]
        self.assertEqual(properties["include_diagnostics"]["type"], "boolean")
        self.assertEqual(properties["diagnostics_path"]["maxLength"], 1024)
        self.assertEqual((properties["diagnostics_offset"]["minimum"],
                          properties["diagnostics_offset"]["maximum"]),
                         (0, contracts.MAX_DIAGNOSTICS_OFFSET))
        self.assertIn({"type": "null"}, properties["diagnostics_limit"]["anyOf"])
        self.assertIn("admin_required", tool.description)
        reply = await self.call_registered(device_id=DEVICE, include_diagnostics="true")
        self.assertEqual(reply["details"], {"field": "include_diagnostics", "reason": "invalid"})


class ConfigEntriesToolBase(DiagnosticsBase):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def call(self, **arguments):
        return json.loads(await tool_module.registered_config_entries_tool().run(arguments))


class ConfigEntriesToolTests(ConfigEntriesToolBase):
    """The registered ``list_config_entries`` tool passes the four inputs
    through, strictly typed, to the service (J17 tool layer)."""

    async def test_the_opt_in_reaches_the_service_through_the_tool(self):
        self.values[ENTRY_ROUTE] = payload(nodes=[{"node_id": index} for index in range(4)])
        response = await self.call(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data/nodes",
                                   diagnostics_offset=1, diagnostics_limit=2)
        block = response["data"]["diagnostics"]
        self.assertEqual((block["status"], block["path"], block["offset"], block["value"]),
                         ("complete", "/data/nodes", 1, [{"node_id": 1}, {"node_id": 2}]))
        self.assertEqual(response["metadata"]["completeness"], "complete")
        self.assertEqual(self.rest_sent(), [("GET", ENTRY_ROUTE)])

    async def test_without_the_opt_in_the_tool_reads_no_diagnostics(self):
        response = await self.call(entry_id=ENTRY)
        self.assertNotIn("diagnostics", response["data"])
        self.assertEqual(self.rest_sent(), [])
        self.assertEqual(admin_checks(self.calls), [])

    async def test_a_non_admin_token_is_a_partial_result_with_the_entry(self):
        self.values[ENTRY_ROUTE] = 403
        response = await self.call(entry_id=ENTRY, include_diagnostics=True)
        self.assertEqual(response["data"]["diagnostics"]["reason"], "admin_required")
        self.assertEqual(response["metadata"]["completeness"], "partial")
        self.assertEqual(response["warnings"], [tool_module._CONFIG_ENTRIES_PARTIAL])
        self.assertEqual([row["entry_id"] for row in response["data"]["config_entries"]], [ENTRY])

    async def test_loose_types_are_refused_before_any_read(self):
        for field, value in (("include_diagnostics", "true"), ("include_diagnostics", 1),
                             ("diagnostics_path", 1), ("diagnostics_path", "/" + "a" * 1024),
                             ("diagnostics_offset", True), ("diagnostics_offset", "1"), ("diagnostics_offset", -1),
                             ("diagnostics_offset", contracts.MAX_DIAGNOSTICS_OFFSET + 1),
                             ("diagnostics_limit", 0), ("diagnostics_limit", 1.5), ("diagnostics_limit", True)):
            with self.subTest(field=field, value=value):
                response = await self.call(**{"entry_id": ENTRY, "include_diagnostics": True, field: value})
                self.assertEqual((response["error_code"], response["details"]),
                                 (ErrorCode.INVALID_REQUEST.value, {"reason": "invalid_arguments"}))
        self.assertEqual(self.calls, [])

    def test_the_schema_names_the_four_inputs(self):
        properties = tool_module.registered_config_entries_tool().parameters["properties"]
        self.assertLessEqual({"include_diagnostics", "diagnostics_path", "diagnostics_offset",
                              "diagnostics_limit"}, set(properties))
        self.assertIn("admin_required", tool_module.registered_config_entries_tool().description)



# R713-01 (Codex r1 on PR #713, High): the shared sanitizer has no PIN class
# and redacts URL userinfo for http(s) only, so a diagnostics-local pass covers
# PIN/code/passcode-style keys and userinfo in a URL of any scheme, in keys and
# values, before any text is cut. Synthetic values only; each credential
# component is checked on its own, never only the whole URL.
SCHEMES = ("rtsp", "rtsps", "mqtt", "mqtts", "ftp", "sftp", "smb", "redis", "amqp", "ws", "wss",
           "postgresql", "sip", "http", "https")
PINS = ("739284", "528461", "640213", "371950", "482615", "915372", "204816", "449127", "118274",
        "226390", "330481")
# Codex r2 R713-01: PINs that are the keys of a mapping under a credential key.
KEY_PINS = ("604917", "813526", "290734", "457182")
PROSE_USER, PROSE_PASS = "syntheticproseuser", "syntheticprosepass"
TOKEN_ONLY = "syntheticuserinfotokenonly"
ENC_USER, ENC_PASS = "syntheticencodeduser", "syntheticencodedpass"
KEY_USER, KEY_PASS = "synthetickeyuser", "synthetickeypass"
CUT_USER, CUT_PASS = "syntheticcutuser", "syntheticcutpass"


def scheme_userinfo(scheme):
    return f"synthetic{scheme}user", f"synthetic{scheme}pass"


def credential_data():
    streams = {}
    for scheme in SCHEMES:
        user, password = scheme_userinfo(scheme)
        streams[scheme] = f"{scheme}://{user}:{password}@example.invalid:554/live"
    return {
        "pin": PINS[0],
        "settings": {"alarm_pin": int(PINS[1]), "pin_code": PINS[2], "passcode": int(PINS[3]),
                     "access_code": PINS[4], "code_format": "number", "error_code": "E42",
                     "country_code": "US", "code_arm_required": True},
        "locks": [{"userCode": int(PINS[5]), "name": "Synthetic lock"}, {"code": PINS[6]},
                  {"alarmPin": int(PINS[7])}],
        "keypad": {"pins": [int(PINS[8]), PINS[9]], "PIN": PINS[10]},
        "streams": streams,
        "prose": f"camera at rtsp://{PROSE_USER}:{PROSE_PASS}@example.invalid/live is up",
        "token_only": f"mqtt://{TOKEN_ONLY}@example.invalid:1883",
        "encoded": f"rtsp%3A%2F%2F{ENC_USER}%3A{ENC_PASS}%40example.invalid%2Flive",
        f"rtsp://{KEY_USER}:{KEY_PASS}@example.invalid/": "stream keyed by its URL",
        # Round 4: a string with no credential shape is kept whole (G3).
        "stream_plain": "rtsp://example.invalid:554/live",
        "prose_plain": "camera at rtsp://example.invalid/live is up",
    }


def credential_components():
    components = [*PINS, PROSE_USER, PROSE_PASS, TOKEN_ONLY, ENC_USER, ENC_PASS, KEY_USER, KEY_PASS]
    for scheme in SCHEMES:
        components.extend(scheme_userinfo(scheme))
    return components


def key_pin_data():
    return {"pins": {KEY_PINS[0]: True, KEY_PINS[1]: {"slot": 2}}, "alarm": {"user_codes": {KEY_PINS[2]: "slot 3"}},
            "codes": [{KEY_PINS[3]: None}], "status": {"current": "armed"}}


# An entry under a PIN key too large for any reply: its stub names it by its
# withheld key, never by the PIN. Its own keys are PIN-like numbers too.
BIG_KEY_ENTRIES = 6_000


def big_key_pin_data():
    return {"pins": {KEY_PINS[0]: {str(100_000 + index): index for index in range(BIG_KEY_ENTRIES)},
                     KEY_PINS[1]: True}}


def big_key_components():
    return (*KEY_PINS[:2], "100000", "100001", str(100_000 + BIG_KEY_ENTRIES - 1))


# Cursor r2 on PR #713 (Cursor-R713-03): URL userinfo in mixed percent-encoding,
# and a password with an interior "@". A path "@" is not userinfo. The inputs are
# Cursor's: quote(url), quote(url, safe="/:"), an encoded scheme separator with
# raw userinfo, and rtsp://admin:p@ssw0rd@cam/live.
MIXED = {name: (f"syntheticmixed{name}user", f"syntheticmixed{name}pass") for name in
         ("quoted", "quotedcolon", "encodedscheme", "httpsquoted")}
AT_USER, AT_HEAD, AT_TAIL = "syntheticatuser", "syntheticathead", "syntheticattail"
HTTPS_AT_USER, HTTPS_AT_HEAD, HTTPS_AT_TAIL = "synthetichttpsatuser", "synthetichttpsathead", "synthetichttpsattail"
CURSOR_INTERIOR_AT = "rtsp://admin:p@ssw0rd@cam/live"
PATH_EMAIL = "https://example.invalid/path/user@example.invalid"


def mixed_userinfo_data():
    quoted_user, quoted_pass = MIXED["quoted"]
    colon_user, colon_pass = MIXED["quotedcolon"]
    scheme_user, scheme_pass = MIXED["encodedscheme"]
    https_user, https_pass = MIXED["httpsquoted"]
    return {
        # quote(url): "/" stays, ":" and "@" are encoded.
        "quoted": quote(f"rtsp://{quoted_user}:{quoted_pass}@example.invalid/live"),
        # quote(url, safe="/:"): only "@" is encoded.
        "quoted_colon": quote(f"rtsp://{colon_user}:{colon_pass}@example.invalid/live", safe="/:"),
        # The scheme separator encoded, the userinfo and "@" raw.
        "encoded_scheme": f"rtsp%3A%2F%2F{scheme_user}:{scheme_pass}@example.invalid/live",
        "https_quoted": quote(f"https://{https_user}:{https_pass}@example.invalid/live"),
        "interior_at": f"rtsp://{AT_USER}:{AT_HEAD}@{AT_TAIL}@camera.invalid/live",
        # https: the shared sanitizer withholds up to the first "@" first.
        "https_interior_at": f"https://{HTTPS_AT_USER}:{HTTPS_AT_HEAD}@{HTTPS_AT_TAIL}@camera.invalid/live",
        "cursor_interior_at": CURSOR_INTERIOR_AT,
        "path_email": PATH_EMAIL,
    }


def mixed_components():
    return (*(part for pair in MIXED.values() for part in pair), AT_USER, AT_HEAD, AT_TAIL,
            HTTPS_AT_USER, HTTPS_AT_HEAD, HTTPS_AT_TAIL, "admin:p", "ssw0rd")


# D25 item 5: PIN-, code- and password-style query parameters, in a URL of any
# scheme, plain and quote()d. The shared sanitizer already takes password=,
# token= and the like; these are the names it does not know.
QUERY_SECRETS = {name: f"syntheticquery{name}" for name in
                 ("pin", "rtsppin", "quotedpin", "alarmcode", "usercode", "passcode", "pwd", "pass", "camelpin")}


def query_secret_data():
    q = QUERY_SECRETS
    return {
        "https_url": f"https://camera.invalid/api?channel=1&pin={q['pin']}&format=json",
        "rtsp_url": f"rtsp://camera.invalid:554/live?pin={q['rtsppin']}",
        "quoted_url": quote(f"rtsp://camera.invalid/live?channel=2&pin={q['quotedpin']}"),
        "panel_url": f"tcp://panel.invalid:4025/?alarm_code={q['alarmcode']}",
        "lock_url": f"https://lock.invalid/set#user_code={q['usercode']}",
        "onvif_url": f"onvif://camera.invalid/profile;passcode={q['passcode']}",
        "cgi_url": f"rtsp://camera.invalid/cgi?user=viewer&pwd={q['pwd']}",
        "snapshot_url": f"http://camera.invalid/snapshot.cgi?user=viewer&pass={q['pass']}",
        "camel_url": f"https://camera.invalid/api?alarmPin={q['camelpin']}",
    }


# Parameter names percent-encoded on the plain and the encoded URL (round-3 sweep, mutant M17).
ENCODED_NAME_SECRETS = ("syntheticencodedpin", "syntheticencodedcode", "syntheticwholepin")
ENCODED_NAME_QUERY = (
    "rtsp://camera.invalid/live?door%5Fpin=syntheticencodedpin&user%5Fcode=syntheticencodedcode",
    "rtsp%3A//camera.invalid/live%3Fdoor%5Fpin%3Dsyntheticwholepin",
)

# A password parameter the shared pass already withholds (round-3 sweep, mutant M18).
SHARED_PASSWORD = "syntheticsharedpassword"
SHARED_PASSWORD_URL = f"rtsp://camera.invalid/live?password={SHARED_PASSWORD}&channel=1"


# Query parameters that name no secret stay whole. Round 4: "spin" ends in
# "pin" and is withheld under "any prefix"; the controls name nothing that does.
KEPT_QUERY = ("https://camera.invalid/api?channel=1&code_format=number&error_code=E42",
              "rtsp://camera.invalid/live?subtype=0&ping=2&mapping=3")


# Non-credential diagnostics the pass keeps. Round 4: a string with a
# credential shape is withheld whole, so the kept text is its own field.
KEPT = ("rtsp://example.invalid:554/live", "Synthetic lock", "stream keyed by its URL",
        "camera at rtsp://example.invalid/live is up",
        '"code_format": "number"', '"error_code": "E42"', '"country_code": "US"', '"code_arm_required": true')


class CredentialTestsMixin:
    def assertNoCredential(self, reply, components=None):
        text = json.dumps(reply)
        for component in components or credential_components():
            self.assertNotIn(component, text)


class CredentialPassUnitTests(CredentialTestsMixin, unittest.TestCase):
    def test_pin_code_and_passcode_style_keys_are_credentials(self):
        for key in ("pin", "PIN", "pins", "alarm_pin", "alarmPin", "pin_code", "pinCode", "pincode", "passcode",
                    "passkey", "user_code", "userCode", "access_code", "alarm_code", "lock_code", "code",
                    "codes", "master_code", "Door PIN", "otp", "totp", "spin"):  # round 4: any prefix
            with self.subTest(key=key):
                self.assertTrue(diagnostics.credential_key(key))
        for key in ("code_format", "error_code", "country_code", "status_code", "zip_code", "language_code",
                    "code_arm_required", "pinned", "ping", "mapping", "opinion", "postcode", "barcode",
                    "unicode", "encoding", "name", 7, None):
            with self.subTest(key=key):
                self.assertFalse(diagnostics.credential_key(key))

    def test_values_under_a_credential_key_are_withheld_nested_and_numeric(self):
        value, count, categories = diagnostics.redact_credentials(
            {"pin": 739284, "a": [{"b": {"pin_code": "640213"}}], "pins": [118274, "226390"],
             "code_arm_required": True, "pin_set": None, "user_code": "", "pin_float": 3.5})
        self.assertNoCredential(value, ("739284", "640213", "118274", "226390", "3.5"))
        self.assertIs(value["code_arm_required"], True)  # a flag is not a credential
        self.assertIsNone(value["pin_set"])
        self.assertEqual(value["user_code"], "")  # an empty value discloses nothing
        self.assertEqual(count, 5)
        self.assertEqual(categories, {"pin"})

    def test_a_mapping_under_a_credential_key_is_withheld_at_every_depth(self):
        # The keys below a PIN key name no credential themselves; they are
        # withheld all the same (Codex r2 R713-01), and counted: 3 values, 4 keys.
        value, count, categories = diagnostics.redact_credentials(
            {"alarm_pin": {"current": "552019", "previous": {"value": 661820}},
             "keypad": {"master_code": {"digits": ["773310"]}}, "status": {"current": "armed"}})
        self.assertNoCredential(value, ("552019", "661820", "773310"))
        self.assertEqual(value["status"], {"current": "armed"})
        self.assertEqual(value["alarm_pin"], {"[REDACTED:pin]": "[REDACTED:pin]",
                                              "[REDACTED:pin] (2)": {"[REDACTED:pin]": "[REDACTED:pin]"}})
        self.assertEqual((count, categories), (7, {"pin"}))

    def test_keys_under_a_credential_key_are_withheld(self):
        # Codex r2 R713-01: {"pins": {"739284": true}} carries the PIN in the key.
        value, _count, categories = diagnostics.redact_credentials(key_pin_data())
        self.assertNoCredential(value, KEY_PINS)
        self.assertEqual(len(value["pins"]), 2)  # every entry stays, under a withheld key
        self.assertEqual(len(value["alarm"]["user_codes"]), 1)
        self.assertEqual(len(value["codes"][0]), 1)
        self.assertEqual(value["status"], {"current": "armed"})
        self.assertIn("pin", categories)

    def test_keys_under_a_credential_key_that_disclose_nothing_stay(self):
        value, count, _categories = diagnostics.redact_credentials(
            {"pins": {"": True, diagnostics.CORE_REDACTED: True, "[REDACTED:pin]": True}})
        self.assertEqual(set(value["pins"]), {"", diagnostics.CORE_REDACTED, "[REDACTED:pin]"})
        self.assertEqual(count, 0)  # no key, and a flag value discloses nothing

    def test_withheld_keys_never_merge_with_each_other_or_a_taken_key(self):
        value, count, _categories = diagnostics.redact_credentials(
            {"pins": {KEY_PINS[0]: 1, "[REDACTED:pin] (2)": 2, KEY_PINS[1]: 3}})
        self.assertEqual(len(value["pins"]), 3)
        self.assertNoCredential(value, KEY_PINS[:2])
        # Three values and three keys: a suffixed marker is not Engineering's
        # own marker, so it is withheld like any other key.
        self.assertEqual(count, 6)

    def test_userinfo_of_any_scheme_is_withheld_in_values_and_keys(self):
        for scheme in SCHEMES:
            user, password = scheme_userinfo(scheme)
            url = f"{scheme}://{user}:{password}@example.invalid/live"
            with self.subTest(scheme=scheme):
                value, count, categories = diagnostics.redact_credentials({url: [url, f"see {url} now"]})
                self.assertNoCredential(value, (user, password))
                self.assertEqual(categories, {"url_credentials"})
                # Round 4: the key and both values are withheld whole.
                self.assertEqual(value, {"[REDACTED:url_credentials]": ["[REDACTED:url_credentials]"] * 2})
                self.assertEqual(count, 3)

    def test_user_only_and_percent_encoded_userinfo_is_withheld(self):
        value, _count, _categories = diagnostics.redact_credentials(
            [f"mqtt://{TOKEN_ONLY}@example.invalid:1883", f"rtsp%3A%2F%2F{ENC_USER}%3A{ENC_PASS}%40example.invalid",
             f"RTSP://{KEY_USER}:{KEY_PASS}@EXAMPLE.INVALID"])
        self.assertNoCredential(value, (TOKEN_ONLY, ENC_USER, ENC_PASS, KEY_USER, KEY_PASS))
        self.assertEqual(value, ["[REDACTED:url_credentials]"] * 3)  # round 4: withheld whole

    def test_text_without_userinfo_is_kept(self):
        kept = ["rtsp://example.invalid/live", "a@b", "https://example.invalid/path/user@example.invalid"]
        value, count, categories = diagnostics.redact_credentials(list(kept))
        self.assertEqual(value, kept)
        self.assertEqual((count, categories), (0, set()))

    def test_userinfo_the_shared_pass_marked_becomes_its_marker_uncounted(self):
        # Round 4: withheld whole as the shared pass's own marker, not counted again.
        value, count, categories = diagnostics.redact_credentials(
            ["rtsp://[REDACTED:url_credentials]@example.invalid"])
        self.assertEqual((value, count, categories), (["[REDACTED:url_credentials]"], 0, set()))

    def test_a_user_colon_host_at_reading_withholds_mailto(self):
        # Round 4 accepted reading: user:pass@host is userinfo with or without a
        # scheme, so "mailto:someone@host" is withheld too (over-withholding).
        value, count, _categories = diagnostics.redact_credentials(["mailto:someone@example.invalid"])
        self.assertEqual((value, count), (["[REDACTED:url_credentials]"], 1))

    def test_keys_that_redact_alike_both_stay(self):
        value, count, _categories = diagnostics.redact_credentials(
            {"rtsp://a1:b1@example.invalid/": 1, "rtsp://a2:b2@example.invalid/": 2})
        self.assertEqual(sorted(value.values()), [1, 2])
        self.assertNoCredential(value, ("a1:b1", "a2:b2"))
        self.assertEqual(count, 2)

    def test_keys_that_cut_alike_both_stay(self):
        stem = "k" * diagnostics.MAX_DIAGNOSTICS_TEXT
        value, truncated = diagnostics._cut({stem + "a": 1, stem + "b": 2})
        self.assertEqual(sorted(value.values()), [1, 2])
        self.assertEqual(truncated, 2)


class CredentialServiceTests(CredentialTestsMixin, DiagnosticsBase):
    async def test_both_kinds_never_reach_the_reply_and_useful_values_stay(self):
        self.values[ENTRY_ROUTE] = payload(**credential_data())
        reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True)
        block = reply["diagnostics"]
        self.assertNoCredential(reply)
        text = json.dumps(block["value"])
        for kept in KEPT:
            self.assertIn(kept, text)
        self.assertEqual(block["status"], "partial")
        self.assertIn("redacted_by_policy", block["partial_reasons"])
        self.assertLessEqual({"pin", "url_credentials"}, set(block["redaction"]["categories"]))

    async def test_the_reported_counts_include_the_local_pass(self):
        # Nothing here is the shared sanitizer's: the counts are the local pass's alone.
        self.values[ENTRY_ROUTE] = payload(pin=PINS[0], stream=f"rtsp://{PROSE_USER}:{PROSE_PASS}@example.invalid/live")
        block = (await self.run_list(entry_id=ENTRY, include_diagnostics=True))["diagnostics"]
        self.assertNoCredential(block)
        self.assertEqual(block["redaction"]["redacted_field_count"], 2)
        self.assertEqual(block["redaction"]["categories"], ["pin", "url_credentials"])
        self.assertEqual(block["partial_reasons"], ["redacted_by_policy"])

    async def test_a_pin_used_as_a_key_never_reaches_any_page(self):
        # Codex r2 R713-01, through the service: the whole reply, then every page.
        self.values[ENTRY_ROUTE] = payload(**key_pin_data())
        self.assertNoCredential(await self.run_list(entry_id=ENTRY, include_diagnostics=True), KEY_PINS)
        for path in ("/data", "/data/pins"):
            offset = 0
            while offset is not None:
                with self.subTest(path=path, offset=offset):
                    reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True, diagnostics_path=path,
                                                diagnostics_offset=offset, diagnostics_limit=1)
                    self.assertNoCredential(reply, KEY_PINS)
                    offset = reply["diagnostics"]["next_offset"]

    async def test_an_omitted_entry_under_a_pin_key_is_named_by_its_withheld_key(self):
        self.values[ENTRY_ROUTE] = payload(**big_key_pin_data())
        block = (await self.run_list(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data/pins",
                                     budget=20_000))["diagnostics"]
        self.assertNoCredential(block, big_key_components())
        self.assertIn("entries_omitted", block["partial_reasons"])
        (stub,) = block["omitted"]
        self.assertEqual((stub["at"], stub["kind"], stub["size"]), ("[REDACTED:pin]", "object", BIG_KEY_ENTRIES))
        self.assertEqual(block["value"], {"[REDACTED:pin] (2)": True})  # a flag value is kept

    async def test_every_page_of_the_payload_is_clean(self):
        self.values[ENTRY_ROUTE] = payload(**credential_data())
        offset, pages, seen = 0, 0, []
        while offset is not None:
            reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data",
                                        diagnostics_offset=offset, diagnostics_limit=1)
            self.assertNoCredential(reply)
            block = reply["diagnostics"]
            seen.extend(block["value"])
            offset, pages = block["next_offset"], pages + 1
        self.assertEqual(pages, len(credential_data()))
        self.assertEqual(len(seen), len(credential_data()))

    async def test_a_credential_across_the_truncation_point_never_reaches_the_reply(self):
        url = f"rtsp://{CUT_USER}:{CUT_PASS}@example.invalid/live"
        cap = diagnostics.MAX_DIAGNOSTICS_TEXT
        for shift in range(0, len(url) + 2):
            text = "x" * (cap - shift) + url
            self.values[ENTRY_ROUTE] = payload(text=text, **{text: "keyed"})
            with self.subTest(shift=shift):
                reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True)
                self.assertNoCredential(reply, (CUT_USER, CUT_PASS))

    async def test_refusals_carry_no_credential(self):
        self.values[ENTRY_ROUTE] = payload(**credential_data())
        for arguments, reason in (({"diagnostics_path": "/data/missing"}, "path_not_found"),
                                  ({"diagnostics_path": "/data/pin", "diagnostics_offset": 5}, "offset_out_of_range")):
            with self.subTest(reason=reason):
                reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True, **arguments)
                self.assertEqual(reply["diagnostics"]["reason"], reason)
                self.assertNoCredential(reply)
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(entry_id=ENTRY, include_diagnostics=True, budget=200)
        self.assertNoCredential([str(error.exception), error.exception.details])
        self.values[ADMIN_CHECK] = current_user(False)
        reply = await self.run_list(entry_id=ENTRY, include_diagnostics=True)
        self.assertEqual(reply["diagnostics"]["reason"], "admin_required")
        self.assertNoCredential(reply)


class CredentialConfigEntriesToolTests(CredentialTestsMixin, ConfigEntriesToolBase):
    async def test_the_tool_reply_carries_no_credential_on_any_page(self):
        self.values[ENTRY_ROUTE] = payload(**credential_data())
        response = await self.call(entry_id=ENTRY, include_diagnostics=True)
        self.assertNoCredential(response)
        self.assertIn("example.invalid:554/live", json.dumps(response))
        offset, pages = 0, 0
        while offset is not None:
            response = await self.call(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data",
                                       diagnostics_offset=offset, diagnostics_limit=1)
            self.assertNoCredential(response)
            offset, pages = response["data"]["diagnostics"]["next_offset"], pages + 1
        self.assertEqual(pages, len(credential_data()))

    async def test_the_tool_reply_carries_no_pin_used_as_a_key(self):
        # Codex r2 R713-01, through list_config_entries.
        self.values[ENTRY_ROUTE] = payload(**key_pin_data())
        self.assertNoCredential(await self.call(entry_id=ENTRY, include_diagnostics=True), KEY_PINS)
        offset = 0
        while offset is not None:
            response = await self.call(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data/pins",
                                       diagnostics_offset=offset, diagnostics_limit=1)
            self.assertNoCredential(response, KEY_PINS)
            offset = response["data"]["diagnostics"]["next_offset"]

    async def test_the_tool_names_an_omitted_entry_by_its_withheld_key(self):
        self.values[ENTRY_ROUTE] = payload(**big_key_pin_data())
        response = await self.call(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data/pins")
        self.assertNoCredential(response, big_key_components())
        block = response["data"]["diagnostics"]
        self.assertEqual([stub["at"] for stub in block["omitted"]], ["[REDACTED:pin]"])

    async def test_the_tool_truncation_boundary_and_refusal_carry_no_credential(self):
        url = f"rtsp://{CUT_USER}:{CUT_PASS}@example.invalid/live"
        self.values[ENTRY_ROUTE] = payload(text="x" * (diagnostics.MAX_DIAGNOSTICS_TEXT - len(url) + 20) + url)
        self.assertNoCredential(await self.call(entry_id=ENTRY, include_diagnostics=True), (CUT_USER,))
        self.values[ENTRY_ROUTE] = payload(**credential_data())
        response = await self.call(entry_id=ENTRY, include_diagnostics=True, diagnostics_path="/data/nope")
        self.assertEqual(response["data"]["diagnostics"]["reason"], "path_not_found")
        self.assertNoCredential(response)


class CredentialDeviceToolTests(CredentialTestsMixin, DeviceDiagnosticsBase):
    async def test_the_device_reply_carries_no_credential_on_any_page(self):
        self.values[DEVICE_ROUTE] = payload(**credential_data())
        reply = await self.call(device_id=DEVICE, include_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        self.assertNoCredential(reply)
        self.assertIn("example.invalid:554/live", json.dumps(reply))
        offset, pages = 0, 0
        while offset is not None:
            reply = await self.call(device_id=DEVICE, include_diagnostics=True, diagnostics_path="/data",
                                    diagnostics_offset=offset, diagnostics_limit=1)
            self.assertNoCredential(reply)
            offset, pages = reply["data"]["diagnostics"]["next_offset"], pages + 1
        self.assertEqual(pages, len(credential_data()))

    async def test_the_device_reply_carries_no_pin_used_as_a_key(self):
        # Codex r2 R713-01, through list_devices.
        self.values[DEVICE_ROUTE] = payload(**key_pin_data())
        reply = await self.call(device_id=DEVICE, include_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        self.assertNoCredential(reply, KEY_PINS)
        offset = 0
        while offset is not None:
            reply = await self.call(device_id=DEVICE, include_diagnostics=True, diagnostics_path="/data/pins",
                                    diagnostics_offset=offset, diagnostics_limit=1)
            self.assertNoCredential(reply, KEY_PINS)
            offset = reply["data"]["diagnostics"]["next_offset"]

    async def test_the_device_tool_names_an_omitted_entry_by_its_withheld_key(self):
        self.values[DEVICE_ROUTE] = payload(**big_key_pin_data())
        reply = await self.call(device_id=DEVICE, include_diagnostics=True, diagnostics_path="/data/pins")
        self.assertIs(reply["success"], True, reply)
        self.assertNoCredential(reply, big_key_components())
        self.assertEqual([stub["at"] for stub in reply["data"]["diagnostics"]["omitted"]], ["[REDACTED:pin]"])

    async def test_the_device_truncation_boundary_and_refusals_carry_no_credential(self):
        url = f"rtsp://{CUT_USER}:{CUT_PASS}@example.invalid/live"
        self.values[DEVICE_ROUTE] = payload(text="x" * (diagnostics.MAX_DIAGNOSTICS_TEXT - len(url) + 20) + url)
        self.assertNoCredential(await self.call(device_id=DEVICE, include_diagnostics=True), (CUT_USER,))
        self.values[DEVICE_ROUTE] = payload(**credential_data())
        reply = await self.call(device_id=DEVICE, include_diagnostics=True, diagnostics_path="/data/nope")
        self.assertEqual(reply["data"]["diagnostics"]["reason"], "path_not_found")
        self.assertNoCredential(reply)
        self.values[ADMIN_CHECK] = current_user(False)
        reply = await self.call(device_id=DEVICE, include_diagnostics=True)
        self.assertEqual(reply["data"]["diagnostics"]["reason"], "admin_required")
        self.assertNoCredential(reply)


# R713-02 (Codex r1 on PR #713, Medium): admin authority is established before
# the diagnostics GET, from Core's own ``auth/current_user`` (the constant
# read the security-metadata reader sends). A non-admin token, or an admin
# status that cannot be established, is refused and the GET is never sent.
UNKNOWN_REPLIES = ({}, {"is_admin": "true"}, {"is_admin": 1}, {"is_admin": None}, None, [], "admin",
                   {k: v for k, v in current_user(True).items() if k != "is_admin"})
FAILED_CHECKS = ((AuthorizationError("synthetic"), "admin_required"),
                 (HomeAssistantTimeoutError("synthetic"), "timeout"),
                 (HomeAssistantUnavailableError("synthetic"), "home_assistant_unavailable"),
                 (HomeAssistantApiError("synthetic"), "command_failed"))


def admin_checks(calls):
    return [call[1] for call in calls if call[0] == "command" and call[1].get("type") == ADMIN_CHECK]


class AdminCheckSessionTests(DiagnosticsBase):
    async def test_the_admin_check_is_sent_once_before_the_get(self):
        for name, arguments, route in (("config_entry_diagnostics", (ENTRY,), ENTRY_ROUTE),
                                       ("device_diagnostics", (ENTRY, DEVICE), None)):
            with self.subTest(name=name):
                self.calls.clear()
                if route is None:
                    route = f"/diagnostics/config_entry/{ENTRY}/device/{DEVICE}"
                    self.values[route] = payload()
                result = await self.factory((name,)).diagnostics(*arguments)
                self.assertEqual(result.status, core.COMPLETE)
                # Exactly the constant payload, no caller argument, then the one GET.
                self.assertEqual(self.calls, [("command", {"type": ADMIN_CHECK}), ("rest", "GET", route)])

    async def test_a_non_admin_token_is_refused_unsent(self):
        self.values[ADMIN_CHECK] = current_user(False)
        for name, arguments in (("config_entry_diagnostics", (ENTRY,)), ("device_diagnostics", (ENTRY, DEVICE))):
            with self.subTest(name=name):
                self.calls.clear()
                result = await self.factory((name,)).diagnostics(*arguments)
                self.assertEqual((result.status, result.reason), (core.UNAVAILABLE, "permission_failure"))
                self.assertEqual(self.rest_sent(), [])

    async def test_an_unknown_admin_status_is_refused_unsent(self):
        for reply in UNKNOWN_REPLIES:
            with self.subTest(reply=reply):
                self.calls.clear()
                self.values[ADMIN_CHECK] = reply
                result = await self.factory(("config_entry_diagnostics",)).diagnostics(ENTRY)
                self.assertEqual((result.status, result.reason), (core.UNAVAILABLE, "invalid_response"))
                self.assertEqual(self.rest_sent(), [])
        for error, reason in FAILED_CHECKS:
            with self.subTest(error=type(error).__name__):
                self.calls.clear()
                self.values[ADMIN_CHECK] = error
                block = (await self.run_list(entry_id=ENTRY, include_diagnostics=True))["diagnostics"]
                self.assertEqual((block["status"], block["reason"]), ("unavailable", reason))
                self.assertEqual(self.rest_sent(), [])

    async def test_the_call_sends_nothing_outside_its_lease(self):
        # Every command and path a diagnostics read sends is in the profile's
        # contract: the one admin check and the two GET routes.
        contract = profiles.INTEGRATION_DIAGNOSTICS_CONTRACT
        self.assertEqual(contract["admin_check"]["command"], ADMIN_CHECK)
        self.assertEqual(contract["commands"], [ADMIN_CHECK])
        self.assertEqual(core.diagnostics_admin_check_payload(), {"type": ADMIN_CHECK})
        # The REST client adds the "/api" prefix the contract names.
        routes_ = {route.split(" ", 1)[1].removeprefix("/api").replace("{entry_id}", ENTRY)
                   .replace("{device_id}", DEVICE) for route in contract["routes"]}
        self.values[f"/diagnostics/config_entry/{ENTRY}/device/{DEVICE}"] = payload()
        for admin in (True, False):
            for name, arguments in (("config_entry_diagnostics", (ENTRY,)),
                                    ("device_diagnostics", (ENTRY, DEVICE))):
                with self.subTest(admin=admin, name=name):
                    self.calls.clear()
                    self.values[ADMIN_CHECK] = current_user(admin)
                    await self.factory((name,)).diagnostics(*arguments)
                    for call in self.calls:
                        if call[0] == "command":
                            self.assertIn(call[1]["type"], contract["commands"])
                            self.assertEqual(call[1], {"type": call[1]["type"]})
                        else:
                            self.assertEqual(call[1], "GET")
                            self.assertIn(call[2], routes_)


class AdminCheckToolTests(DeviceDiagnosticsBase):
    async def test_a_non_admin_device_lookup_sends_no_diagnostics_get(self):
        self.values[ADMIN_CHECK] = current_user(False)
        reply = await self.call(device_id=DEVICE, include_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        self.assertEqual(reply["data"]["diagnostics"]["reason"], "admin_required")
        self.assertEqual(self.rest_sent(), [])
        self.assertEqual(len(admin_checks(self.calls)), 1)

    async def test_an_unknown_admin_status_sends_no_diagnostics_get(self):
        for reply_value in UNKNOWN_REPLIES[:3]:
            with self.subTest(reply=reply_value):
                self.calls.clear()
                self.values[ADMIN_CHECK] = reply_value
                reply = await self.call(device_id=DEVICE, include_diagnostics=True)
                self.assertEqual(reply["data"]["diagnostics"]["reason"], "invalid_response")
                self.assertEqual(self.rest_sent(), [])

    async def test_a_failed_admin_check_sends_no_diagnostics_get(self):
        # Codex r2 R713-02: every failed check, through list_devices.
        for error, reason in FAILED_CHECKS:
            with self.subTest(error=type(error).__name__):
                self.calls.clear()
                self.values[ADMIN_CHECK] = error
                reply = await self.call(device_id=DEVICE, include_diagnostics=True)
                self.assertIs(reply["success"], True, reply)
                block = reply["data"]["diagnostics"]
                self.assertEqual((block["status"], block["reason"]), ("unavailable", reason))
                self.assertEqual(self.rest_sent(), [])
                self.assertEqual(len(admin_checks(self.calls)), 1)

    async def test_an_admin_device_lookup_still_reads(self):
        reply = await self.call(device_id=DEVICE, include_diagnostics=True)
        self.assertEqual(reply["data"]["diagnostics"]["status"], "complete")
        self.assertEqual(self.rest_sent(), [("GET", DEVICE_ROUTE)])
        self.assertEqual(len(admin_checks(self.calls)), 1)


class AdminCheckConfigEntriesToolTests(ConfigEntriesToolBase):
    async def test_a_non_admin_entry_read_sends_no_diagnostics_get(self):
        for value in (current_user(False), {"is_admin": "true"}, None):
            with self.subTest(value=value):
                self.calls.clear()
                self.values[ADMIN_CHECK] = value
                response = await self.call(entry_id=ENTRY, include_diagnostics=True)
                block = response["data"]["diagnostics"]
                self.assertIn(block["reason"], ("admin_required", "invalid_response"))
                self.assertEqual(response["metadata"]["completeness"], "partial")
                self.assertEqual(self.rest_sent(), [])
                self.assertEqual(len(admin_checks(self.calls)), 1)

    async def test_a_failed_admin_check_sends_no_diagnostics_get(self):
        # Codex r2 R713-02: every failed check, through list_config_entries.
        for error, reason in FAILED_CHECKS:
            with self.subTest(error=type(error).__name__):
                self.calls.clear()
                self.values[ADMIN_CHECK] = error
                response = await self.call(entry_id=ENTRY, include_diagnostics=True)
                block = response["data"]["diagnostics"]
                self.assertEqual((block["status"], block["reason"]), ("unavailable", reason))
                self.assertEqual(response["metadata"]["completeness"], "partial")
                self.assertEqual([row["entry_id"] for row in response["data"]["config_entries"]], [ENTRY])
                self.assertEqual(self.rest_sent(), [])
                self.assertEqual(len(admin_checks(self.calls)), 1)

    async def test_an_admin_entry_read_still_reads(self):
        response = await self.call(entry_id=ENTRY, include_diagnostics=True)
        self.assertEqual(response["data"]["diagnostics"]["status"], "complete")
        self.assertEqual(self.rest_sent(), [("GET", ENTRY_ROUTE)])
        self.assertEqual(len(admin_checks(self.calls)), 1)


class MixedEncodingUserinfoUnitTests(CredentialTestsMixin, unittest.TestCase):
    """Cursor-R713-03 (Cursor r2 on PR #713, High): red-first."""

    def test_mixed_encoding_and_an_interior_at_are_withheld(self):
        for name, text in mixed_userinfo_data().items():
            if name == "path_email":
                continue
            with self.subTest(name=name):
                clean = sanitize_untrusted_data({"stream": text}, max_string=None)
                value, count, categories = diagnostics.redact_credentials(clean.value)
                self.assertNoCredential(value, mixed_components())
                self.assertEqual(value, {"stream": "[REDACTED:url_credentials]"})  # round 4: whole
                # When the shared pass withheld it first, its marker stands and
                # the local pass adds no category of its own.
                self.assertEqual(count + clean.redacted_field_count >= 1, True)
                self.assertLessEqual(categories, {"url_credentials"})

    def test_cursors_interior_at_is_withheld_whole(self):
        value, count, _categories = diagnostics.redact_credentials({"stream": CURSOR_INTERIOR_AT})
        self.assertEqual((value, count), ({"stream": "[REDACTED:url_credentials]"}, 1))

    def test_each_encoding_is_withheld_whole(self):
        data = mixed_userinfo_data()
        names = ("quoted", "quoted_colon", "encoded_scheme")
        value, count, _categories = diagnostics.redact_credentials({name: data[name] for name in names})
        self.assertEqual(value, dict.fromkeys(names, "[REDACTED:url_credentials]"))
        self.assertEqual(count, 3)

    def test_a_path_at_is_kept(self):
        for link in (PATH_EMAIL, quote(PATH_EMAIL), quote(PATH_EMAIL, safe=""), "rtsp://cam/live@2x",
                     "https://example.invalid/?mail=user@example.invalid", "https://example.invalid#a@b"):
            with self.subTest(link=link):
                value, count, _categories = diagnostics.redact_credentials({"link": link})
                self.assertEqual((value, count), ({"link": link}, 0))

    def test_a_key_carrying_mixed_userinfo_is_withheld(self):
        data = mixed_userinfo_data()
        value, count, _categories = diagnostics.redact_credentials(
            {data[name]: index for index, name in enumerate(("quoted", "quoted_colon", "encoded_scheme"))})
        self.assertNoCredential(value, mixed_components())
        self.assertEqual((sorted(value.values()), count), ([0, 1, 2], 3))


class QueryParameterUnitTests(CredentialTestsMixin, unittest.TestCase):
    """D25 item 5: credential query parameters on any scheme: red-first."""

    def test_pin_code_and_password_parameters_are_withheld(self):
        for name, text in query_secret_data().items():
            with self.subTest(name=name):
                clean = sanitize_untrusted_data({"stream": text}, max_string=None)
                value, count, categories = diagnostics.redact_credentials(clean.value)
                self.assertNoCredential(value, tuple(QUERY_SECRETS.values()))
                self.assertEqual(count, 1)
                self.assertLessEqual(categories, {"pin", "password"})
                self.assertTrue(categories)

    def test_a_url_with_a_credential_parameter_is_withheld_whole(self):
        data = query_secret_data()
        value, _count, categories = diagnostics.redact_credentials(
            {name: data[name] for name in ("https_url", "quoted_url", "cgi_url")})
        self.assertEqual(value, {"https_url": "[REDACTED:pin]", "quoted_url": "[REDACTED:pin]",
                                 "cgi_url": "[REDACTED:password]"})
        self.assertEqual(categories, {"pin", "password"})

    def test_parameters_that_name_no_secret_are_kept(self):
        for link in KEPT_QUERY:
            with self.subTest(link=link):
                value, count, _categories = diagnostics.redact_credentials({"link": link})
                self.assertEqual((value, count), ({"link": link}, 0))

    def test_userinfo_and_a_pin_parameter_in_one_url_count_once(self):
        value, count, categories = diagnostics.redact_credentials(
            {"stream": "rtsp://syntheticbothuser:syntheticbothpass@cam/live?pin=syntheticbothpin"})
        self.assertEqual(value, {"stream": "[REDACTED:url_credentials]"})  # round 4: whole, one category
        self.assertEqual((count, categories), (1, {"url_credentials"}))

    def test_a_percent_encoded_parameter_name_is_still_read(self):
        for text in ENCODED_NAME_QUERY:
            with self.subTest(text=text):
                clean = sanitize_untrusted_data({"stream": text}, max_string=None)
                value, count, categories = diagnostics.redact_credentials(clean.value)
                self.assertNoCredential(value, ENCODED_NAME_SECRETS)
                self.assertEqual((count, categories), (1, {"pin"}))

    def test_a_value_the_shared_pass_withheld_is_not_counted_again(self):
        clean = sanitize_untrusted_data({"stream": SHARED_PASSWORD_URL}, max_string=None)
        self.assertNotIn(SHARED_PASSWORD, json.dumps(clean.value))
        value, count, categories = diagnostics.redact_credentials(clean.value)
        # Round 4: the whole string becomes the shared pass's own marker.
        marker = diagnostics.REDACTION_MARKER.search(clean.value["stream"]).group(0)
        self.assertEqual((value, count, categories), ({"stream": marker}, 0, set()))


class MixedEncodingUserinfoToolTests(CredentialTestsMixin, ConfigEntriesToolBase):
    async def test_the_tool_reply_carries_no_mixed_encoding_userinfo(self):
        self.values[ENTRY_ROUTE] = payload(**mixed_userinfo_data())
        response = await self.call(entry_id=ENTRY, include_diagnostics=True)
        self.assertNoCredential(response, mixed_components())
        self.assertIn(PATH_EMAIL, json.dumps(response))
        self.assertEqual(response["data"]["diagnostics"]["status"], "partial")

    async def test_the_tool_reply_carries_no_credential_query_parameter(self):
        self.values[ENTRY_ROUTE] = payload(**query_secret_data(), kept=list(KEPT_QUERY))
        response = await self.call(entry_id=ENTRY, include_diagnostics=True)
        self.assertNoCredential(response, tuple(QUERY_SECRETS.values()))
        for link in KEPT_QUERY:
            self.assertIn(link, json.dumps(response))
        block = response["data"]["diagnostics"]
        self.assertEqual(block["status"], "partial")
        self.assertLessEqual({"pin", "password"}, set(block["redaction"]["categories"]))

    async def test_the_tool_reply_carries_no_pin_behind_an_encoded_parameter_name(self):
        self.values[ENTRY_ROUTE] = payload(**{f"stream{n}": text for n, text in enumerate(ENCODED_NAME_QUERY)})
        response = await self.call(entry_id=ENTRY, include_diagnostics=True)
        self.assertNoCredential(response, ENCODED_NAME_SECRETS)
        self.assertIn("pin", response["data"]["diagnostics"]["redaction"]["categories"])

    async def test_a_value_the_shared_pass_withheld_is_counted_once(self):
        self.values[ENTRY_ROUTE] = payload(stream=SHARED_PASSWORD_URL)
        response = await self.call(entry_id=ENTRY, include_diagnostics=True)
        self.assertNoCredential(response, (SHARED_PASSWORD,))
        redaction = response["data"]["diagnostics"]["redaction"]
        self.assertNotIn("password", redaction["categories"])
        self.assertEqual(redaction["redacted_field_count"], 1)


class MixedEncodingUserinfoDeviceTests(CredentialTestsMixin, DeviceDiagnosticsBase):
    async def test_the_device_reply_carries_no_mixed_encoding_userinfo(self):
        self.values[DEVICE_ROUTE] = payload(**mixed_userinfo_data())
        reply = await self.call(device_id=DEVICE, include_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        self.assertNoCredential(reply, mixed_components())
        self.assertIn(PATH_EMAIL, json.dumps(reply))
        self.assertEqual(reply["data"]["diagnostics"]["status"], "partial")

    async def test_the_device_reply_carries_no_credential_query_parameter(self):
        self.values[DEVICE_ROUTE] = payload(**query_secret_data(), kept=list(KEPT_QUERY))
        reply = await self.call(device_id=DEVICE, include_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        self.assertNoCredential(reply, tuple(QUERY_SECRETS.values()))
        for link in KEPT_QUERY:
            self.assertIn(link, json.dumps(reply))
        self.assertEqual(reply["data"]["diagnostics"]["status"], "partial")



# Round 4 (Codex r3 R713-04/05/06, and the author's round-3 class sweep): a
# string, key or value at any depth, whose repeatedly percent-decoded form
# holds URL userinfo, a credential-named parameter or assignment, is withheld
# WHOLE. The inputs below are Codex's verbatim, then the sweep's (published as
# ~/handoffs/hass-mcp-admin-713-r4-sweep-probe.py). Synthetic values only.
R4_SECRET, R4_QUERY, R4_HEAD, R4_TAIL = "739284", "syntheticQuerySecret", "syntheticHead", "syntheticTail"
R4_USER, R4_PASS = "syntheticUser", "syntheticPass"
CODEX_R4 = (  # R713-04: encoded parameter names and encoded separators inside a value
    f"rtsp://camera.invalid/live?%70in={R4_SECRET}",
    f"rtsp://camera.invalid/live?%70wd={R4_QUERY}",
    f"rtsp://camera.invalid/live?pwd={R4_HEAD}%26{R4_TAIL}",
)
CODEX_R5 = (  # R713-05: encoded userinfo boundaries and double encoding
    f"rtsp://{R4_USER}:{R4_HEAD}%2F{R4_TAIL}@camera.invalid/live",
    f"rtsp://{R4_USER}:{R4_HEAD}%23{R4_TAIL}@[2001:db8::1]/live",
    f"rtsp://{R4_USER}:{R4_PASS}%2540camera.invalid/live",
    f"rtsp%253A%252F%252F{R4_USER}%253A{R4_PASS}%2540camera.invalid%252Flive",
)
CODEX_R6_PINS = ("739284", "528461", "640213")  # R713-06: PIN assignments in text and keys
CODEX_R6_TEXT = ("pin=739284", "alarm_pin=528461", "pin=640213")
CODEX_COMPONENTS = (R4_SECRET, R4_QUERY, R4_HEAD, R4_TAIL, R4_USER, R4_PASS, *CODEX_R6_PINS)


def codex_r6_data():
    return {"message": "pin=739284", "items": ["alarm_pin=528461"], "pin=640213": True}


SW_PIN, SW_PW, SW_TAIL, SW_USER = "739284", "syntheticPwSecret", "syntheticTail", "syntheticUser"
SWEEP_COMPONENTS = (SW_PIN, SW_PW, SW_TAIL, SW_USER)
SWEEP = (
    # A: encoded parameter names
    f"rtsp://cam.invalid/live?%70in={SW_PIN}", f"rtsp://cam.invalid/live?p%69n={SW_PIN}",
    f"rtsp://cam.invalid/live?%50%49%4E={SW_PIN}", f"rtsp://cam.invalid/live?%70wd={SW_PW}",
    f"rtsp://cam.invalid/live?pass%77ord={SW_PW}", f"rtsp://cam.invalid/live?alarm%2Dpin={SW_PIN}",
    f"rtsp://cam.invalid/live?%2570in={SW_PIN}", f"rtsp%253A%252F%252Fcam.invalid%252Flive%253Fpin%253D{SW_PIN}",
    f"rtsp://cam.invalid/live?door%255Fpin={SW_PIN}", f"rtsp://cam.invalid/live?user_code%3D{SW_PIN}",
    # B: separators inside a value, encoded and plain
    f"rtsp://cam.invalid/live?pwd={SW_PW}%26{SW_TAIL}", f"rtsp://cam.invalid/live?pin={SW_PIN}%23{SW_TAIL}",
    f"rtsp://cam.invalid/live?password={SW_PW}%3B{SW_TAIL}", f"rtsp://cam.invalid/live?password={SW_PW};{SW_TAIL}",
    f"rtsp://cam.invalid/live?pin={SW_PIN}#{SW_TAIL}", f"rtsp://cam.invalid/live?pwd={SW_PW}%2526{SW_TAIL}",
    f"rtsp://cam.invalid/live?pwd={SW_PW}%20{SW_TAIL}", f"rtsp://cam.invalid/live?pwd={SW_PW}+{SW_TAIL}",
    # C: userinfo
    f"rtsp://{SW_USER}:{SW_PW}%2F{SW_TAIL}@cam.invalid/live", f"rtsp://{SW_USER}:{SW_PW}%23{SW_TAIL}@[2001:db8::1]/live",
    f"rtsp://{SW_USER}:{SW_PW}%3F{SW_TAIL}@cam.invalid/live", f"rtsp://{SW_USER}:{SW_PW}%2540cam.invalid/live",
    f"rtsp%253A%252F%252F{SW_USER}%253A{SW_PW}%2540cam.invalid%252Flive",
    f"rtsp%25253A%25252F%25252F{SW_USER}%25253A{SW_PW}%252540cam.invalid",
    f"rtsp://{SW_USER}:{SW_PW}#{SW_TAIL}@cam.invalid/live", f"rtsp://{SW_USER}:{SW_PW}?{SW_TAIL}@cam.invalid/live",
    f"rtsp://{SW_USER}:{SW_PW}/{SW_TAIL}@cam.invalid/live", f"//{SW_USER}:{SW_PW}@cam.invalid/live",
    f"broker {SW_USER}:{SW_PW}@10.0.0.9:1883", f"rtsp://{SW_USER}:{SW_PW} {SW_TAIL}@cam.invalid/live",
    f"rtsp://{SW_USER}:{SW_PW}%20{SW_TAIL}@cam.invalid/live", f"rtsp:\\\\{SW_USER}:{SW_PW}@cam.invalid/live",
    f"rtsp:\\/\\/{SW_USER}:{SW_PW}@cam.invalid", f"rtsp://{SW_USER}:{SW_PW}%252F{SW_TAIL}@cam.invalid/live",
    # D: assignments in ordinary text
    f"pin={SW_PIN}", f"alarm_pin={SW_PIN} ", f"pin: {SW_PIN}", f"PIN {SW_PIN}", f"user_code={SW_PIN}",
    f"passcode:{SW_PIN}", json.dumps({"pin": SW_PIN}), json.dumps({"alarm_code": int(SW_PIN)}),
    f"password={SW_PW}", f"pwd={SW_PW}", f"password: {SW_PW}", f"set lock code {SW_PIN} for slot 2",
    f'pin="{SW_PIN}"', f"name: x\npin: {SW_PIN}\n", f"Setting user code slot=3 code={SW_PIN}",
    f"pin%3D{SW_PIN}", repr({"pin": SW_PIN}),
)

# Cursor r3 (R713-04, R713-05 in Cursor's numbering), its inputs with
# synthetic values: userinfo holding %2F, %3F or %23 before the last @, a
# user-only userinfo, an interior @, quote() of a password holding "/", and a
# pwd, pass, pin or code parameter value holding %26, %23 or %3B.
CR_USER, CR_PASS, CR_TOK, CR_TAIL = "syntheticCursorUser", "syntheticCursorPass", "syntheticCursorTok", "syntheticCursorTail"
CURSOR_R3 = (
    f"rtsp://{CR_USER}:p%2F{CR_PASS}@cam.invalid/live", f"rtsp://{CR_USER}:p%3F{CR_PASS}@cam.invalid/live",
    f"rtsp://{CR_USER}:p%23{CR_PASS}@cam.invalid/live", f"https://{CR_TOK}%2Fen@cam.invalid/live",
    f"https://{CR_USER}:p@{CR_PASS}%2Fword@cam.invalid/live", quote(f"rtsp://{CR_USER}:p/{CR_PASS}@cam.invalid/live"),
    f"rtsp://cam.invalid/cgi?user=viewer&pwd=p%26{CR_TAIL}&channel=1", f"rtsp://cam.invalid/live?pass=hello%23{CR_TAIL}",
    f"rtsp://cam.invalid/live?pin=7392%26{CR_TAIL}", f"rtsp://cam.invalid/live;passcode=ab%3B{CR_TAIL}",
    f"rtsp://cam.invalid/live?alarm_code=sec%26{CR_TAIL}", f"rtsp://cam.invalid/live#user_code=sec%23{CR_TAIL}",
)
CURSOR_COMPONENTS = (CR_USER, CR_PASS, CR_TOK, CR_TAIL)

# Credential-named keys of a mapping, the same name families with any prefix
# (round-4 sweep): each value is withheld, and a mapping below one too.
STRUCTURED = {"doorpin": "604001", "alarmpin": 604002, "pwd": "syntheticstructpwd", "pass": "syntheticstructpass",
              "my_token": "syntheticstructtoken", "lockcode": "604003", "usercode": "604004",
              "error_code": "604005", "pin1": "604006", "frontDoorPin": "604007",
              "device": {"doorpin": {"slot": "604008"}}}
STRUCTURED_COMPONENTS = ("604001", "604002", "syntheticstructpwd", "syntheticstructpass", "syntheticstructtoken",
                         "604003", "604004", "604005", "604006", "604007", "604008")

# One probe per guard of the round-4 pass that no reviewer input reaches
# (author's mutation sweep): a credential encoded past the decode bound,
# JSON-escaped slashes before an "@" authority, token and secret names, a
# glued code qualifier, a 4+-digit other code, and a code name nested under
# a secret key.
GD_USER, GD_PASS, GD_TOK, GD_SEC = "syntheticGuardUser", "syntheticGuardPass", "syntheticGuardTok", "syntheticGuardSec"
GD_GLUED, GD_DIGITS, GD_NESTED = "syntheticGuardGlued", "604010", "syntheticGuardNested"


def five_times_encoded(text):
    for _ in range(5):
        text = quote(text, safe="")
    return text


GUARD_TEXT = (
    five_times_encoded(f"rtsp://{GD_USER}:{GD_PASS}@cam.invalid/live"),
    f"rtsp:\\/\\/{GD_TOK}@cam.invalid/live",
    f"token={GD_TOK}", f"client_secret: {GD_SEC}", f"lockcode={GD_GLUED}", f"error_code={GD_DIGITS}",
)
GUARD_STRUCTURED = {"api_token": GD_TOK, "client_secret": GD_SEC, "lockcode": GD_GLUED, "error_code": GD_DIGITS,
                    "error_codes": {"604011": "slot"}, "keypad": {"master_code": {"error_code": GD_NESTED}}}
GUARD_COMPONENTS = (GD_USER, GD_PASS, GD_TOK, GD_SEC, GD_GLUED, GD_DIGITS, GD_NESTED, "604011")

# G3: diagnostics with no credential shape stay, verbatim.
G3_KEPT = {"status_code": 404, "http_code": "500", "error_code": "E42", "error_note": "error_code=500",
           "status_note": "status_code: 404", "http_note": "http_code=503 after retry",
           "users_me": "https://example.invalid/users/@me", "params": "rtsp://camera.invalid:554/live?channel=1&format=json",
           "port": "rtsp://camera.invalid:554/live", "token_type": "bearer"}
G3_TEXT = ('"status_code": 404', '"http_code": "500"', '"error_code": "E42"', "error_code=500", "status_code: 404",
           "http_code=503 after retry", "https://example.invalid/users/@me",
           "rtsp://camera.invalid:554/live?channel=1&format=json", '"token_type": "bearer"')


def every_position(texts):
    """Each text as a value, a list item, a key, and a key and value nested
    two levels down: one top-level entry, so one page, each."""

    data = {}
    for index, text in enumerate(dict.fromkeys(texts)):
        data[f"v{index}"] = text
        data[f"l{index}"] = ["kept", text]
        data[text] = index
        data[f"n{index}"] = {"deep": [{text: text}]}
    return data


def decoded_forms(reply):
    text = json.dumps(reply)
    forms = [text, json.dumps(reply, ensure_ascii=False)]
    for _ in range(4):
        text = unquote(text)
        forms.append(text)
    return forms


class RoundFourWrapperMixin(CredentialTestsMixin):
    """Codex r3's three named tests, and the sweep, through one wrapper on every page."""

    def assertWithheld(self, reply, components):
        # Raw, unescaped and repeatedly decoded: no component survives in any form.
        for form in decoded_forms(reply):
            for component in components:
                self.assertNotIn(component, form)

    async def every_page(self, data, components, path="/data"):
        self.values[self.ROUTE] = payload(**data)
        whole = await self.read()
        self.assertWithheld(whole, components)
        offset, pages = 0, 0
        while offset is not None:
            reply = await self.read(diagnostics_path=path, diagnostics_offset=offset, diagnostics_limit=1)
            with self.subTest(offset=offset):
                self.assertWithheld(reply, components)
            offset, pages = reply["data"]["diagnostics"]["next_offset"], pages + 1
        self.assertEqual(pages, len(data))
        return whole

    async def test_encoded_parameter_names_and_values_on_every_page(self):
        await self.every_page(every_position(CODEX_R4), CODEX_COMPONENTS)

    async def test_encoded_userinfo_boundaries_on_every_page(self):
        await self.every_page(every_position(CODEX_R5), CODEX_COMPONENTS)

    async def test_pin_assignments_in_text_and_keys_on_every_page(self):
        await self.every_page(codex_r6_data(), CODEX_R6_PINS)
        await self.every_page(every_position(CODEX_R6_TEXT), CODEX_R6_PINS)

    async def test_the_round_three_sweep_shapes_on_every_page(self):
        await self.every_page(every_position(SWEEP), SWEEP_COMPONENTS)

    async def test_the_cursor_round_three_inputs_on_every_page(self):
        await self.every_page(every_position(CURSOR_R3), CURSOR_COMPONENTS)

    async def test_cursors_regression_string_is_withheld_whole(self):
        # Cursor r3 R713-04 verbatim: fb87dd69's plain pattern withheld it, 962eefcd returned it.
        text = "rtsp://syntheticuser:p%2Fass@cam.invalid/live"
        whole = await self.every_page({"url": text, "urls": [text], text: 1}, ("syntheticuser", "p%2Fass", "p/ass"))
        self.assertEqual(whole["data"]["diagnostics"]["status"], "partial")
        self.assertIn("redacted_by_policy", whole["data"]["diagnostics"]["partial_reasons"])

    async def test_credential_named_keys_on_every_page(self):
        await self.every_page(STRUCTURED, STRUCTURED_COMPONENTS)

    async def test_the_guard_probes_on_every_page(self):
        await self.every_page(every_position(GUARD_TEXT), GUARD_COMPONENTS)
        await self.every_page(GUARD_STRUCTURED, GUARD_COMPONENTS)

    async def test_codex_inputs_across_every_truncation_position(self):
        cap = diagnostics.MAX_DIAGNOSTICS_TEXT
        for text in (*CODEX_R4, *CODEX_R5, *CODEX_R6_TEXT, *CURSOR_R3):
            for shift in range(0, len(text) + 2):
                long = "x" * (cap - shift) + text
                self.values[self.ROUTE] = payload(text=long, items=[long], **{long: "keyed"})
                with self.subTest(text=text, shift=shift):
                    self.assertWithheld(await self.read(), (*CODEX_COMPONENTS, *CURSOR_COMPONENTS))

    async def test_an_omitted_entry_under_a_credential_string_key_is_named_by_its_withheld_key(self):
        for text in (*CODEX_R4, *CODEX_R5, *CODEX_R6_TEXT, *CURSOR_R3):
            self.values[self.ROUTE] = payload(**{text: {str(100_000 + i): i for i in range(BIG_KEY_ENTRIES)}})
            with self.subTest(text=text):
                reply = await self.read(diagnostics_path="/data")
                self.assertWithheld(reply, (*CODEX_COMPONENTS, *CURSOR_COMPONENTS))
                (stub,) = reply["data"]["diagnostics"]["omitted"]
                self.assertRegex(stub["at"], r"^\[REDACTED:[a-z_]+\]$")

    async def test_refusals_carry_no_round_four_input(self):
        data = every_position((*CODEX_R4, *CODEX_R5, *CODEX_R6_TEXT, *CURSOR_R3))
        self.values[self.ROUTE] = payload(**data)
        for arguments, reason in (({"diagnostics_path": "/data/missing"}, "path_not_found"),
                                  ({"diagnostics_path": "/data/v0", "diagnostics_offset": 5}, "offset_out_of_range")):
            with self.subTest(reason=reason):
                reply = await self.read(**arguments)
                self.assertEqual(reply["data"]["diagnostics"]["reason"], reason)
                self.assertWithheld(reply, (*CODEX_COMPONENTS, *CURSOR_COMPONENTS))
        self.values[ADMIN_CHECK] = current_user(False)
        reply = await self.read()
        self.assertEqual(reply["data"]["diagnostics"]["reason"], "admin_required")
        self.assertWithheld(reply, (*CODEX_COMPONENTS, *CURSOR_COMPONENTS))

    async def test_diagnostics_with_no_credential_shape_survive(self):
        self.values[self.ROUTE] = payload(**G3_KEPT)
        reply = await self.read()
        text = json.dumps(reply)
        for kept in G3_TEXT:
            self.assertIn(kept, text)
        self.assertEqual(reply["data"]["diagnostics"]["status"], "complete")


class RoundFourConfigEntriesToolTests(RoundFourWrapperMixin, ConfigEntriesToolBase):
    ROUTE = ENTRY_ROUTE

    async def read(self, **arguments):
        return await self.call(entry_id=ENTRY, include_diagnostics=True, **arguments)


class RoundFourDeviceToolTests(RoundFourWrapperMixin, DeviceDiagnosticsBase):
    ROUTE = DEVICE_ROUTE

    async def read(self, **arguments):
        reply = await self.call(device_id=DEVICE, include_diagnostics=True, **arguments)
        self.assertIs(reply["success"], True, reply)
        return reply


class RoundFourUnitTests(CredentialTestsMixin, unittest.TestCase):
    """Each Codex r3 input, sanitized as the read does, is ONE marker: as a
    value, a list item and a key."""

    def withheld(self, text):
        clean = sanitize_untrusted_data({"v": text, "l": [text], text: 1}, max_string=None)
        value, _count, _categories = diagnostics.redact_credentials(clean.value)
        return value

    def test_each_codex_input_comes_back_as_one_marker(self):
        for text in (*CODEX_R4, *CODEX_R5, *CODEX_R6_TEXT):
            with self.subTest(text=text):
                value = self.withheld(text)
                self.assertRegex(value["v"], r"^\[REDACTED:[a-z_]+\]$")
                self.assertRegex(value["l"][0], r"^\[REDACTED:[a-z_]+\]$")
                (key,) = (key for key in value if key not in ("v", "l"))
                self.assertRegex(key, r"^\[REDACTED:[a-z_]+\]( \(\d+\))?$")

    def test_each_cursor_input_comes_back_as_one_marker(self):
        for text in CURSOR_R3:
            with self.subTest(text=text):
                value = self.withheld(text)
                self.assertRegex(value["v"], r"^\[REDACTED:[a-z_]+\]$")
                self.assertRegex(value["l"][0], r"^\[REDACTED:[a-z_]+\]$")
                (key,) = (key for key in value if key not in ("v", "l"))
                self.assertRegex(key, r"^\[REDACTED:[a-z_]+\]( \(\d+\))?$")

    def test_each_sweep_shape_comes_back_as_one_marker(self):
        for text in SWEEP:
            with self.subTest(text=text):
                value = self.withheld(text)
                self.assertRegex(value["v"], r"^\[REDACTED:[a-z_]+\]$")
                self.assertRegex(value["l"][0], r"^\[REDACTED:[a-z_]+\]$")

    def test_each_guard_probe_comes_back_as_its_marker(self):
        # The five-times-encoded probe: the shared pass marks it first on the
        # read path, so the local guard is checked on the raw text as well.
        expected = (None, "url_credentials", "token", "token", "pin", "pin")
        for text, category in zip(GUARD_TEXT, expected, strict=True):
            with self.subTest(text=text):
                value = self.withheld(text)
                marker = r"\[REDACTED:[a-z_]+\]" if category is None else re.escape(f"[REDACTED:{category}]")
                self.assertRegex(value["v"], f"^{marker}$")
                self.assertRegex(value["l"][0], f"^{marker}$")
                (key,) = (key for key in value if key not in ("v", "l"))
                self.assertRegex(key, f"^{marker}$")

    def test_text_still_encoded_past_the_decode_bound_is_withheld_whole(self):
        text = GUARD_TEXT[0]
        self.assertEqual(diagnostics.credential_shape(text), "url_credentials")
        value, count, categories = diagnostics.redact_credentials({"v": text, "l": [text], text: 1})
        self.assertEqual(value, {"v": "[REDACTED:url_credentials]", "l": ["[REDACTED:url_credentials]"],
                                 "[REDACTED:url_credentials]": 1})
        self.assertEqual((count, categories), (3, {"url_credentials"}))

    def test_credential_named_keys_withhold_their_values(self):
        value, _count, categories = diagnostics.redact_credentials(copy.deepcopy(GUARD_STRUCTURED))
        self.assertNoCredential(value, GUARD_COMPONENTS)
        self.assertEqual(value["api_token"], "[REDACTED:token]")
        self.assertEqual(value["client_secret"], "[REDACTED:token]")
        self.assertEqual(value["lockcode"], "[REDACTED:pin]")
        self.assertEqual(value["error_code"], "[REDACTED:pin]")
        self.assertEqual(value["error_codes"], {"[REDACTED:pin]": "slot"})
        # A code name below a secret key does not relax it to digits only.
        self.assertEqual(value["keypad"], {"master_code": {"[REDACTED:pin]": "[REDACTED:pin]"}})
        self.assertEqual(categories, {"token", "pin"})

    def test_an_other_code_under_four_digits_survives(self):
        data = {"error_code": "E42", "status_code": 404, "codes_note": "error_code=500", "error_codes": {"E42": "604"}}
        value, count, categories = diagnostics.redact_credentials(copy.deepcopy(data))
        self.assertEqual((value, count, categories), (data, 0, set()))


if __name__ == "__main__":
    unittest.main()
