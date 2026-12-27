"""HAMCP-129: the reviewed platform health, installed-app and config-entry adapters.

Synthetic payloads only. Every group runs for the exact 9.2.0 binding
(HAMCP-437: re-pinned from 8.4.3, 8.5.0 and 8.6.0, whose registry rows are
removed); no live Home Assistant or deployed endpoint is contacted.
"""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from ha_mcp_engineering.capabilities import build_capability_catalog  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import delegated_requirements
from ha_mcp_engineering.providers import upstream_platform_reads as platform  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    UpstreamToolPolicyError,
    load_reviewed_upstream_release_registry,
    load_upstream_tool_policy,
    validate_reviewed_release_catalog,
    validate_reviewed_release_evidence,
)
from support.shipped_920_reads import READS_920 as EXACT_READS  # noqa: E402  (HAMCP-437 A3.4)
from support.ha_mcp_captures import capture  # noqa: E402  (HAMCP-437)


HEALTH, APP, INTEGRATION = platform.HEALTH, platform.APP, platform.INTEGRATION
TOOLS = (HEALTH, APP, INTEGRATION)
VERSIONS = ("9.2.0",)
# HAMCP-371: exact 9.2.0 binds its own tokens (upstream_platform_reads.py
# ADAPTER_BINDINGS, from the S8 9.2.0 registry capture ha-mcp-9.2.0.json).
# HAMCP-437: the 9.2.0 bindings are exactly the three tools.
BINDING_VERSIONS = VERSIONS
# HAMCP-437 I2a-D (ANSWER 20261122-0305-01 B): the bindings of the removed
# rows stay in upstream_platform_reads.py as possible dead branches. No
# reviewed row admits them, so they are listed here rather than checked against
# a policy; a new binding for an unreviewed release fails the test.
RETIRED_BINDING_VERSIONS = ("8.4.3", "8.5.0", "8.6.0", "9.1.0", "9.1.2")
# A token of a release other than 9.2.0, refused under the 9.2.0 policy.
OTHER_RELEASE = "9.1.2"
# The 28 reviewed reads of 8.4.3 to 8.6.0 less the retired ha_get_hacs_info.
EXACT_READ_COUNT = 27


CANARY = "CANARY"
POLICY = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
SOURCES = {
    "8.4.3": ("v8.4.3", "eac7a3aa7063432e9af17e7d7726040e909c7b8f"),
    "8.5.0": ("v8.5.0", "311d6dc273fb4e9a5b8cde0de15f69472a64fe44"),
    "8.6.0": ("v8.6.0", "fc54437a804858732e4bc927add98e202d879a09"),
    "9.1.0": ("v9.1.0", "d2e3f4b0647d815fb32d530fed15a6a99b1d4b33"),
    "9.1.2": ("v9.1.2", "bab615dfc90cc510f5e19a9118707d0fae03a37c"),
    # HAMCP-371: release_tag and source_commit of the S8 9.2.0 registry row.
    "9.2.0": ("v9.2.0", "51e3aac788482a081807591cd5d58d07dc4e540b"),
}
TOKEN_KIND = {HEALTH: "health", APP: "apps", INTEGRATION: "integrations"}


def _canaries(prefix: str) -> dict:
    """Unlisted keys whose values must never reach a result."""

    return {
        name: f"{CANARY}-{prefix}-{name}"
        for name in (
            "options", "schema", "network", "ip_address", "hostname", "nameservers",
            "instance_id", "remote_server", "certificate_fingerprint",
            "translation_placeholders", "learn_more_url", "active_dataset_tlvs", "url",
            "ws_server_url", "log_level_raw", "ha_mcp_update", "unknown_key",
        )
    }


def _strip(value: dict, *names: str) -> dict:
    return {k: v for k, v in value.items() if k not in names}


