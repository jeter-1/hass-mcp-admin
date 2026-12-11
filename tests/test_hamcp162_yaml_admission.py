"""HAMCP-162: optional reviewed-tool admission for ``ha_config_get_yaml``.

Design ``docs/HAMCP_162_YAML_READER_DESIGN.md`` §8.1 groups 10-13: R4
descriptor binding, R5 generation and lease, unchanged stock invariants, and
the Core mapping. The 8.x catalogs are the D1 captures
(``docs/evidence/hamcp162``). For 9.2.0 (HAMCP-437), "A" is the exact
filesystem-on capture the reader binds (``y._CAPTURES``, 82 tools) and "OFF"
is the reviewed stock 77-tool catalog; single-version cases run on 9.2.0.

Both admission modes are exercised:
- Mode A, the production default: the signed release registry is disabled
  and the compiled release registry selects the policy directly;
- Mode B: the signed registry is enabled, so the readmission coordinator,
  its generations and its single-use route leases govern dispatch.

Synthetic peers only; no live Home Assistant and no real credential.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import inspect
import itertools
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcp.server.fastmcp import FastMCP

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from ha_mcp_engineering.clients.upstream_read import McpReadResult  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    DELEGATED_CORE_REQUIREMENTS,
    RETIRED_DELEGATED_READS,
    delegated_requirements,
)
from ha_mcp_engineering.ha_mcp_readmission.models import (  # noqa: E402
    AdmissionDisposition,
    UpstreamSurface,
    evidence_fingerprint,
)
from ha_mcp_engineering.providers import upstream_yaml_reader as y  # noqa: E402
from ha_mcp_engineering.providers.upstream_fan import FanProvider  # noqa: E402
from ha_mcp_engineering.providers.upstream_power import PowerProvider  # noqa: E402
from ha_mcp_engineering.providers import upstream_read_gateway as gw  # noqa: E402
from ha_mcp_engineering.providers.upstream_read_gateway import (  # noqa: E402
    UpstreamReadGateway,
    _reviewed_tool_accounting_valid,
)
from ha_mcp_engineering.tools.registry import (  # noqa: E402
    ENGINEERING_STATIC_TOOL_COUNT,
)
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    EXACT_RUNTIME_TOOL_ORDER_FINGERPRINTS,
    RELEASE_REGISTRY_PATH,
    UpstreamToolPolicyError,
    load_reviewed_upstream_release_registry,
    runtime_contract_fingerprint,
    schema_fingerprint,
    validate_reviewed_release_catalog,
)
from signed_registry_fixtures import revocation  # noqa: E402
from test_hamcp129_platform_reads import HEALTH, call, default_response, ok  # noqa: E402
import test_ha_mcp_production_readmission as signed  # noqa: E402
import tests.test_core_update_continuity as core_continuity  # noqa: E402
import tests.test_core_2026_10_device_registry as october  # noqa: E402
from core_registry_fixtures import core_entry, core_revocation  # noqa: E402

EVIDENCE = ROOT / "docs/evidence/hamcp162"
VERSIONS = ("9.2.0",)  # HAMCP-437 I2a retired the 8.4.3 and 8.5.0 rows
PRIMARY = "9.2.0"  # HAMCP-437: the version single-version cases run on
TOOL = y.TOOL_NAME
OPTIONAL = (TOOL,) + y.SIBLING_TOOLS
SESSION = "synthetic-ha-mcp-session"
STOCK_UPSTREAM = {"9.2.0": 77}  # K9 stock reviewed catalogs
# The 9.2.0 S8 profiles-2 SHA256SUMS: both captures of the exact
# filesystem-on catalog; one is committed (as capture.json) with the
# observation that records the wire order.
S8 = ROOT / "docs/evidence/hamcp371/s8/profiles-2"
S8_SUMS = S8 / "SHA256SUMS"
S8_CAPTURES = ("out/standalone-9.2.0-fs-on/capture-1.json", "out/standalone-9.2.0-fs-on/capture-2.json")
S8_OBSERVATION = "out/standalone-9.2.0-fs-on/observation.json"
STOCK_PUBLIC = 142  # HAMCP-644: + create_config_entry_reload_plan; + HAMCP-106, + HAMCP-071, + HAMCP-253, + HAMCP-311, + HAMCP-229, + HAMCP-134; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445 + HAMCP-591: + scenes, labels, categories, groups, helpers, dashboard resources, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-640: + ha_get_skill_guide; HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-621: + list_themes


def captured(version, label="A"):
    if version == "9.2.0":
        from support import ha_mcp_920_receipts, ha_mcp_captures

        if label == "A":
            # capture.json lists the tools sorted; order them as the
            # SHA256SUMS-pinned observation saw them on the wire.
            tools = {t["name"]: t for t in ha_mcp_920_receipts.yaml_catalog(version)}
            raw = (S8 / S8_OBSERVATION).read_bytes()
            if f"{sha256(raw).hexdigest()}  {S8_OBSERVATION}" not in S8_SUMS.read_text().splitlines():
                raise AssertionError(f"observation hash drift: {S8_OBSERVATION}")
            order = json.loads(raw)["tool_names_in_wire_order"]
            if sorted(order) != sorted(tools):
                raise AssertionError("observation and capture name different tools")
            return [tools[name] for name in order]
        if label == "OFF":
            return ha_mcp_captures.capture(version)["tools"]
        raise KeyError((version, label))
    return json.loads((EVIDENCE / f"captures/catalog-{version}-{label}.json").read_text())["tools"]


def stock_catalog(version):
    """The capture with the component off: the stock 78/77 tools."""

    return captured(version, "OFF")


def repeat_labels(version):
    """Labels of the later captures of the same catalog (D1; 9.2.0: S8_SUMS)."""

    return ("A",) if version == "9.2.0" else ("A", "A2", "B", "S", "S2")


def sent_arguments(path, version):
    """The exact upstream call: the 9.x contract asks for node text."""

    return {"yaml_path": path, "file": "configuration.yaml",
            "include_content": version == "9.2.0", "include_parsed": True}


def optional_states(version, reader="admitted"):
    return {TOOL: reader, **{name: "prohibited_withheld" for name in y.sibling_tools(version)}}


def reply(path, version):
    """The synthetic peer's YAML reply; 9.2.0 replies carry each match's node text."""

    if version == "9.2.0":
        from support import ha_mcp_920_yaml

        return ha_mcp_920_yaml.yaml_response(path)
    return yaml_response(path)


def descriptor(tools):
    return next(item for item in tools if item.get("name") == TOOL)


def with_reader(version, change):
    """The exact catalog with the reader descriptor changed by ``change``."""

    tools = deepcopy(captured(version))
    change(descriptor(tools))
    return tools


def yaml_response(path="recorder"):
    return ok({
        "success": True, "yaml_path": path,
        "matches": [{"file": "configuration.yaml", "yaml_path": path,
                     "parsed": {"purge_keep_days": 10}}],
        "count": 1, "files_searched": 1, "files_unreadable": 0,
    })


from support.core_signed_reference_required import signed_reference_required  # noqa: E402


class RaceTransport(signed._GatewayTransport):
    """A synthetic transport with hooks around the dispatch linearization.

    ``between`` runs after live revalidation and before ``before_dispatch``
    (the route commit); ``during`` runs after the commit, while the result is
    in flight. Each hook runs once.
    """

    def __init__(self, tools, version, *, session_id=SESSION):
        super().__init__(tools, version=version, session_id=session_id)
        self.sent = []
        self.between = None
        self.during = None

    def set_tools(self, tools, *, session_id=None):
        self.catalog = replace(
            self.catalog, tools=tuple(deepcopy(tools)),
            session_id=session_id or self.catalog.session_id,
        )

    async def execute_read(self, tool_name, arguments, *, timeout_seconds,
                           catalog_validator, before_dispatch=None):
        catalog_validator(self.catalog)
        hook, self.between = self.between, None
        if hook is not None:
            await hook()
        if before_dispatch is not None:
            result = before_dispatch()
            if inspect.isawaitable(result):
                await result
        self.sent.append((tool_name, deepcopy(arguments)))
        hook, self.during = self.during, None
        if hook is not None:
            await hook()
        response = (
            reply(arguments.get("yaml_path", "recorder"), self.catalog.server_version)
            if tool_name == TOOL else default_response(tool_name, arguments)
        )
        return McpReadResult(
            protocol_version=self.catalog.protocol_version,
            server_name=self.catalog.server_name,
            server_version=self.catalog.server_version,
            call_result=response, connection_latency_ms=1.0, tool_call_latency_ms=1.0,
        )


class Harness(unittest.IsolatedAsyncioTestCase):
    """Builds gateways in Mode A (registry disabled) or Mode B (signed)."""

    def setUp(self):
        self.compiled = load_reviewed_upstream_release_registry()
        self.ha_signer = signed.RegistrySigner(key_id=signed.TRUST_ANCHOR_KEY_ID)
        self.now = datetime(2026, 8, 27, 12, tzinfo=timezone.utc)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        # One fresh cache file per registry.  Keying it on id(raw) let a
        # reused address hand a later registry an earlier cache, which
        # reports "idempotent" instead of "accepted".
        self.cache_serial = itertools.count()

    def signed_registry(self, revoked=()):
        revocations = []
        for version in revoked:
            release = self.compiled.by_version[version]
            item = revocation(entry_id=release.entry_id, version=version,
                              image_index_digest=release.image_index_digest)
            item["revoked_at"] = (self.now - timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
            revocations.append(item)
        raw = self.ha_signer.journal_raw(
            sequence=1, generated_at=self.now - timedelta(minutes=1),
            expires_at=self.now + timedelta(days=1), entries=[], revocations=revocations,
        )

        async def fetcher(url, maximum):
            return raw

        return signed.SignedReleaseRegistry(
            enabled=True, public_key=self.ha_signer.public_key_base64,
            cache_path=Path(self.temporary.name) / f"cache-{len(revoked)}-{next(self.cache_serial)}.json",
            fetcher=fetcher, now=lambda: self.now,
        )

    async def gateway(self, version=PRIMARY, tools=None, *, mode="A", revoked=(), core_runtime=None):
        transport = RaceTransport(captured(version) if tools is None else tools, version)
        gateway = UpstreamReadGateway()
        kwargs = {"core_runtime": core_runtime} if core_runtime is not None else {}
        if mode == "A":
            configured = replace(
                signed._settings("synthetic-no-key"), ha_mcp_release_registry_enabled=False,
                upstream_dashboard_mcp_url="http://synthetic-provider:9583/synthetic-path-credential/mcp",
            )
            gateway.configure(configured, transport=transport, **kwargs)
        else:
            gateway.configure(
                signed._settings(self.ha_signer.public_key_base64), transport=transport,
                release_registry=self.compiled, signed_release_registry=self.signed_registry(revoked),
                **kwargs,
            )
        server = FastMCP(f"synthetic-hamcp162-admission-{version}-{mode}")
        await gateway.initialize(server)
        gateway.synthetic_server = server
        return gateway, transport

    @staticmethod
    def exposed(gateway):
        return set(gateway._registered_tool_registry.snapshot())

    def optional(self, gateway):
        return gateway.health_snapshot()["optional_tools"]

    def assert_reader_only_refused(self, gateway, transport, stock, state):
        names = self.exposed(gateway)
        self.assertEqual(self.optional(gateway)[TOOL], state, gateway.health_snapshot())
        self.assertNotIn(TOOL, names)
        self.assertFalse(set(y.ALL_SIBLING_TOOLS) & names)
        self.assertEqual(names, stock)
        self.assertEqual(transport.sent, [])


# ---------------------------------------------------------------------------
# HAMCP-198 R1-M1: complete-name reviewed-tool accounting.


def _named(tools, name):
    return next(item for item in tools if item.get("name") == name)


def _with_description(tools, name, suffix=" synthetic drift"):
    tools = deepcopy(tools)
    _named(tools, name)["description"] += suffix
    return tools


def _with_optional_states(optional, states):
    return replace(optional, tools=tuple(states))


class AccountingCheckTests(unittest.TestCase):
    """Each check alone keeps ``reviewed_tool_accounting_valid`` false.

    Every negative violates exactly one check of the helper and leaves the
    others satisfied, so removing that check is visible here first.
    """

    def setUp(self):
        self.release = load_reviewed_upstream_release_registry().by_version[PRIMARY]
        self.tools = captured(PRIMARY)

    def valid(self, tools=None, *, missing=(), unreviewed=(), drift=(), states=None):
        tools = self.tools if tools is None else tools
        optional = y.evaluate_optional(tools, self.release)
        if states is not None:
            optional = _with_optional_states(optional, states)
        return _reviewed_tool_accounting_valid(
            tools, policy=self.release.policy, optional=optional,
            evaluation=SimpleNamespace(missing=tuple(missing), unreviewed=tuple(unreviewed)),
            sibling_drift=tuple(drift),
        )

    def live_states(self):
        return list(y.evaluate_optional(self.tools, self.release).tools)

    def test_live_and_stock_shapes_pass_every_check(self):
        # 82 advertised = 77 policy + 5 optional; reader admitted, all four
        # siblings prohibited_withheld.
        self.assertEqual(len(self.tools), 82)
        self.assertEqual(len(self.release.policy.tools), 77)
        self.assertEqual(dict(self.live_states()), optional_states(PRIMARY))
        self.assertTrue(self.valid())
        self.assertTrue(self.valid(stock_catalog(PRIMARY)))

    def test_recognized_withheld_reader_states_stay_valid(self):
        for state in ("held", "withheld:core_unavailable", "quarantined:optional_descriptor_changed"):
            with self.subTest(state=state):
                states = [(n, state if n == TOOL else s) for n, s in self.live_states()]
                self.assertTrue(self.valid(states=states))

    def test_names_complete_check(self):
        # A non-read policy entry is never recorded as missing, so only the
        # complete-name check sees its absence.
        self.assertFalse(self.release.policy.by_name["ha_bulk_control"].is_read_route)
        tools = [t for t in self.tools if t.get("name") != "ha_bulk_control"]
        self.assertFalse(self.valid(tools))

    def test_names_unique_check(self):
        for name in ("ha_get_app", "ha_list_files"):
            with self.subTest(duplicate=name):
                self.assertFalse(self.valid(self.tools + [deepcopy(_named(self.tools, name))]))

    def test_missing_check(self):
        self.assertFalse(self.valid(missing=("ha_get_state",)))

    def test_unreviewed_check(self):
        with self.subTest(part="evaluation_record"):
            # A malformed entry has no name; only the evaluation records it.
            self.assertFalse(self.valid(self.tools + ["synthetic-malformed"],
                                        unreviewed=("[INVALID_NAME]",)))
        with self.subTest(part="names"):
            extra = deepcopy(_named(self.tools, "ha_get_app"))
            extra["name"] = "ha_synthetic_unreviewed_read"
            self.assertFalse(self.valid(self.tools + [extra]))

    def test_sibling_drift_check(self):
        for sibling in y.sibling_tools(PRIMARY):
            with self.subTest(sibling=sibling):
                self.assertFalse(self.valid(drift=((sibling, "optional_descriptor_fields_changed"),)))

    def test_recognized_state_check(self):
        live = self.live_states()
        without_sibling = [t for t in self.tools if t.get("name") != "ha_read_file"]

        def replaced(name, state):
            return [(n, state if n == name else s) for n, s in live]

        cases = {
            "reader_unknown": (None, replaced(TOOL, "synthetic_unknown")),
            "reader_not_a_string": (None, replaced(TOOL, None)),
            "reader_withheld_without_reason": (None, replaced(TOOL, "withheld:")),
            "reader_quarantined_without_reason": (None, replaced(TOOL, "quarantined:")),
            "reader_absent_while_advertised": (None, replaced(TOOL, "optional_absent")),
            "sibling_unknown": (None, replaced("ha_list_files", "synthetic_unknown")),
            "sibling_admitted": (None, replaced("ha_list_files", "admitted")),
            "sibling_withheld_while_unadvertised": (
                without_sibling, replaced("ha_read_file", "prohibited_withheld")),
            "optional_name_dropped": (None, [(n, s) for n, s in live if n != "ha_read_file"]),
            "unknown_optional_name": (None, live + [("ha_synthetic_optional", "optional_absent")]),
            "optional_name_substituted": (None, [
                ("ha_synthetic_optional", "optional_absent") if n == "ha_read_file" else (n, s)
                for n, s in live]),
            "duplicate_optional_name": (None, live + [("ha_list_files", "prohibited_withheld")]),
        }
        for label, (tools, states) in cases.items():
            with self.subTest(case=label):
                self.assertFalse(self.valid(tools, states=states))


class ReviewedAccountingGatewayTests(Harness):
    """The reviewed flag is false for each real gap and gates nothing."""

    def gap_shapes(self, version):
        base = captured(version)
        state = _named(base, "ha_get_state")
        app = _named(base, "ha_get_app")
        extra = deepcopy(app)
        extra["name"] = "ha_synthetic_unreviewed_read"
        without_state = [t for t in base if t is not state]
        # shape -> (tools, optional_reviewed_accounting_valid). The HAMCP-162
        # optional flag keeps its count-based meaning, so it stays true for
        # the balanced and drift shapes.
        return {
            "balanced_missing_duplicate": (without_state + [deepcopy(app)], True),
            "missing_read": (without_state, False),
            "missing_non_read": ([t for t in base if t.get("name") != "ha_bulk_control"], False),
            "duplicate": (base + [deepcopy(app)], False),
            "unreviewed_extra": (base + [extra], False),
            **{f"drift_{name}": (_with_description(base, name), True)
               for name in y.sibling_tools(version)},
        }

    def comparable(self, gateway):
        # Everything except the flag and the two wall-clock stamps.
        health = dict(gateway.health_snapshot())
        for field in ("reviewed_tool_accounting_valid", "last_catalog_refresh_at",
                      "last_discovery_attempt_at"):
            health.pop(field)
        return health, self.exposed(gateway)

    async def test_each_real_gap_reports_false_and_gates_nothing(self):
        for version in VERSIONS:
            for shape, (tools, optional_valid) in self.gap_shapes(version).items():
                for mode in ("A", "B"):
                    with self.subTest(version=version, shape=shape, mode=mode):
                        gateway, transport = await self.gateway(version, deepcopy(tools), mode=mode)
                        health = gateway.health_snapshot()
                        self.assertEqual(health["upstream_advertised_tool_count"], len(tools))
                        self.assertFalse(health["reviewed_tool_accounting_valid"])
                        self.assertIs(health["optional_reviewed_accounting_valid"], optional_valid)
                        self.assertNotIn("ha_synthetic_unreviewed_read", self.exposed(gateway))
                        self.assertFalse(set(y.sibling_tools(version)) & self.exposed(gateway))
                        self.assertEqual(transport.sent, [])
                        # The same catalog with the flag forced true publishes
                        # the same health, exposure, admission and counters.
                        with patch.object(gw, "_reviewed_tool_accounting_valid", return_value=True):
                            forced, forced_transport = await self.gateway(version, deepcopy(tools), mode=mode)
                        self.assertTrue(forced.health_snapshot()["reviewed_tool_accounting_valid"])
                        self.assertEqual(self.comparable(forced), self.comparable(gateway))
                        self.assertEqual(forced_transport.sent, [])

    async def test_sibling_drift_keeps_the_reader_callable(self):
        for mode in ("A", "B"):
            with self.subTest(mode=mode):
                live, _ = await self.gateway(PRIMARY, mode=mode)
                gateway, transport = await self.gateway(
                    PRIMARY, _with_description(captured(PRIMARY), "ha_list_files"), mode=mode)
                health = gateway.health_snapshot()
                self.assertFalse(health["reviewed_tool_accounting_valid"])
                self.assertEqual([item["tool"] for item in health["optional_sibling_drift"]], ["ha_list_files"])
                self.assertEqual(self.exposed(gateway), self.exposed(live))
                self.assertEqual(health["admission_status"], live.health_snapshot()["admission_status"])
                result = await call(gateway, TOOL, {"yaml_path": "recorder"})
                self.assertTrue(result["success"], result)
                self.assertEqual(transport.sent, [(TOOL, sent_arguments("recorder", PRIMARY))])

    async def test_unknown_optional_state_reports_false(self):
        # Fault injection: no normal producer of an unknown state exists.
        original = gw.evaluate_optional
        for name in y.optional_names(PRIMARY):
            def unknown(*args, _name=name, **kwargs):
                optional = original(*args, **kwargs)
                return _with_optional_states(optional, [
                    (n, "synthetic_unknown" if n == _name else s) for n, s in optional.tools])

            for mode in ("A", "B"):
                with self.subTest(tool=name, mode=mode):
                    with patch.object(gw, "evaluate_optional", unknown):
                        gateway, transport = await self.gateway(PRIMARY, mode=mode)
                    health = gateway.health_snapshot()
                    self.assertEqual(health["optional_tools"][name], "synthetic_unknown")
                    self.assertFalse(health["reviewed_tool_accounting_valid"])
                    self.assertFalse(set(y.sibling_tools(PRIMARY)) & self.exposed(gateway))
                    self.assertEqual(transport.sent, [])


# ---------------------------------------------------------------------------
# Group 10: admission and descriptor binding (R4).


def _set(path, value):
    def change(tool):
        current = tool
        for name in path[:-1]:
            current = current.setdefault(name, {})
        current[path[-1]] = value
    return change


def _drop(name):
    return lambda tool: tool.pop(name)


DRIFT = (
    ("title_changed", _set(("title",), "Read YAML Config Fragment (synthetic)"), "optional_title_changed"),
    ("title_removed", _drop("title"), "optional_descriptor_fields_changed"),
    ("description_changed", lambda t: t.update(description=t["description"] + " synthetic"),
     "optional_description_changed"),
    ("description_removed", _drop("description"), "optional_descriptor_fields_changed"),
    ("input_property_added", _set(("inputSchema", "properties", "synthetic"), {"type": "string"}),
     "optional_input_schema_changed"),
    ("input_removed", _drop("inputSchema"), "optional_descriptor_fields_changed"),
    ("output_changed", _set(("outputSchema", "synthetic"), True), "optional_output_schema_changed"),
    ("output_removed", _drop("outputSchema"), "optional_descriptor_fields_changed"),
    ("read_only_hint_false", _set(("annotations", "readOnlyHint"), False), "optional_annotations_changed"),
    ("destructive_hint_added", _set(("annotations", "destructiveHint"), True), "optional_annotations_changed"),
    ("annotation_title_changed", _set(("annotations", "title"), "Synthetic"), "optional_annotations_changed"),
    ("annotations_removed", _drop("annotations"), "optional_descriptor_fields_changed"),
    ("meta_removed", _drop("_meta"), "optional_descriptor_fields_changed"),
    ("meta_fastmcp_tags", _set(("_meta", "fastmcp", "tags"), ["System"]), "optional_meta_changed"),
    ("meta_fastmcp_added", _set(("_meta", "fastmcp", "synthetic"), 1), "optional_meta_changed"),
    ("meta_ha_mcp_pinned", _set(("_meta", "ha_mcp", "pinned"), True), "optional_meta_changed"),
    ("meta_ha_mcp_exposed", _set(("_meta", "ha_mcp", "llm_api_exposed"), True), "optional_meta_changed"),
    ("meta_ha_mcp_added", _set(("_meta", "ha_mcp", "synthetic"), "x"), "optional_meta_changed"),
    ("meta_top_added", _set(("_meta", "synthetic"), {}), "optional_meta_changed"),
    ("execution_added", _set(("execution",), {"taskSupport": "forbidden"}),
     "optional_descriptor_fields_changed"),
    ("execution_task_optional", _set(("execution",), {"taskSupport": "optional"}),
     "optional_descriptor_fields_changed"),
    ("execution_task_required", _set(("execution",), {"taskSupport": "required"}),
     "optional_descriptor_fields_changed"),
    ("icons_added", _set(("icons",), [{"src": "data:,"}]), "optional_descriptor_fields_changed"),
    ("unknown_field", _set(("x-synthetic-future",), 1), "optional_descriptor_fields_changed"),
    ("policy_out_of_shape_rules", _set(("_meta", "ha_mcp", "policy", "rules"), -1), "optional_meta_changed"),
    ("policy_out_of_shape_bool", _set(("_meta", "ha_mcp", "policy", "rules"), True), "optional_meta_changed"),
    ("policy_out_of_shape_deployment", _set(("_meta", "ha_mcp", "policy", "deployment"), "synthetic"),
     "optional_meta_changed"),
    ("policy_out_of_shape_key", _set(("_meta", "ha_mcp", "policy", "synthetic"), 1), "optional_meta_changed"),
)

POLICY_IN_SHAPE = (
    ("addon", _set(("_meta", "ha_mcp", "policy", "deployment"), "addon")),
    ("enabled", _set(("_meta", "ha_mcp", "policy", "enabled"), True)),
    ("live", _set(("_meta", "ha_mcp", "policy", "live"), True)),
    ("rules", _set(("_meta", "ha_mcp", "policy", "rules"), 3)),
)


class AdmissionTests(Harness):
    async def stock_names(self, version, mode="A"):
        gateway, _ = await self.gateway(version, stock_catalog(version), mode=mode)
        return self.exposed(gateway)

    async def test_stock_catalog_is_optional_absent_with_88_public_tools(self):
        self.assertEqual(ENGINEERING_STATIC_TOOL_COUNT, 116)  # HAMCP-644: + create_config_entry_reload_plan; HAMCP-501 W6: + native ha_search; HAMCP-229 + HAMCP-290 + HAMCP-134: + reliability batch, marketplace inventory, security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445 + HAMCP-591: + scenes, labels, categories, groups, helpers, dashboard resources, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events); HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-621: + list_themes
        for version in VERSIONS:
            for mode in ("A", "B"):
                with self.subTest(version=version, mode=mode):
                    gateway, transport = await self.gateway(version, stock_catalog(version), mode=mode)
                    health = gateway.health_snapshot()
                    self.assertEqual(health["optional_tools"],
                                     {name: "optional_absent" for name in y.optional_names(version)})
                    self.assertEqual(health["quarantine_reason_counts"], {})
                    self.assertEqual(health["optional_sibling_drift"], [])
                    self.assertEqual(health["upstream_advertised_tool_count"], STOCK_UPSTREAM[version])
                    self.assertEqual(health["reviewed_policy_entry_count"], STOCK_UPSTREAM[version])
                    self.assertTrue(health["reviewed_tool_accounting_valid"])
                    # HAMCP-290: the delegated ha_get_hacs_info is retired.
                    self.assertNotIn("ha_get_hacs_info", self.exposed(gateway))
                    self.assertEqual(ENGINEERING_STATIC_TOOL_COUNT + len(self.exposed(gateway)), STOCK_PUBLIC)
                    self.assertNotIn(TOOL, self.exposed(gateway))
                    self.assertEqual(transport.sent, [])

    async def test_exact_catalog_admits_the_reader_for_88_public_tools(self):
        for version in VERSIONS:
            for mode in ("A", "B"):
                with self.subTest(version=version, mode=mode):
                    stock = await self.stock_names(version, mode)
                    gateway, transport = await self.gateway(version, mode=mode)
                    health = gateway.health_snapshot()
                    self.assertEqual(health["optional_tools"], optional_states(version))
                    self.assertTrue(health["optional_reviewed_accounting_valid"])
                    # K9: 78 -> 81 (8.4.3) and 77 -> 80 (8.5.0); 9.2.0 binds
                    # four siblings, 77 -> 82. HAMCP-198 supersedes D3: the
                    # bound optional names are reviewed tools, so the stock
                    # flag is true as well.
                    self.assertEqual(health["upstream_advertised_tool_count"],
                                     STOCK_UPSTREAM[version] + len(y.optional_names(version)))
                    self.assertEqual(health["reviewed_policy_entry_count"], STOCK_UPSTREAM[version])
                    self.assertTrue(health["reviewed_tool_accounting_valid"])
                    self.assertEqual(health["optional_sibling_drift"], [])
                    self.assertEqual(self.exposed(gateway), stock | {TOOL})
                    self.assertEqual(ENGINEERING_STATIC_TOOL_COUNT + len(self.exposed(gateway)), STOCK_PUBLIC + 1)
                    self.assertEqual(transport.sent, [])
                    result = await call(gateway, TOOL, {"yaml_path": "recorder"})
                    self.assertTrue(result["success"], result)
                    self.assertEqual(result["data"]["value"], {"purge_keep_days": 10})
                    self.assertEqual(transport.sent, [(TOOL, sent_arguments("recorder", version))])
                    self.assertEqual(transport.sent[0][1]["file"], "configuration.yaml")

    async def test_unaccounted_advertised_tool_keeps_accounting_false(self):
        # HAMCP-198: the optional model never masks an unreviewed tool. One
        # extra advertised name that is neither a stock policy entry nor a
        # bound optional tool keeps both flags false, with or without the
        # reader, and the extra name is never exposed.
        for version in VERSIONS:
            for base in (captured(version), stock_catalog(version)):
                extra = deepcopy(next(t for t in base if t.get("name") != TOOL))
                extra["name"] = "ha_synthetic_unreviewed_read"
                for mode in ("A", "B"):
                    with self.subTest(version=version, mode=mode, tools=len(base)):
                        gateway, transport = await self.gateway(version, base + [extra], mode=mode)
                        health = gateway.health_snapshot()
                        self.assertEqual(health["upstream_advertised_tool_count"], len(base) + 1)
                        self.assertFalse(health["reviewed_tool_accounting_valid"])
                        self.assertFalse(health["optional_reviewed_accounting_valid"])
                        self.assertNotIn(extra["name"], self.exposed(gateway))
                        self.assertEqual(transport.sent, [])

    async def test_count_and_review_are_each_required_for_accounting(self):
        # HAMCP-198: the count and the unreviewed check each keep the flags
        # false on their own. A missing stock tool or a duplicate stock name
        # unbalances the count with nothing unreviewed; a missing stock tool
        # plus one unreviewed name balances the count with one unreviewed.
        for version in VERSIONS:
            base = captured(version)
            stock = [t for t in base if t.get("name") != TOOL]
            extra = deepcopy(stock[0])
            extra["name"] = "ha_synthetic_unreviewed_read"
            missing = [t for t in base if t is not stock[0]]
            shapes = {
                "missing": (missing, 0),
                "duplicate": (base + [deepcopy(stock[0])], 0),
                "balanced_unreviewed": (missing + [extra], 1),
            }
            for shape, (tools, unreviewed) in shapes.items():
                with self.subTest(version=version, shape=shape):
                    gateway, transport = await self.gateway(version, tools)
                    health = gateway.health_snapshot()
                    self.assertEqual(health["upstream_advertised_tool_count"], len(tools))
                    self.assertEqual(health["unreviewed_tool_count"], unreviewed)
                    self.assertFalse(health["reviewed_tool_accounting_valid"])
                    self.assertFalse(health["optional_reviewed_accounting_valid"])
                    self.assertNotIn(extra["name"], self.exposed(gateway))
                    self.assertEqual(transport.sent, [])

    async def test_repeated_captures_reproduce_the_binding(self):
        # A2, B, S and S2 are later captures of the same versions (D1). The
        # two 9.2.0 captures are byte-identical (S8_SUMS); one is committed.
        sums = S8_SUMS.read_text().splitlines()
        for name in S8_CAPTURES:
            self.assertIn(f"{y._CAPTURES['9.2.0'][2]}  {name}", sums)
        for version in VERSIONS:
            binding = y.OPTIONAL_TOOL_BINDINGS[(version, TOOL)]
            for label in repeat_labels(version):
                with self.subTest(version=version, capture=label):
                    tool = descriptor(captured(version, label))
                    self.assertEqual(
                        runtime_contract_fingerprint(tool, model=binding.runtime_contract_fingerprint_model),
                        binding.runtime_contract_fingerprint)
                    self.assertEqual(tuple(sorted(tool)), binding.top_level_fields)
                    gateway, _ = await self.gateway(version, captured(version, label))
                    self.assertEqual(self.optional(gateway)[TOOL], "admitted")

    async def test_every_descriptor_mutation_quarantines_only_the_reader(self):
        for version in VERSIONS:
            stock = await self.stock_names(version)
            for name, change, reason in DRIFT:
                with self.subTest(version=version, mutation=name):
                    self.assertEqual(y.match_descriptor(with_reader(version, change),
                                                        y.OPTIONAL_TOOL_BINDINGS[(version, TOOL)]).reason, reason)
                    gateway, transport = await self.gateway(version, with_reader(version, change))
                    self.assert_reader_only_refused(gateway, transport, stock, f"quarantined:{reason}")
                    result = await call(gateway, HEALTH, {"sections": ["repairs"]})
                    self.assertTrue(result["success"], result)
                    self.assertEqual([tool for tool, _ in transport.sent], [HEALTH])

    async def test_descriptor_mutations_quarantine_in_signed_mode(self):
        stock = await self.stock_names(PRIMARY, "B")
        for name, change, reason in DRIFT[::3]:
            with self.subTest(mutation=name):
                gateway, transport = await self.gateway(PRIMARY, with_reader(PRIMARY, change), mode="B")
                self.assert_reader_only_refused(gateway, transport, stock, f"quarantined:{reason}")

    async def test_renamed_reader_is_absent_and_never_dispatched(self):
        stock = await self.stock_names(PRIMARY)
        gateway, transport = await self.gateway(
            PRIMARY, with_reader(PRIMARY, _set(("name",), "ha_config_get_yaml_v2")))
        self.assert_reader_only_refused(gateway, transport, stock, "optional_absent")
        self.assertNotIn("ha_config_get_yaml_v2", self.exposed(gateway))

    async def test_a_policy_block_on_the_92_reader_quarantines_it(self):
        # HAMCP-437 I2a: the in-shape ``_meta.ha_mcp.policy`` variation was
        # 8.4.3/8.5.0-only (those readers carried the block); both rows are
        # retired. 9.2.0 has no policy block to vary: adding one is a
        # descriptor change.
        for version in VERSIONS:
            self.assertEqual(descriptor(captured(version))["_meta"], {"fastmcp": {"tags": ["System", "beta"]}})
            stock = await self.stock_names(version)
            for name, change in POLICY_IN_SHAPE:
                with self.subTest(version=version, state=name):
                    gateway, transport = await self.gateway(version, with_reader(version, change))
                    self.assert_reader_only_refused(gateway, transport, stock, "quarantined:optional_meta_changed")

    async def test_duplicate_quarantines_only_the_reader(self):
        for version in VERSIONS:
            stock = await self.stock_names(version)
            tools = captured(version)
            tools.append(deepcopy(descriptor(tools)))
            with self.subTest(version=version):
                gateway, transport = await self.gateway(version, tools)
                self.assert_reader_only_refused(gateway, transport, stock,
                                                "quarantined:optional_descriptor_duplicate")
                self.assertFalse(gateway.health_snapshot()["optional_reviewed_accounting_valid"])

    async def test_source_commit_mismatch_withholds_only_the_reader(self):
        stock = await self.stock_names(PRIMARY)
        binding = y.OPTIONAL_TOOL_BINDINGS[(PRIMARY, TOOL)]
        with patch.dict(y.OPTIONAL_TOOL_BINDINGS,
                        {(PRIMARY, TOOL): replace(binding, source_commit="0" * 40)}):
            gateway, transport = await self.gateway(PRIMARY)
        self.assert_reader_only_refused(gateway, transport, stock,
                                        "withheld:optional_source_commit_mismatch")

    async def test_held_disposition_refuses(self):
        for version in VERSIONS:
            stock = await self.stock_names(version)
            with self.subTest(version=version), patch.dict(y.OPTIONAL_TOOL_DISPOSITIONS, {version: "held"}):
                gateway, transport = await self.gateway(version)
                self.assert_reader_only_refused(gateway, transport, stock, "held")
                selection = await self.selection(version)
                self.assertIsNone(selection.optional_extension)
                self.assertEqual(selection.optional_withheld_reason, "optional_disposition_held")

    async def selection(self, version):
        gateway, _ = await self.gateway(version, mode="B")
        return gateway._readmission_selector.select(
            server_name="ha-mcp", version=version, protocol_version="2025-03-26")

    def test_read_gateway_held_and_every_unbound_version_withhold(self):
        for version in VERSIONS:
            release = self.compiled.by_version[version]
            held = replace(release, provider_dispositions=tuple(
                (surface, "held" if surface == "read_gateway" else value)
                for surface, value in release.provider_dispositions))
            self.assertEqual(y.withheld_reason(release, signed_selection=False), None)
            self.assertEqual(y.withheld_reason(held, signed_selection=False), "optional_disposition_held")
            self.assertEqual(y.evaluate_optional(captured(version), held).status, "held")
            self.assertEqual(y.withheld_reason(release, signed_selection=True), "optional_signed_selection")
        self.assertEqual(y.withheld_reason(None, signed_selection=False), "optional_binding_absent")
        # HAMCP-437 I2a: the shipped registry holds only 9.2.0 (admitted,
        # HAMCP-371 N29); an unlisted version stays held
        # (test_an_unlisted_version_is_never_default_admitted).
        self.assertEqual({release.version for release in self.compiled.releases}, set(VERSIONS))
        with patch.dict(y.OPTIONAL_TOOL_BINDINGS):
            del y.OPTIONAL_TOOL_BINDINGS[(PRIMARY, TOOL)]
            self.assertEqual(y.withheld_reason(self.compiled.by_version[PRIMARY], signed_selection=False),
                             "optional_binding_absent")

    async def test_read_gateway_held_withholds_through_the_gateway(self):
        release = self.compiled.by_version[PRIMARY]
        held = replace(release, provider_dispositions=tuple(
            (surface, "held" if surface == "read_gateway" else value)
            for surface, value in release.provider_dispositions))
        registry = replace(self.compiled, releases=tuple(
            held if item.version == PRIMARY else item for item in self.compiled.releases))
        with patch("ha_mcp_engineering.providers.upstream_read_gateway.load_reviewed_upstream_release_registry",
                   return_value=registry):
            gateway, transport = await self.gateway(PRIMARY)
        self.assertNotIn(TOOL, self.exposed(gateway))
        self.assertEqual(transport.sent, [])

    async def test_revoked_release_refuses_with_zero_calls(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                gateway, transport = await self.gateway(version, mode="B", revoked=(version,))
                health = gateway.health_snapshot()
                self.assertEqual(health["readmission_authority_source"], "signed_registry")
                self.assertEqual(health["optional_tools"][TOOL], "withheld:optional_signed_selection")
                self.assertEqual(self.exposed(gateway), set())
                self.assertEqual(transport.sent, [])

    def test_load_assertions_fail_closed(self):
        registry = self.compiled
        y.validate_bindings_against_registry(registry)
        binding = y.OPTIONAL_TOOL_BINDINGS[(PRIMARY, TOOL)]
        cases = (
            ("optional_disposition_versions_mismatch",
             {"dispositions": {k: v for k, v in y.OPTIONAL_TOOL_DISPOSITIONS.items() if k != PRIMARY}}),
            ("optional_disposition_versions_mismatch",
             {"dispositions": {**y.OPTIONAL_TOOL_DISPOSITIONS, "9.9.9": "held"}}),
            ("optional_disposition_invalid",
             {"dispositions": {**y.OPTIONAL_TOOL_DISPOSITIONS, PRIMARY: "default"}}),
            ("optional_binding_version_unknown",
             {"bindings": {("9.9.9", TOOL): replace(binding, version="9.9.9")}}),
            ("optional_binding_version_unknown",
             {"bindings": {("8.4.3", TOOL): binding}}),
            ("optional_binding_model_mismatch",
             {"bindings": {(PRIMARY, TOOL): replace(
                 binding, runtime_contract_fingerprint_model="ha-mcp-operational-tool-descriptor-v1")}}),
            ("optional_binding_model_invalid",
             {"bindings": {(PRIMARY, TOOL): replace(binding, binding_model="synthetic-model")}}),
            ("optional_admitted_binding_absent",
             {"removed_bindings": ((PRIMARY, TOOL),)}),
        )
        for code, change in cases:
            with self.subTest(code=code, change=sorted(change)):
                with self.patched_tables(**change):
                    with self.assertRaisesRegex(y.OptionalBindingError, f"^{code}$"):
                        y.validate_bindings_against_registry(registry)
                    # The shipped registry load is the assertion point.
                    with self.assertRaisesRegex(UpstreamToolPolicyError, f"^{code}$"):
                        load_reviewed_upstream_release_registry(RELEASE_REGISTRY_PATH)

    @contextmanager
    def patched_tables(self, dispositions=None, bindings=None, removed_bindings=()):
        with patch.dict(y.OPTIONAL_TOOL_DISPOSITIONS, clear=dispositions is not None), \
                patch.dict(y.OPTIONAL_TOOL_BINDINGS):
            if dispositions is not None:
                y.OPTIONAL_TOOL_DISPOSITIONS.update(dispositions)
            if bindings is not None:
                y.OPTIONAL_TOOL_BINDINGS.update(bindings)
            for key in removed_bindings:
                del y.OPTIONAL_TOOL_BINDINGS[key]
            yield

    def test_an_unlisted_version_is_never_default_admitted(self):
        # HAMCP-184 rule: a version missing from the disposition table is
        # held, even with an otherwise matching binding for it.
        release = replace(self.compiled.by_version[PRIMARY], version="9.9.9")
        binding = y.OPTIONAL_TOOL_BINDINGS[(PRIMARY, TOOL)]
        with self.patched_tables(bindings={("9.9.9", TOOL): binding}):
            self.assertNotIn("9.9.9", y.OPTIONAL_TOOL_DISPOSITIONS)
            self.assertEqual(y.withheld_reason(release, signed_selection=False),
                             "optional_disposition_held")
            self.assertEqual(y.evaluate_optional(captured(PRIMARY), release).status, "held")

    def test_every_registry_version_has_an_explicit_disposition(self):
        self.assertEqual(set(y.OPTIONAL_TOOL_DISPOSITIONS), {r.version for r in self.compiled.releases})
        # HAMCP-437 I2a: the 9.1.x rows and the 8.6.0 hold are retired.
        self.assertEqual(y.OPTIONAL_TOOL_DISPOSITIONS, {version: "admitted" for version in VERSIONS})

    def test_captures_are_pinned_with_provenance(self):
        for version in VERSIONS:
            for tool in y.optional_names(version):
                binding = y.OPTIONAL_TOOL_BINDINGS[(version, tool)]
                with self.subTest(version=version, tool=tool):
                    raw = (ROOT / binding.capture_resource).read_bytes()
                    self.assertEqual(sha256(raw).hexdigest(), binding.capture_sha256)
                    self.assertEqual(binding.source_commit, self.compiled.by_version[version].source_commit)
                    capture = json.loads(raw)
                    self.assertEqual(capture["server_version"] if version == "9.2.0"
                                     else capture["initialize_result"]["serverInfo"]["version"], version)
                    observed = next(t for t in json.loads(raw)["tools"] if t["name"] == tool)
                    self.assertEqual(runtime_contract_fingerprint(observed, model=binding.runtime_contract_fingerprint_model),
                                     binding.runtime_contract_fingerprint)
                    self.assertEqual(binding.binding_model, y.BINDING_MODEL)
                    self.assertEqual(binding.adapter_token is not None, tool == TOOL)
                    self.assertEqual(binding.classification,
                                     "mixed_or_requires_wrapper" if tool == TOOL else "prohibited")
        manifest = (EVIDENCE / "MANIFEST.sha256").read_text()
        sums = S8_SUMS.read_text().splitlines()
        for version in VERSIONS:
            digest = y.OPTIONAL_TOOL_BINDINGS[(version, TOOL)].capture_sha256
            if version == "9.2.0":
                self.assertIn(f"{digest}  {S8_CAPTURES[0]}", sums)
            else:
                self.assertIn(f"{digest}  ./captures/catalog-{version}-A.json", manifest)

    async def test_siblings_are_never_exposed_or_dispatched(self):
        siblings = y.sibling_tools(PRIMARY)
        drifted_siblings = captured(PRIMARY)
        for item in drifted_siblings:
            if item["name"] in siblings:
                item["description"] += " synthetic"
        states = (
            ("admitted", "A", captured(PRIMARY), ()),
            ("quarantined", "A", with_reader(PRIMARY, _drop("title")), ()),
            ("sibling_drift", "A", drifted_siblings, ()),
            ("signed", "B", captured(PRIMARY), (PRIMARY,)),
            ("compiled", "B", captured(PRIMARY), ()),
        )
        for name, mode, tools, revoked in states:
            with self.subTest(state=name):
                gateway, transport = await self.gateway(PRIMARY, tools, mode=mode, revoked=revoked)
                self.assertFalse(set(siblings) & self.exposed(gateway))
                for sibling in siblings:
                    self.assertEqual(self.optional(gateway)[sibling], "prohibited_withheld")
                self.assertEqual(transport.sent, [])
        gateway, _ = await self.gateway(PRIMARY, drifted_siblings)
        self.assertEqual(self.optional(gateway)[TOOL], "admitted")
        self.assertEqual(sorted(tool for tool, _ in gateway.health_snapshot()["optional_sibling_drift"])
                         if gateway.health_snapshot()["optional_sibling_drift"]
                         and isinstance(gateway.health_snapshot()["optional_sibling_drift"][0], (list, tuple))
                         else sorted(item["tool"] for item in gateway.health_snapshot()["optional_sibling_drift"]),
                         sorted(siblings))
        for sibling in siblings:
            with self.assertRaises(y.OptionalBindingError):
                y.synthesized_policy_entry(y.OPTIONAL_TOOL_BINDINGS[(PRIMARY, sibling)])


# ---------------------------------------------------------------------------
# Group 11: generation and lease (R5).


class GenerationLeaseTests(Harness):
    async def test_compiled_selections_read_through_a_committed_lease(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                gateway, transport = await self.gateway(version, mode="B")
                coordinator = gateway._readmission_coordinator
                selection = gateway._readmission_selector.select(
                    server_name="ha-mcp", version=version, protocol_version="2025-03-26")
                self.assertEqual(selection.authority_source.value, "compiled_exact")
                self.assertIsNotNone(selection.optional_extension)
                self.assertIsNone(selection.optional_withheld_reason)
                generation = coordinator.generation_for(UpstreamSurface.HA_MCP)
                decision = generation.decision_for(TOOL)
                self.assertTrue(decision.disposition.admitted)
                self.assertEqual(decision.profile_id, selection.optional_extension.profile_id)
                result = await call(gateway, TOOL, {"yaml_path": "recorder"})
                self.assertTrue(result["success"], result)
                self.assertEqual(len(transport.sent), 1)
                health = coordinator.health_projection()
                self.assertEqual(health["active_commit_count"] if "active_commit_count" in health
                                 else sum(s["active_commit_count"] for s in health["surfaces"]), 0)

    async def test_extension_changes_the_authority_token_and_not_the_stock_profile(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                admitted = await AdmissionTests.selection(self, version)
                with patch.dict(y.OPTIONAL_TOOL_DISPOSITIONS, {version: "held"}):
                    held = await AdmissionTests.selection(self, version)
                self.assertEqual(admitted.profile.to_mapping(), held.profile.to_mapping())
                self.assertEqual(admitted.profile.profile_id, held.profile.profile_id)
                self.assertNotEqual(admitted.authority_token, held.authority_token)
                self.assertEqual(admitted.authority.fingerprint != held.authority.fingerprint, True)
                self.assertEqual(held.profiles, (held.profile,))
                self.assertEqual(admitted.profiles, (admitted.profile, admitted.optional_extension))
                self.assertTrue(admitted.optional_extension.profile_id.startswith(f"ha-mcp-optional-yaml-{version}-"))

    async def test_authority_token_binds_the_extension_itself(self):
        admitted = await AdmissionTests.selection(self, PRIMARY)
        extension = admitted.optional_extension
        stock_only = replace(admitted, optional_extension=None)
        # Without an extension the token is the stock material, byte-identical.
        self.assertEqual(stock_only.authority_token, evidence_fingerprint({
            "profile": admitted.profile.to_mapping(),
            "authority": admitted.authority.material_mapping(),
        }))
        self.assertNotEqual(admitted.authority_token, stock_only.authority_token)
        # Changing only the extension, with the same authority, changes it.
        changed = replace(admitted, optional_extension=replace(
            extension, profile_version=extension.profile_version + 1))
        self.assertEqual(changed.authority.fingerprint, admitted.authority.fingerprint)
        self.assertNotEqual(changed.authority_token, admitted.authority_token)

    async def test_withheld_selections_report_the_reason(self):
        for change, reason in (
            ({"dispositions": {PRIMARY: "held"}}, "optional_disposition_held"),
            ({"commit": "0" * 40}, "optional_source_commit_mismatch"),
        ):
            with self.subTest(reason=reason):
                binding = y.OPTIONAL_TOOL_BINDINGS[(PRIMARY, TOOL)]
                with patch.dict(y.OPTIONAL_TOOL_DISPOSITIONS, change.get("dispositions", {})), \
                        patch.dict(y.OPTIONAL_TOOL_BINDINGS, {(PRIMARY, TOOL): replace(
                            binding, source_commit=change.get("commit", binding.source_commit))}):
                    selection = await AdmissionTests.selection(self, PRIMARY)
                    gateway, transport = await self.gateway(PRIMARY, mode="B")
                self.assertIsNone(selection.optional_extension)
                self.assertEqual(selection.optional_withheld_reason, reason)
                self.assertNotIn(TOOL, self.exposed(gateway))
                # An observed reader outside every installed profile gets the
                # coordinator's existing non-admitted decision; no route lease.
                decision = gateway._readmission_coordinator.generation_for(
                    UpstreamSurface.HA_MCP).decision_for(TOOL)
                self.assertFalse(decision.disposition.admitted)
                self.assertIsNone(decision.profile_id)
                self.assertIsNone(gateway._readmission_coordinator.acquire_route(TOOL, session_id=SESSION))
                self.assertEqual(transport.sent, [])
        # An unknown version is refused as a whole, before any optional state.
        gateway, transport = await self.gateway(PRIMARY, captured(PRIMARY), mode="B")
        transport.catalog = replace(transport.catalog, server_version="9.2.9")
        await gateway.initialize(gateway.synthetic_server)
        self.assertNotIn(TOOL, self.exposed(gateway))
        self.assertEqual(transport.sent, [])

    async def race(self, mode, hook, *, tool=TOOL, arguments=None, version=PRIMARY):
        gateway, transport = await self.gateway(version, mode=mode)
        transport.between = lambda: hook(gateway, transport)
        result = await call(gateway, tool, arguments or {"yaml_path": "recorder"})
        return gateway, transport, result

    @staticmethod
    async def reinitialize(gateway, transport, tools=None, *, session_id=None):
        if tools is not None or session_id is not None:
            transport.set_tools(tools if tools is not None else transport.catalog.tools,
                                session_id=session_id)
        await gateway.initialize(gateway.synthetic_server)

    async def test_zero_dispatch_after_changes_between_admission_and_dispatch(self):
        binding = y.OPTIONAL_TOOL_BINDINGS[(PRIMARY, TOOL)]

        async def session_change(g, t):
            await self.reinitialize(g, t, session_id="synthetic-ha-mcp-session-2")

        async def catalog_refresh_reader_removed(g, t):
            await self.reinitialize(g, t, stock_catalog(PRIMARY))

        async def catalog_refresh_stock_drift(g, t):
            tools = captured(PRIMARY)
            next(item for item in tools if item["name"] == HEALTH)["description"] += " synthetic"
            await self.reinitialize(g, t, tools)

        async def optional_drift(g, t):
            await self.reinitialize(g, t, with_reader(PRIMARY, _drop("title")))

        async def disposition_change(g, t):
            with patch.dict(y.OPTIONAL_TOOL_DISPOSITIONS, {PRIMARY: "held"}):
                await self.reinitialize(g, t)

        async def extension_change(g, t):
            with patch.dict(y.OPTIONAL_TOOL_BINDINGS,
                            {(PRIMARY, TOOL): replace(binding, source_commit="0" * 40)}):
                await self.reinitialize(g, t)

        async def authority_retirement(g, t):
            self.assertIsNotNone(g._readmission_coordinator.retire_surface_authority(UpstreamSurface.HA_MCP))

        # Mode A has no coordinator: its linearization point is route
        # identity, so only changes that replace the reader's route apply.
        # Mode B adds the session-bound lease and generation retirement.
        cases = {
            "A": (catalog_refresh_reader_removed, optional_drift, disposition_change, extension_change),
            "B": (session_change, catalog_refresh_reader_removed, catalog_refresh_stock_drift,
                  optional_drift, disposition_change, extension_change, authority_retirement),
        }
        for mode, hooks in cases.items():
            for hook in hooks:
                with self.subTest(mode=mode, change=hook.__name__):
                    gateway, transport, result = await self.race(mode, hook)
                    self.assertFalse(result.get("success"), result)
                    self.assertNotIn("data", result)
                    self.assertEqual(transport.sent, [], result)
                    self.assertFalse(result["metadata"]["fallback_occurred"])

    async def test_route_preserving_refreshes_treat_the_reader_like_a_stock_read(self):
        # Existing semantics: a refresh that leaves the route unchanged (an
        # identical catalog, or in Mode A a new session) keeps the in-flight
        # route. The reader gets exactly the stock behaviour, no more.
        async def identical_refresh(g, t):
            # 9.2.0's second capture is byte-identical to the first (S8_SUMS).
            await self.reinitialize(g, t, captured(PRIMARY, repeat_labels(PRIMARY)[-1]))

        async def session_change(g, t):
            await self.reinitialize(g, t, session_id="synthetic-ha-mcp-session-2")

        for mode, hook in (("A", identical_refresh), ("B", identical_refresh), ("A", session_change)):
            outcomes = []
            for tool, arguments in ((TOOL, {"yaml_path": "recorder"}), (HEALTH, {"sections": ["repairs"]})):
                with self.subTest(mode=mode, change=hook.__name__, tool=tool):
                    _, transport, result = await self.race(mode, hook, tool=tool, arguments=arguments)
                    outcomes.append((bool(result.get("success")), len(transport.sent)))
            self.assertEqual(outcomes[0], outcomes[1], (mode, hook.__name__))
            self.assertEqual(outcomes[0], (True, 1))

    async def test_leases_are_single_use_session_bound_and_retired(self):
        gateway, transport = await self.gateway(PRIMARY, mode="B")
        coordinator = gateway._readmission_coordinator
        self.assertIsNone(coordinator.acquire_route(TOOL, session_id="synthetic-foreign-session"))
        lease = coordinator.acquire_route(TOOL, session_id=SESSION)
        self.assertIsNotNone(lease)
        self.assertIsNone(coordinator.commit_route(lease, session_id="synthetic-foreign-session"))
        lease = coordinator.acquire_route(TOOL, session_id=SESSION)
        commit = coordinator.commit_route(lease, session_id=SESSION)
        self.assertIsNotNone(commit)
        self.assertIsNone(coordinator.commit_route(lease, session_id=SESSION))  # replayed
        self.assertTrue(coordinator.finish_committed(commit))
        retired = coordinator.acquire_route(TOOL, session_id=SESSION)
        await self.reinitialize(gateway, transport, with_reader(PRIMARY, _drop("title")))
        self.assertIsNone(coordinator.commit_route(retired, session_id=SESSION))
        self.assertIsNone(coordinator.acquire_route(TOOL, session_id=SESSION))
        self.assertEqual(transport.sent, [])

    async def test_result_after_retirement_does_not_readmit_or_reexpose(self):
        for mode in ("A", "B"):
            with self.subTest(mode=mode):
                gateway, transport = await self.gateway(PRIMARY, mode=mode)

                async def drift():
                    await self.reinitialize(gateway, transport, with_reader(PRIMARY, _drop("title")))

                transport.during = drift
                await call(gateway, TOOL, {"yaml_path": "recorder"})
                self.assertEqual(len(transport.sent), 1)
                self.assertNotIn(TOOL, self.exposed(gateway))
                self.assertEqual(self.optional(gateway)[TOOL], "quarantined:optional_descriptor_fields_changed")
                if mode == "B":
                    decision = gateway._readmission_coordinator.generation_for(
                        UpstreamSurface.HA_MCP).decision_for(TOOL)
                    self.assertFalse(decision.disposition.admitted)
                    self.assertIsNone(gateway._readmission_coordinator.acquire_route(TOOL, session_id=SESSION))

    async def test_stock_aggregate_stays_admitted_exact_while_the_reader_is_quarantined(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                stock, _ = await self.gateway(version, stock_catalog(version), mode="B")
                admitted, _ = await self.gateway(version, mode="B")
                drifted, _ = await self.gateway(version, with_reader(version, _drop("title")), mode="B")
                for gateway in (stock, admitted, drifted):
                    generation = gateway._readmission_coordinator.generation_for(UpstreamSurface.HA_MCP)
                    self.assertIs(generation.disposition, AdmissionDisposition.ADMITTED_EXACT)
                    surface, = (item for item in gateway._readmission_coordinator.health_projection()["surfaces"]
                                if item["surface"] == UpstreamSurface.HA_MCP.value)
                    self.assertEqual(surface["disposition"], "admitted_exact")
                decision = drifted._readmission_coordinator.generation_for(
                    UpstreamSurface.HA_MCP).decision_for(TOOL)
                self.assertFalse(decision.disposition.admitted)
                self.assertEqual(self.exposed(drifted), self.exposed(stock))

    async def test_inflight_stock_lease_across_an_optional_drift_generation(self):
        async def drift(g, t):
            await self.reinitialize(g, t, with_reader(PRIMARY, _drop("title")))

        gateway, transport, result = await self.race("B", drift, tool=HEALTH,
                                                    arguments={"sections": ["repairs"]})
        self.assertFalse(result.get("success"), result)
        self.assertEqual(transport.sent, [])
        result = await call(gateway, HEALTH, {"sections": ["repairs"]})
        self.assertTrue(result["success"], result)
        self.assertEqual([tool for tool, _ in transport.sent], [HEALTH])


# ---------------------------------------------------------------------------
# Group 12: invariants unchanged.


class InvariantTests(Harness):
    def test_order_fingerprints_cover_only_stock_names(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                stock_order = [t["name"] for t in stock_catalog(version)]
                exact_order = [t["name"] for t in captured(version) if t["name"] not in y.optional_names(version)]
                self.assertEqual(exact_order, stock_order)
                self.assertEqual(schema_fingerprint(stock_order), EXACT_RUNTIME_TOOL_ORDER_FINGERPRINTS[version])
                self.assertNotEqual(schema_fingerprint([t["name"] for t in captured(version)]),
                                    EXACT_RUNTIME_TOOL_ORDER_FINGERPRINTS[version])

    def test_policy_and_registry_documents_hold_no_optional_name(self):
        registry_text = RELEASE_REGISTRY_PATH.read_text()
        for name in y.ALL_OPTIONAL_NAMES:
            self.assertNotIn(name, registry_text)
        for release in self.compiled.releases:
            with self.subTest(version=release.version):
                raw = (ROOT / release.policy_resource).read_bytes() if (ROOT / release.policy_resource).exists() \
                    else (RELEASE_REGISTRY_PATH.parent / release.policy_resource).read_bytes()
                self.assertEqual("sha256:" + sha256(raw).hexdigest(), release.policy_sha256)
                self.assertFalse(set(y.ALL_OPTIONAL_NAMES) & set(release.policy.by_name))
                for name in y.ALL_OPTIONAL_NAMES:
                    self.assertNotIn(name.encode(), raw)

    def test_whole_catalog_validator_still_refuses_the_exact_catalog(self):
        for version in VERSIONS:
            release = self.compiled.by_version[version]
            for tools, valid, extra in ((stock_catalog(version), True, 0),
                                        (captured(version), False, len(y.optional_names(version)))):
                with self.subTest(version=version, count=len(tools)):
                    result = validate_reviewed_release_catalog(
                        release, observed_server_name="ha-mcp", observed_upstream_version=version,
                        observed_protocol_version="2025-03-26", tools=tools)
                    self.assertEqual(result.valid, valid)
                    self.assertEqual(result.additional_tool_count, extra)

    async def test_stock_reads_and_profiles_are_identical_with_or_without_the_reader(self):
        for version in VERSIONS:
            for mode in ("A", "B"):
                with self.subTest(version=version, mode=mode):
                    stock, _ = await self.gateway(version, stock_catalog(version), mode=mode)
                    admitted, _ = await self.gateway(version, mode=mode)
                    drifted, _ = await self.gateway(version, with_reader(version, _drop("title")), mode=mode)
                    self.assertEqual(self.exposed(admitted) - {TOOL}, self.exposed(stock))
                    self.assertEqual(self.exposed(drifted), self.exposed(stock))
                    for gateway in (admitted, drifted):
                        for name in self.exposed(stock):
                            self.assertEqual(gateway._exposed[name].entry, stock._exposed[name].entry)
                            self.assertEqual(gateway._exposed[name].contract_fingerprint,
                                             stock._exposed[name].contract_fingerprint)
                    if mode == "B":
                        profiles = {
                            g._readmission_selector.select(
                                server_name="ha-mcp", version=version,
                                protocol_version="2025-03-26").profile.to_mapping()
                            ["profile_id"]
                            for g in (stock, admitted, drifted)
                        }
                        self.assertEqual(len(profiles), 1)

    async def test_power_fan_and_dashboard_admission_are_unchanged(self):
        # HAMCP-638: power and fan no longer admit a ha-mcp catalog or take a
        # gateway authority token, so only the dashboard attestation can still
        # move with the YAML reader's state; the removed pieces stay removed.
        for version in VERSIONS:
            catalogs = {
                "stock": stock_catalog(version),
                "admitted": captured(version),
                "quarantined": with_reader(version, _drop("title")),
            }
            outcomes = {}
            for name, tools in catalogs.items():
                gateway, _ = await self.gateway(version, tools)
                health = gateway.health_snapshot()
                for provider_type in (PowerProvider, FanProvider):
                    self.assertFalse(hasattr(provider_type, "validate_catalog"))
                for removed in ("power_provider_authority_token", "fan_provider_authority_token",
                                "helper_provider_authority_token"):
                    self.assertFalse(hasattr(gateway, removed), removed)
                outcomes[name] = health["dashboard_attestation_status"]
            with self.subTest(version=version):
                self.assertEqual(outcomes["admitted"], outcomes["quarantined"])
                self.assertEqual(outcomes["admitted"], outcomes["stock"])


# ---------------------------------------------------------------------------
# Group 13: Core.


def synthetic_core_entry(version):
    return core_entry(version, typed_operations=True)


@signed_reference_required
class CoreTests(Harness):
    asyncSetUp = core_continuity.CoreContinuityTests.asyncSetUp
    runtime = core_continuity.CoreContinuityTests.runtime
    next_journal = core_continuity.CoreContinuityTests.next_journal

    def test_the_reader_has_an_explicit_core_mapping(self):
        self.assertEqual(delegated_requirements(TOOL), y.CORE_REQUIREMENTS)
        self.assertEqual(DELEGATED_CORE_REQUIREMENTS[TOOL], ("core.basic_rest_read", "core.basic_websocket_read"))
        # HAMCP-290: the retired delegated ha_get_hacs_info row is removed.
        self.assertFalse(RETIRED_DELEGATED_READS & set(DELEGATED_CORE_REQUIREMENTS))
        self.assertEqual(len(DELEGATED_CORE_REQUIREMENTS), 31 - len(RETIRED_DELEGATED_READS))
        for sibling in y.ALL_SIBLING_TOOLS:
            self.assertNotIn(sibling, DELEGATED_CORE_REQUIREMENTS)

    async def october_runtime(self, version):
        """A signed October Core (the 2026.10 device-record probe profile)."""

        signer = october.CoreSigner()
        entry = synthetic_core_entry(version)
        entry.update(
            probe_profile_id=october.OCTOBER.profile_id,
            probe_profile_sha256=october.OCTOBER.contract_fingerprint,
            capabilities=[{k: p.to_mapping()[k] for k in (
                "capability_id", "profile_id", "profile_version", "adapter_id", "contract_fingerprint")}
                for p in october.CORE_RUNTIME_CAPABILITY_PROFILES],
        )
        raw = signer.journal_raw(entries=[entry], generated_at=october.NOW)

        async def fetch(*_args):
            return raw

        registry = october.CoreReleaseRegistry(
            enabled=True, public_key=signer.public_key_base64,
            cache_path=Path(self.temporary.name) / f"core-{version}.json", fetcher=fetch,
            now=lambda: october.NOW)
        self.assertTrue(await registry.refresh())

        class Source:
            async def capture_core_snapshot(self):
                evidence = october.capability_evidence_for_probes(**october.probe_inputs(
                    registry.probe_profile_for(version), version=version))
                return {"identity": october.CORE_IDENTITY, "connected": True, "authenticated": True,
                        "session_id": "synthetic-october-core", "rest_config": {"version": version},
                        "websocket_auth_ok": {"type": "auth_ok", "ha_version": version},
                        "websocket_get_config": {"version": version}, "capability_evidence": evidence}

        core = october.CoreRuntime()
        core.configure(object(), source=Source(), release_registry=registry)
        await core.reconcile_once("startup")
        return core

    async def test_both_supported_cores_admit_and_lease_each_read(self):
        for core_version in ("2026.9.2", "2026.10.0", "2026.10.1"):
            self.raw = self.signer.journal_raw(entries=[core_entry(core_version)])
            for mode in ("A", "B"):
                with self.subTest(core=core_version, mode=mode):
                    core = (await self.runtime(core_version))[0] if core_version == "2026.9.2" \
                        else await self.october_runtime(core_version)
                    gateway, transport = await self.gateway(PRIMARY, mode=mode, core_runtime=core)
                    self.assertIn(TOOL, self.exposed(gateway))
                    result = await call(gateway, TOOL, {"yaml_path": "recorder"})
                    self.assertTrue(result["success"], result)
                    self.assertEqual(len(transport.sent), 1)
                    health = core.health_snapshot()
                    self.assertEqual((health["active_commit_count"], health["issued_lease_count"]), (0, 0))

    async def test_unknown_core_withholds_the_reader_with_zero_calls(self):
        core, _ = await self.runtime("2026.9.3")
        for mode in ("A", "B"):
            with self.subTest(mode=mode):
                gateway, transport = await self.gateway(PRIMARY, mode=mode, core_runtime=core)
                self.assertNotIn(TOOL, self.exposed(gateway))
                health = gateway.health_snapshot()
                self.assertIn(TOOL, {item["tool"] for item in health["core_withheld_tools"]})
                self.assertEqual(self.optional(gateway)[TOOL], "withheld:core_unavailable")
                self.assertEqual(transport.sent, [])

    async def test_unmapped_reader_is_withheld_not_ungated(self):
        core, _ = await self.runtime()
        with patch.dict(DELEGATED_CORE_REQUIREMENTS):
            del DELEGATED_CORE_REQUIREMENTS[TOOL]
            gateway, transport = await self.gateway(PRIMARY, core_runtime=core)
        self.assertNotIn(TOOL, self.exposed(gateway))
        self.assertEqual(self.optional(gateway)[TOOL], "withheld:core_requirement_unmapped")
        self.assertEqual(transport.sent, [])

    async def test_core_retirement_before_dispatch_refuses_with_zero_calls(self):
        core, _ = await self.runtime()
        gateway, transport = await self.gateway(PRIMARY, core_runtime=core)
        self.assertIn(TOOL, self.exposed(gateway))

        async def retire():
            self.raw = self.next_journal(entries=[], revocations=[core_revocation()])
            self.assertTrue(await self.registry.refresh())

        transport.between = retire
        result = await call(gateway, TOOL, {"yaml_path": "recorder"})
        self.assertFalse(result.get("success"), result)
        self.assertEqual(transport.sent, [])


if __name__ == "__main__":
    unittest.main()