def platform_data(**extra_domains) -> dict:
    return {
        "homeassistant": {"info": {
            "version": "2026.10.1", "installation_type": "Home Assistant OS", "dev": False,
            "hassio": True, "docker": True, "virtualenv": False, "python_version": "3.13.7",
            "os_name": "Linux", "os_version": "6.12.0", "arch": "x86_64",
            "timezone": f"{CANARY}-tz", "config_dir": f"{CANARY}-config-dir", "user": f"{CANARY}-user",
            **_canaries("ha"),
        }},
        "hassio": {"info": {
            "host_os": "Home Assistant OS 16.2", "update_channel": "stable",
            "supervisor_version": "supervisor-2026.10.0", "agent_version": "1.7.2",
            "docker_version": "28.3.3", "disk_total": 116.2, "disk_used": 21.4,
            "disk_life_time": None, "healthy": True, "supported": True,
            "virtualization": "kvm", "board": "generic-x86-64", "ntp_synchronized": True,
            "host_connectivity": {"type": "pending"},
            "supervisor_connectivity": True,
            "supervisor_api": {"type": "failed", "error": f"{CANARY}-error", "more_info": f"{CANARY}-more"},
            "version_api": {"type": "ok"},
            "installed_addons": f"{CANARY}-addon-list",
            **_canaries("hassio"),
        }},
        "cloud": {"info": {
            "logged_in": True, "relayer_connected": True, "remote_enabled": True,
            "remote_connected": True, "alexa_enabled": False, "google_enabled": False,
            "certificate_status": "ready", "iot_state": "connected",
            "can_reach_cert_server": {"type": "ok"}, "can_reach_cloud_auth": {"type": "ok"},
            "can_reach_cloud": {"type": "failed", "error": f"{CANARY}-cloud-error"},
            "subscription_expiration": f"{CANARY}-expiry",
            **_canaries("cloud"),
        }},
        "recorder": {"info": {"database_url": f"{CANARY}-database-url"}},
        "zha": {"info": {"ieee": f"{CANARY}-coordinator"}},
        **extra_domains,
    }


SECTION_PAYLOADS = {
    "repairs": {
        "issues": [{
            "domain": "hue", "issue_domain": "hue", "issue_id": "deprecated_bridge",
            "severity": "warning", "is_fixable": False, "translation_key": "deprecated",
            "breaks_in_ha_version": "2026.12.0", "created": "2026-10-01T00:00:00+00:00",
            "ignored": False, "dismissed_version": None, **_canaries("repair"),
        }],
        "dismissed_count": 1,
        "description": f"{CANARY}-repairs-description",
    },
    "zha_network": {
        "devices": [{
            "ieee": "00:11:22:33:44:55:66:77", "name": "Hall sensor", "manufacturer": "Synthetic",
            "model": "S1", "lqi": 211, "rssi": -52, "available": True,
            "nwk": f"{CANARY}-nwk", **_canaries("zha"),
        }],
        "total_count": 1,
        "description": f"{CANARY}-zha-description",
    },
    "zwave_network": {
        "controller": {
            "home_id": 3735928559, "type": "primary", "own_node_id": 1, "is_primary": True,
            "is_suc": True, "sdk_version": "7.21.0", "firmware_version": "7.21.1",
            "status": "ready", "inclusion_state": 0, "rf_region": "Europe",
            "is_rebuilding_routes": False, "supports_long_range": False,
            "nodes": [{"node_id": 9, "secret": f"{CANARY}-controller-node"}],
            **_canaries("zwave-controller"),
        },
        "nodes": [{
            "node_id": 2, "status": "alive", "is_routing": True, "is_secure": True,
            "zwave_plus_version": 2, "is_controller_node": False, "name": f"{CANARY}-node-name",
            **_canaries("zwave-node"),
        }],
        "total_count": 1,
    },
    "thread_network": {
        "border_routers": [{
            "extended_address": "aabbccddeeff0011", "channel": 15,
            "extended_pan_id": "1122334455667788", "border_agent_id": "agent-1",
            **_canaries("thread"),
        }],
        "datasets": f"{CANARY}-datasets",
    },
    "matter_network": {
        "config_entry_id": "01MATTERENTRY", "state": "loaded", "title": "Matter",
        **_canaries("matter"),
    },
    "dead_entities": {
        "summary": {"candidate_total": 1, "registry_total": 40, "notes": f"{CANARY}-notes"},
        "config_entry_orphans": {"items": [{
            "entity_id": "sensor.old", "platform": "hue", "config_entry_id": "01OLD",
            "disabled_by": None, "has_state": False, "original_name": f"{CANARY}-orphan",
            **_canaries("orphan"),
        }], "total_count": 1},
        "stale_restored": {"items": [], "total_count": 0, "hint": f"{CANARY}-hint"},
    },
    "themes": {
        "themes": ["midnight", "ocean"], "default_theme": "default",
        "default_dark_theme": None, "theme_data": {"secret": f"{CANARY}-theme"},
    },
}


def health_payload(sections=(), *, baseline=True, data=None, warnings=None) -> dict:
    payload = {
        "success": True,
        "health_info": {"type": "initial", "data": platform_data() if data is None else data} if baseline else {},
    }
    if not baseline:
        payload["baseline_available"] = False
    for name in sections:
        payload[name] = deepcopy(SECTION_PAYLOADS[name])
    if warnings:
        payload["warnings"] = warnings
    return payload


def app(slug: str, *, state: str = "started", stats=False, **fields) -> dict:
    value = {
        "name": f"App {slug}", "slug": slug, "description": "Synthetic add-on.",
        "version": "1.2.3", "state": state, "installed": True, "update_available": False,
        "repository": "core", "icon": True, "ingress_url": f"{CANARY}-ingress",
        **_canaries(f"app-{slug}"), **fields,
    }
    if stats:
        value["stats"] = {
            "cpu_percent": 1.5, "memory_percent": 2.0, "memory_usage": 104857600,
            "memory_limit": 4294967296, "network_rx": f"{CANARY}-rx", "blk_read": f"{CANARY}-blk",
        }
    return value


def apps_payload(apps, *, warnings=None) -> dict:
    payload = {
        "success": True,
        "addons": apps,
        "summary": {"total_installed": f"{CANARY}-summary", "running": 999},
    }
    if warnings:
        payload["warnings"] = warnings
    return payload


def config_entry(index: int, *, domain="hue", state="loaded", title=None, **fields) -> dict:
    return {
        "entry_id": f"ENTRY{index:04d}", "domain": domain,
        "title": f"Bridge {index}" if title is None else title, "state": state,
        "source": "user", "disabled_by": None, "supports_options": True,
        "supports_unload": True, "supports_reconfigure": False, "log_level": "WARNING",
        "pref_disable_new_entities": False, "pref_disable_polling": False,
        "unique_id": f"{CANARY}-unique-id", "data": {"token": f"{CANARY}-token"},
        "reason": f"{CANARY}-reason", "num_subentries": 0,
        **_strip(_canaries(f"entry-{index}"), "options"), **fields,
    }


def entries_payload(entries, *, has_more=False, warnings=None) -> dict:
    payload = {
        "success": True, "entries": entries, "count": len(entries), "total": len(entries),
        "has_more": has_more, "query": f"{CANARY}-echo",
    }
    if warnings:
        payload["warnings"] = warnings
    return payload


def ok(payload) -> dict:
    return {"isError": False, "structuredContent": deepcopy(payload),
            "content": [{"type": "text", "text": json.dumps(payload)}]}




def policy_entry(version: str, tool: str):
    return load_reviewed_upstream_release_registry().by_version[version].policy.by_name[tool]


# Every rejected or never-sent public argument (brief + design §7.1 group 3).
COMMON_FORBIDDEN = (
    {"slug": "core_ssh"}, {"domain": "hue"}, {"entry_id": "ENTRY0001"},
    {"include_options": True}, {"include_options": False}, {"include_schema": True},
    {"diagnostics": True}, {"config_check": True}, {"zha_network_full": True},
    {"repository": "core"}, {"source": "available"}, {"source": "installed"},
    {"include": "repairs"}, {"exact_match": False}, {"query": "x"},
    {"subentry_type": "x"}, {"device_id": "x"}, {"diagnostics_entry_id": "x"},
    {"action": "update"}, {"confirm": True},
)
REFUSALS = {
    HEALTH: [
        *(a for a in COMMON_FORBIDDEN),
        {"sections": ["diagnostics"]}, {"sections": ["config_check"]},
        {"sections": ["zha_network_full"]}, {"sections": ["repairs,diagnostics"]},
        {"sections": ["repairs,themes"]}, {"sections": ["bogus"]},
        {"sections": ["repairs", "repairs"]}, {"sections": "repairs"},
        {"sections": [1]}, {"sections": None}, {"sections": list(platform.SECTIONS) + ["repairs"]},
        {"include_dismissed_repairs": True}, {"include_dismissed_repairs": "yes"},
        {"sections": ["themes"], "include_dismissed_repairs": True},
        {"include_dismissed_repairs": 1},
    ],
    APP: [
        *(a for a in COMMON_FORBIDDEN if set(a) != {"slug"}),
        {"slug": "../core_ssh"}, {"slug": "a/b"}, {"slug": ""}, {"slug": "x" * 65},
        {"slug": ".hidden"}, {"slug": 3}, {"slug": "core ssh"},
        {"include_stats": "true"}, {"include_stats": 1}, {"include_stats": None},
    ],
    INTEGRATION: [
        *(a for a in COMMON_FORBIDDEN if set(a) not in ({"domain"}, {"entry_id"}, {"query"})),
        {"exact_match": True}, {"limit": 0}, {"limit": 101}, {"limit": True},
        {"limit": 1.5}, {"limit": "5"}, {"offset": -1}, {"offset": 201}, {"offset": False},
        {"domain": "Hue"}, {"domain": "hue.x"}, {"domain": ""}, {"domain": "a" * 65},
        {"entry_id": "ab-c"}, {"entry_id": "a" * 65}, {"entry_id": ""},
        {"query": ""}, {"query": " hue"}, {"query": "hue "}, {"query": "x\n"},
        {"query": "x\u0000"}, {"query": "x" * 65}, {"query": 5},
        {"state": "bogus"}, {"state": 1},
        {"entry_id": "ENTRY0001", "domain": "hue"}, {"entry_id": "ENTRY0001", "limit": 10},
        {"entry_id": "ENTRY0001", "limit": 50}, {"entry_id": "ENTRY0001", "offset": 0},
        {"entry_id": "ENTRY0001", "query": "x"}, {"entry_id": "ENTRY0001", "state": "loaded"},
    ],
}
ARGUMENT_TABLE = {
    HEALTH: [
        ({}, {}),
        ({"sections": []}, {}),
        ({"sections": ["themes", "repairs"]}, {"include": "repairs,themes"}),
        ({"sections": ["repairs"], "include_dismissed_repairs": True},
         {"include": "repairs", "include_dismissed_repairs": True}),
        ({"sections": ["repairs"], "include_dismissed_repairs": False}, {"include": "repairs"}),
        ({"sections": list(reversed(platform.SECTIONS))},
         {"include": ",".join(sorted(platform.SECTIONS))}),
    ],
    APP: [
        ({}, {"source": "installed", "include_stats": False}),
        ({"slug": "core_ssh"}, {"source": "installed", "include_stats": False}),
        ({"slug": None, "include_stats": False}, {"source": "installed", "include_stats": False}),
    ],
    INTEGRATION: [
        ({}, {"limit": 200, "offset": 0, "exact_match": True, "include_options": False}),
        ({"domain": "hue"}, {"limit": 200, "offset": 0, "exact_match": True,
                             "include_options": False, "query": "hue"}),
        ({"query": "Bridge"}, {"limit": 200, "offset": 0, "exact_match": True,
                               "include_options": False, "query": "Bridge"}),
        ({"domain": "hue", "query": "Bridge"}, {"limit": 200, "offset": 0, "exact_match": True,
                                                "include_options": False, "query": "hue"}),
        ({"entry_id": "ENTRY0001"}, {"limit": 200, "offset": 0, "exact_match": True,
                                     "include_options": False}),
        ({"state": "loaded", "limit": 10, "offset": 5},
         {"limit": 200, "offset": 0, "exact_match": True, "include_options": False}),
    ],
}


class ModuleTests(unittest.TestCase):
    """Adapter module behaviour, independent of the published JSON schema."""

    def test_bindings_cover_exactly_three_tools_at_each_version(self):
        reviewed = load_reviewed_upstream_release_registry().by_version
        for version in BINDING_VERSIONS:
            tools = sorted(tool for tool, bound, _s, _f in platform.ADAPTER_BINDINGS.values() if bound == version)
            self.assertEqual(tools, sorted(TOOLS))
        bound = {version for _tool, version, _s, _f in platform.ADAPTER_BINDINGS.values()}
        self.assertEqual(bound - set(reviewed), set(RETIRED_BINDING_VERSIONS))
        for token, (tool, version, source, fingerprint) in platform.ADAPTER_BINDINGS.items():
            with self.subTest(token=token):
                self.assertEqual(token, f"ha-mcp-{version}-platform-{TOKEN_KIND[tool].replace('health', 'health')}-v1")
                self.assertEqual(source, SOURCES[version][1])
                if version in RETIRED_BINDING_VERSIONS:
                    continue
                entry = policy_entry(version, tool)
                self.assertEqual(entry.argument_restrictions, (token,))
                self.assertEqual(entry.input_schema_fingerprint, fingerprint)
                self.assertEqual(entry.classification, "mixed_or_requires_wrapper")
                self.assertTrue(platform.is_platform_adapter(entry))
                self.assertTrue(entry.is_read_route)

    def test_public_schemas_are_closed(self):
        for tool, schema in platform.PUBLIC_SCHEMAS.items():
            with self.subTest(tool=tool):
                self.assertIs(schema["additionalProperties"], False)
                self.assertEqual(schema["type"], "object")
        self.assertEqual(set(platform.PUBLIC_SCHEMAS[HEALTH]["properties"]),
                         {"sections", "include_dismissed_repairs"})
        self.assertEqual(set(platform.PUBLIC_SCHEMAS[APP]["properties"]), {"slug", "include_stats"})
        self.assertEqual(set(platform.PUBLIC_SCHEMAS[INTEGRATION]["properties"]),
                         {"domain", "entry_id", "query", "state", "limit", "offset"})
        self.assertNotIn("diagnostics", platform.SECTIONS)
        self.assertNotIn("config_check", platform.SECTIONS)
        self.assertNotIn("zha_network_full", platform.SECTIONS)

    def test_argument_construction_table(self):
        for version in VERSIONS:
            for tool, cases in ARGUMENT_TABLE.items():
                entry = policy_entry(version, tool)
                for public, upstream in cases:
                    with self.subTest(version=version, tool=tool, public=public):
                        built = platform.read_arguments(entry, public)
                        self.assertEqual(built, upstream)
                        self.assertFalse({"slug", "domain", "entry_id", "diagnostics",
                                          "config_check", "zha_network_full"} & set(built))
            entry = policy_entry(version, APP)
            self.assertEqual(platform.read_arguments(entry, {"include_stats": True}),
                             {"source": "installed", "include_stats": True})
            self.assertEqual(platform.read_arguments(entry, {"include_stats": True}, stats_precheck=True),
                             {"source": "installed", "include_stats": False})

    def test_module_refuses_every_forbidden_argument_without_the_schema(self):
        for version in VERSIONS:
            for tool, cases in REFUSALS.items():
                entry = policy_entry(version, tool)
                for arguments in cases:
                    with self.subTest(version=version, tool=tool, arguments=arguments):
                        with self.assertRaises(ValueError):
                            platform.read_arguments(entry, arguments)
        with self.assertRaises(ValueError):
            platform.read_arguments(policy_entry("9.2.0", HEALTH), None)

    def test_unbound_entries_never_build_arguments_or_project(self):
        entry = policy_entry("9.2.0", HEALTH)
        for change in (
            # HAMCP-437: another tool's 9.2.0 token, and an unreleased version's.
            {"argument_restrictions": ("ha-mcp-9.2.0-platform-apps-v1",)},
            {"argument_restrictions": ("ha-mcp-9.2.1-platform-health-v1",)},
            {"argument_restrictions": ()},
            {"exposed_name": "ha_get_system_health_raw"},
            {"classification": "automatic_read"},
            {"input_schema_fingerprint": "0" * 64},
        ):
            with self.subTest(change=change):
                drifted = replace(entry, **change)
                self.assertFalse(platform.is_platform_adapter(drifted))
                with self.assertRaises(ValueError):
                    platform.read_arguments(drifted, {})
                with self.assertRaises(ValueError):
                    platform.validate_result(drifted, health_payload())
                with self.assertRaises(ValueError):
                    platform.project_result(drifted, health_payload(), {})
        annotations = replace(entry.reviewed_annotations, destructive=True)
        self.assertFalse(platform.is_platform_adapter(replace(entry, reviewed_annotations=annotations)))
        annotations = replace(entry.reviewed_annotations, read_only=False)
        self.assertFalse(platform.is_platform_adapter(replace(entry, reviewed_annotations=annotations)))

    def test_email_masking(self):
        p = platform._Projection()
        cases = {
            "Home of alice@example.com": "Home of [email]",
            "a@b and c.d+tag@mail.example.org": "[email] and [email]",
            "user@host": "[email]",
            "No address here": "No address here",
            "Hostname homeassistant.local:8123": "Hostname homeassistant.local:8123",
            "trailing @ sign": "trailing @ sign",
            "@leading": "@leading",
            "mqtt://broker.local": "mqtt://broker.local",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(p.text(raw, platform.TITLE_CAP, mask_email=True), expected)
        # Masking runs before the cap: a cut never leaves a partial address.
        raw = "x" * 115 + " alice@example.com"
        masked = platform._Projection().text(raw, platform.TITLE_CAP, mask_email=True)
        self.assertNotIn("alice", masked)
        self.assertNotIn("@", masked)
        self.assertLessEqual(len(masked), platform.TITLE_CAP)
        # "@" at the last kept position: cutting first would leave "synthuser@",
        # which no longer matches and would leak the local part.
        raw = "x" * 109 + " synthuser@example.com"
        self.assertEqual(raw.index("@"), platform.TITLE_CAP - 1)
        p = platform._Projection()
        self.assertEqual(p.text(raw, platform.TITLE_CAP, mask_email=True), "x" * 109 + " [email]")
        self.assertEqual(p.reasons, {"email_masked"})
        # Masking alone keeps a result complete; truncation does not.
        q = platform._Projection()
        q.text("alice@example.com", mask_email=True)
        self.assertEqual(q.completeness(), {"status": "complete", "reasons": []})
        q.text("x" * 201)
        self.assertEqual(q.completeness()["reasons"], ["string_truncated"])

    def test_completeness_messages(self):
        self.assertEqual(platform.completeness({"completeness": {"status": "complete", "reasons": []}}), (False, []))
        partial, warnings = platform.completeness({"completeness": {"status": "partial", "reasons": ["a", "b"]}})
        self.assertTrue(partial)
        self.assertEqual(warnings, ["The reviewed platform read is partial: a, b."])
        self.assertEqual(platform.completeness(None), (False, []))


class AdmissionTests(unittest.IsolatedAsyncioTestCase):

    async def test_binding_mismatch_refuses_policy_and_never_exposes_upstream_schema(self):
        for version in VERSIONS:
            token = f"ha-mcp-{version}-platform-apps-v1"
            tool, bound_version, source, _ = platform.ADAPTER_BINDINGS[token]
            with self.subTest(version=version):
                with patch.dict(platform.ADAPTER_BINDINGS, {token: (tool, bound_version, source, "0" * 64)}):
                    tag, commit = SOURCES[version]
                    with self.assertRaises(UpstreamToolPolicyError):
                        load_upstream_tool_policy(
                            POLICY / f"upstream_tool_policy_{version.replace('.', '_')}.json",
                            expected_version=version, expected_source_tag=tag,
                            expected_source_commit=commit)

    def test_policy_data_cannot_move_or_enable_an_adapter(self):
        for version in VERSIONS:
            path = POLICY / f"upstream_tool_policy_{version.replace('.', '_')}.json"
            value = json.loads(path.read_text())
            tag, commit = SOURCES[version]
            binding = {"expected_version": version, "expected_source_tag": tag, "expected_source_commit": commit}
            policy = load_upstream_tool_policy(path, **binding)
            for tool in TOOLS:
                self.assertTrue(policy.by_name[tool].is_read_route)
            other = OTHER_RELEASE
            uncompiled = "policy_uncompiled_platform_adapter"
            changes = (
                (HEALTH, {"argument_restrictions": [f"ha-mcp-{other}-platform-health-v1"]}, uncompiled),
                (HEALTH, {"argument_restrictions": [f"ha-mcp-{version}-platform-apps-v1"]}, uncompiled),
                (APP, {"argument_restrictions": [f"ha-mcp-{version}-platform-apps-v1", "extra"]}, uncompiled),
                (APP, {"exposed_name": "ha_get_app_raw"}, uncompiled),
                (INTEGRATION, {"classification": "automatic_read"}, uncompiled),
                ("ha_get_state", {"argument_restrictions": [f"ha-mcp-{version}-platform-integrations-v1"]},
                 uncompiled),
                # Dropping the token leaves a wrapper entry whose reviewed
                # descriptor binding no longer compiles.
                (INTEGRATION, {"argument_restrictions": []}, None),
            )
            with tempfile.TemporaryDirectory() as directory:
                candidate = Path(directory) / "policy.json"
                for name, change, code in changes:
                    with self.subTest(version=version, name=name, change=change):
                        mutated = deepcopy(value)
                        next(x for x in mutated["tools"] if x["upstream_name"] == name).update(change)
                        candidate.write_text(json.dumps(mutated))
                        with self.assertRaises(UpstreamToolPolicyError) as raised:
                            load_upstream_tool_policy(candidate, **binding)
                        if code is not None:
                            self.assertEqual(str(raised.exception), code)

    def test_registry_evidence_and_exact_catalogs(self):
        registry = load_reviewed_upstream_release_registry()
        validate_reviewed_release_evidence(repository_root=ROOT)
        for version in VERSIONS:
            with self.subTest(version=version):
                release = registry.by_version[version]
                reads = {e.exposed_name for e in release.policy.tools if e.is_read_route}
                # HAMCP-437: 9.2.0 classifies the retired ha_get_hacs_info
                # unsupported, so it is no read route at all.
                self.assertEqual(reads, EXACT_READS - {"ha_get_hacs_info"})  # HAMCP-652: the policy keeps the other retired reads as routes; the gateway withholds them
                self.assertEqual(release.policy.classification_counts["automatic_read"], EXACT_READ_COUNT)
                result = validate_reviewed_release_catalog(
                    release, observed_server_name="ha-mcp", observed_upstream_version=version,
                    observed_protocol_version="2025-03-26", tools=capture(version)["tools"])
                self.assertTrue(result.valid, result)


class CatalogMetadataTests(unittest.TestCase):
    def test_capability_rows_are_truthful_and_bound(self):
        rows = {row["tool"]: row for row in build_capability_catalog()["provider_matrix"]}
        # HAMCP-735 (R724-01): the retired ha_get_integration has no matrix row.
        self.assertNotIn(INTEGRATION, rows)
        # HAMCP-860: the ha_get_app row is the native read's.
        self.assertEqual(rows[APP]["selected_provider"], "engineering")
        self.assertEqual(rows[APP]["trust_mode"], "reviewed_native_read")
        # HAMCP-897: nor has the retired ha_get_system_health; get_system_health
        # is the native read. No row selects an ha-mcp platform read any more.
        self.assertNotIn(HEALTH, rows)
        self.assertEqual(rows["get_system_health"]["selected_provider"], "engineering")
        self.assertNotIn("upstream_platform_reads", {row["selected_provider"] for row in rows.values()})

    def test_core_routes_cover_every_new_read(self):
        # HAMCP-897: ha_get_system_health, the last one, is retired too.
        self.assertEqual(delegated_requirements(HEALTH), ())
        self.assertIn(HEALTH, RETIRED_DELEGATED_READS)
        # HAMCP-860: ha_get_app is retired in 2.21 and has no row; its former
        # row is a fixture on CoreRouteTests.
        self.assertEqual(delegated_requirements(APP), ())
        self.assertIn(APP, RETIRED_DELEGATED_READS)
        # HAMCP-730: ha_get_integration is retired in 2.17 and has no row; its
        # former row is a fixture on CoreRouteTests.
        self.assertEqual(delegated_requirements(INTEGRATION), ())
        self.assertIn(INTEGRATION, RETIRED_DELEGATED_READS)
        registry = load_reviewed_upstream_release_registry()
        for version in VERSIONS:
            reads = {e.upstream_name for e in registry.by_version[version].policy.tools if e.is_read_route}
            with self.subTest(version=version):
                # HAMCP-897: every reviewed read is retired and has no row.
                self.assertEqual(reads - RETIRED_DELEGATED_READS, set())
                self.assertEqual({read: delegated_requirements(read) for read in reads if delegated_requirements(read)}, {})

    def test_signed_core_registry_is_read_only_and_covers_supported_cores(self):
        registry = json.loads((ROOT / "upstream-trust/ha-core-release-registry.json").read_text())
        tip = registry["envelopes"][-1]
        self.assertEqual(tip["sequence"], 20)
        entries = {entry["version"]: entry for entry in tip["entries"]}
        self.assertEqual(sorted(entries), ["2026.10.0", "2026.10.1", "2026.10.3", "2026.11.0", "2026.11.3"])
        for version in ("2026.10.0", "2026.10.1", "2026.10.3", "2026.11.0", "2026.11.3"):
            with self.subTest(version=version):
                capabilities = {item["capability_id"] for item in entries[version]["capabilities"]}
                self.assertTrue({"core.basic_websocket_read", "core.basic_rest_read"} <= capabilities)
        revoked = {item["version"] for item in tip["revocations"]}
        self.assertEqual(revoked, {"2026.9.2", "2026.9.3", "2026.9.4"})
        self.assertFalse(revoked & set(entries))


from ha_mcp_engineering.ha_core_readmission.routes import RETIRED_DELEGATED_READS


if __name__ == "__main__":
    unittest.main()
