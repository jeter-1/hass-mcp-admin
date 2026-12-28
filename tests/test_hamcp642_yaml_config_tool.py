"""HAMCP-642 (release 2.16.0): the public native ``ha_config_get_yaml``.

The tool reads one dotted mapping-key path of the mounted ``configuration.yaml``
through the one native YAML reader. Each guard has a test:

- the argument boundary is closed and a refused value is never reflected;
- includes and packages are followed inside the mount, YAML 1.1 as Core loads;
- ``!secret`` / ``!env_var`` are named and never resolved, ``secrets.yaml`` is
  never opened, a configured secret value and credential-shaped text never leave;
- an include outside the mount is named, never read;
- an absent path is ``found: false``, a missing or unparsable file is a
  classified failure with the public ``yaml_*`` code, an unexpected error is a
  fixed failure that carries no exception text;
- the route is Engineering-native, no upstream is dispatched, and a changed
  routing policy refuses before any read;
- the audit record is the validated path only (never a refused value, never a
  path that holds a configured secret).

Every tree is a disposable synthetic directory; every secret is a placeholder.
"""

from __future__ import annotations

import ast
import asyncio
import builtins
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.providers import routing as provider_routing  # noqa: E402
from ha_mcp_engineering.providers.models import ProviderCapability  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402
from ha_mcp_engineering.tools import yaml_config  # noqa: E402
from ha_mcp_engineering.tools.registry import ENGINEERING_STATIC_TOOL_NAMES, get_registered_server  # noqa: E402

SECRET = "SYNTHETIC-NOT-A-REAL-SECRET-0201"
OUTSIDE = "SYNTHETIC-OUTSIDE-MOUNT-0202"
SCHEMA_SHA256 = "e3d20cd0ec0df9282c22518354dc2c8f422b4c3651784dec091e5d11a2ff104d"

CONFIGURATION = """\
homeassistant:
  name: Synthetic Home
  packages: !include_dir_named packages
recorder:
  db_url: !secret db_connection
  purge_keep_days: 5
  exclude:
    domains: [sun]
automation: !include automations.yaml
light:
  - platform: synthetic
    on: yes
dir: !include_dir_merge_list lists
"""


def call(files, arguments, *, links=None, known=(), patch_known=True):
    """Run the tool on a synthetic mount; return (decoded reply, opened paths, audit)."""

    opened: list[str] = []
    real_open = os.open
    with tempfile.TemporaryDirectory(prefix="hamcp642yt-") as tmp:
        mount = Path(tmp, "config")
        mount.mkdir()
        for rel, text in files.items():
            target = mount / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        for rel, destination in (links or {}).items():
            target = mount / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(destination.replace("{tmp}", tmp))

        def tracking(path_, *args, **kwargs):
            try:
                rel = os.path.relpath(os.fsdecode(path_), mount)
            except (TypeError, ValueError):
                rel = ".."
            if not rel.startswith(".."):
                opened.append(rel)
            return real_open(path_, *args, **kwargs)

        real_builtin_open = builtins.open

        def tracking_builtin(path_, *args, **kwargs):
            # open()/io.open() never reach os.open's patch; record them too.
            if isinstance(path_, (str, bytes, os.PathLike)):
                try:
                    rel = os.path.relpath(os.fsdecode(path_), mount)
                except (TypeError, ValueError):
                    rel = ".."
                if not rel.startswith(".."):
                    opened.append(rel)
            return real_builtin_open(path_, *args, **kwargs)

        telemetry, token = begin_request()
        try:
            with (
                mock.patch.object(config_files, "DEFAULT_BASES", ((os.fspath(mount), "mount_config"),)),
                mock.patch.object(yaml_config.SEARCH, "known_secrets", tuple(known)),
                mock.patch.object(os, "open", tracking),
                mock.patch.object(builtins, "open", tracking_builtin),
                mock.patch.object(io, "open", tracking_builtin),
            ):
                reply = asyncio.run(yaml_config.ha_config_get_yaml(arguments))
        finally:
            end_request(token)
    del telemetry
    return json.loads(reply), opened, yaml_config.audit_parameters(arguments, tuple(known))


class ArgumentBoundaryTests(unittest.TestCase):
    def assertRefused(self, arguments, code, category="invalid_request"):
        reply, opened, audit = call({"configuration.yaml": CONFIGURATION}, arguments)
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], code)
        self.assertEqual(reply["details"], {"failure_category": category})
        self.assertEqual(opened, [], "a refusal opens nothing")
        self.assertEqual(audit["validation"], "rejected")
        self.assertNotIn("yaml_path", audit)
        return reply

    def test_a_closed_set_of_keys_and_string_values(self):
        for arguments in (
            None, [], "recorder", {}, {"file": "configuration.yaml"},
            {"yaml_path": "recorder", "extra": "x"},
            {"yaml_path": 1}, {"yaml_path": ["recorder"]}, {"yaml_path": None},
            {"yaml_path": "recorder", "file": None},
            {"yaml_path": "recorder", "file": 3},
        ):
            with self.subTest(arguments=arguments):
                self.assertRefused(arguments, yaml_config.ARGUMENTS_INVALID)

    def test_only_configuration_yaml_is_a_file(self):
        for file in ("secrets.yaml", "../configuration.yaml", "/etc/passwd", "", "Configuration.yaml"):
            with self.subTest(file=file):
                self.assertRefused({"yaml_path": "recorder", "file": file}, yaml_config.FILE_NOT_ALLOWED)

    def test_the_path_shape_is_closed(self):
        too_deep = ".".join(["a"] * 9)
        for path in ("", ".recorder", "recorder.", "a..b", "a b", "a/b", "a[0]", "a.b\n", "-a", too_deep,
                     "a" * 65, "recorder\x00", "é"):
            with self.subTest(path=path):
                self.assertRefused({"yaml_path": path}, yaml_config.PATH_INVALID)

    def test_a_credential_shaped_segment_is_refused_not_read(self):
        for path in ("recorder.password", "x.api_key", "token", "a.b.secret", "mqtt.PASSWORD"):
            with self.subTest(path=path):
                self.assertRefused({"yaml_path": path}, yaml_config.PATH_SENSITIVE)

    def test_a_refused_value_is_never_reflected(self):
        marker = f"zz{SECRET}"
        for arguments in (
            {"yaml_path": marker + " bad"}, {"yaml_path": "a", "file": marker},
            {"yaml_path": "a", marker: "x"}, {"yaml_path": 3, "file": marker},
        ):
            with self.subTest(arguments=arguments):
                reply = self.assertRefused(arguments, reply_code(arguments))
                self.assertNotIn(SECRET, json.dumps(reply))


def reply_code(arguments):
    path, code = yaml_config.validate_arguments(arguments)
    assert path is None and code is not None, "expected a refusal"
    return code


class AuditTests(unittest.TestCase):
    def test_an_accepted_call_records_the_validated_path_only(self):
        self.assertEqual(
            yaml_config.audit_parameters({"yaml_path": "recorder", "file": "configuration.yaml"}),
            {"yaml_path": "recorder", "provider": "engineering", "fallback": "none"},
        )

    def test_a_path_holding_a_configured_secret_is_not_recorded(self):
        record = yaml_config.audit_parameters({"yaml_path": "a.zxqsyntheticvalue4471"},
                                              ("zxqsyntheticvalue4471",))
        self.assertIsNone(record["yaml_path"])
        self.assertNotIn("zxqsyntheticvalue4471", json.dumps(record))

    def test_a_refused_call_records_names_never_values(self):
        marker = f"zz{SECRET}"
        for arguments in ({"yaml_path": marker + " bad"}, {"yaml_path": "a", marker: "x"},
                          {"yaml_path": "password"}, "recorder", None):
            with self.subTest(arguments=arguments):
                record = yaml_config.audit_parameters(arguments, (SECRET,))
                self.assertEqual(record["validation"], "rejected")
                self.assertNotIn("yaml_path", record)
                self.assertNotIn(SECRET, json.dumps(record))

    def test_the_router_audits_the_tool_through_this_branch(self):
        source = (Path(yaml_config.__file__).parent.parent / "routing.py").read_text()
        self.assertIn('elif tool_name == "ha_config_get_yaml":', source)
        self.assertIn("native_yaml_audit(parameters, self._known_secrets)", source)


class ReadTests(unittest.TestCase):
    files = {
        "configuration.yaml": CONFIGURATION,
        "automations.yaml": "- alias: Synthetic\n  trigger: []\n",
        "packages/pkg_a.yaml": "recorder:\n  commit_interval: 3\nlight:\n  - platform: package\n",
        "lists/one.yaml": "- name: one\n",
        "secrets.yaml": f"db_connection: {SECRET}\n",
    }

    def test_a_present_path_returns_value_and_provenance(self):
        reply, opened, audit = call(self.files, {"yaml_path": "recorder"})
        self.assertTrue(reply["success"])
        data = reply["data"]
        self.assertEqual((data["file"], data["yaml_path"], data["source"], data["found"]),
                         ("configuration.yaml", "recorder", "mount", True))
        self.assertEqual(data["value"]["purge_keep_days"], 5)
        self.assertEqual(data["value"]["exclude"], {"domains": ["sun"]})
        # the package contribution is merged into the domain, as Core does
        self.assertEqual(data["value"]["commit_interval"], 3)
        self.assertEqual(data["packages_merged"], ["pkg_a"])
        self.assertTrue(data["includes_followed"])
        self.assertIn("packages/pkg_a.yaml", data["files_read"])
        self.assertEqual(reply["metadata"]["upstream_calls"], 0)
        self.assertEqual(reply["metadata"]["data_providers"], ["mounted_configuration"])
        self.assertEqual(reply["metadata"]["fallback"], "none")
        self.assertIn(yaml_config.BEST_EFFORT_WARNING, reply["warnings"])
        self.assertEqual(audit, {"yaml_path": "recorder", "provider": "engineering",
                                 "fallback": "none"})

    def test_a_package_merge_is_partial_only_off_core_rules(self):
        # HAMCP-749 (E2c): recorder merges by Core's own rule, light has none
        # in the reader.
        reply, _, _ = call(self.files, {"yaml_path": "recorder"})
        self.assertIn("package_merge_shape_inferred", reply["data"]["limitations"])
        self.assertEqual(reply["data"]["completeness"], "complete")
        self.assertEqual(reply["metadata"]["completeness"], "complete")
        reply, _, _ = call(self.files, {"yaml_path": "light"})
        self.assertEqual(reply["data"]["completeness"], "partial")
        self.assertEqual(reply["metadata"]["completeness"], "partial")
        reply, _, _ = call(self.files, {"yaml_path": "homeassistant.name"})
        self.assertEqual(reply["metadata"]["completeness"], "complete")

    def test_a_scalar_and_the_optional_file_argument(self):
        reply, _, _ = call(self.files, {"yaml_path": "homeassistant.name", "file": "configuration.yaml"})
        self.assertEqual(reply["data"]["value"], "Synthetic Home")
        self.assertTrue(reply["data"]["found"])

    def test_includes_are_followed_inside_the_mount(self):
        reply, opened, _ = call(self.files, {"yaml_path": "automation"})
        self.assertEqual(reply["data"]["value"], [{"alias": "Synthetic", "trigger": []}])
        self.assertIn("automations.yaml", reply["data"]["files_read"])
        reply, _, _ = call(self.files, {"yaml_path": "dir"})
        self.assertEqual(reply["data"]["value"], [{"name": "one"}])

    def test_an_absent_path_is_found_false_not_a_failure(self):
        reply, _, _ = call(self.files, {"yaml_path": "nothing_here"})
        self.assertTrue(reply["success"])
        self.assertEqual((reply["data"]["found"], reply["data"]["value"]), (False, None))

    def test_yaml_1_1_semantics_as_core_loads(self):
        reply, _, _ = call(self.files, {"yaml_path": "light"})
        entry = reply["data"]["value"][0]
        # ``on: yes`` is a boolean key and a boolean value in YAML 1.1
        self.assertEqual(entry.get("True"), True)
        self.assertNotIn("on", entry)

    def test_the_description_states_the_key_rendering(self):
        self.assertIn("YAML 1.1", yaml_config.DESCRIPTION)
        self.assertIn('"True"', yaml_config.DESCRIPTION)


class SecretTests(unittest.TestCase):
    files = {
        "configuration.yaml": CONFIGURATION + f"env: !env_var SYNTHETIC_ENV {SECRET}\n"
                              "creds:\n  password: hunter2-synthetic\n  api_key: abcdef012345\n"
                              f"  note: mentions {SECRET}\n  url: http://user:pass@host.invalid/x\n",
        "secrets.yaml": f"db_connection: {SECRET}\n",
    }

    def test_secret_is_named_never_resolved_and_secrets_yaml_never_opens(self):
        reply, opened, _ = call(self.files, {"yaml_path": "recorder.db_url"}, known=(SECRET,))
        self.assertEqual(reply["data"]["value"], {"secret_ref": "db_connection"})
        self.assertNotIn("secrets.yaml", opened)
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("secrets_yaml_not_opened", reply["data"]["not_read"])
        # the marker is the whole answer for a secret reference: nothing is hidden
        self.assertEqual(reply["data"]["completeness"], "complete")

    def test_env_var_is_named_and_its_default_never_returned(self):
        reply, _, _ = call(self.files, {"yaml_path": "env"}, known=(SECRET,))
        self.assertEqual(reply["data"]["value"], {"env_var_ref": "SYNTHETIC_ENV"})
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("env_var_not_resolved", reply["data"]["not_read"])

    def test_credential_keys_values_and_a_configured_secret_never_leave(self):
        reply, _, _ = call(self.files, {"yaml_path": "creds"}, known=(SECRET,))
        text = json.dumps(reply)
        for leaked in ("hunter2-synthetic", "abcdef012345", SECRET, "user:pass"):
            self.assertNotIn(leaked, text)
        self.assertGreaterEqual(reply["data"]["redaction"]["redacted_field_count"], 3)
        self.assertTrue(reply["data"]["redaction"]["categories"])

    def test_a_configured_secret_under_a_neutral_key_is_redacted_only_when_configured(self):
        plain = "zxq-synthetic-value-4471"
        files = {"configuration.yaml": f"neutral:\n  label: {plain}\n"}
        reply, _, _ = call(files, {"yaml_path": "neutral"}, known=(plain,))
        self.assertNotIn(plain, json.dumps(reply))
        self.assertGreaterEqual(reply["data"]["redaction"]["redacted_field_count"], 1)
        # the control: the same text is not recognized when no secret is configured
        reply, _, _ = call(files, {"yaml_path": "neutral"}, known=())
        self.assertEqual(reply["data"]["value"], {"label": plain})

    def test_a_configured_secret_in_a_file_or_package_name_is_redacted(self):
        # The reader lists file and package names unredacted; the envelope
        # seal with the configured secrets is what cleans them (HAMCP-681
        # mutant M48). A package name is a slug.
        plain = "zxq_synthetic_value_4471"
        files = {
            "configuration.yaml": (f"recorder: !include {plain}.yaml\n"
                                   "homeassistant:\n  packages: !include_dir_named packages\n"),
            f"{plain}.yaml": "purge_keep_days: 5\n",
            f"packages/{plain}.yaml": "recorder:\n  commit_interval: 3\n",
        }
        reply, _, _ = call(files, {"yaml_path": "recorder"}, known=(plain,))
        self.assertEqual(reply["data"]["value"], {"purge_keep_days": 5, "commit_interval": 3})
        self.assertNotIn(plain, json.dumps(reply))
        # the control: unconfigured, both names are listed as read
        reply, _, _ = call(files, {"yaml_path": "recorder"}, known=())
        self.assertIn(f"{plain}.yaml", reply["data"]["files_read"])
        self.assertEqual(reply["data"]["packages_merged"], [plain])

    def test_the_parent_read_never_exposes_a_secret_under_a_credential_key(self):
        reply, _, _ = call(self.files, {"yaml_path": "creds"})
        self.assertNotIn("hunter2-synthetic", json.dumps(reply))

    def test_a_failed_seal_returns_a_fixed_failure_without_the_value(self):
        with mock.patch.object(config_files, "native_yaml_envelope",
                               side_effect=config_files.NativeEnvelopeFailed("seal " + SECRET)):
            reply, _, _ = call(self.files, {"yaml_path": "recorder"})
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], yaml_config.READ_FAILED)
        self.assertTrue(reply["retryable"])
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertNotIn("purge_keep_days", json.dumps(reply))


class MountBoundaryTests(unittest.TestCase):
    def test_an_include_outside_the_mount_is_named_not_read(self):
        files = {"configuration.yaml": "outer: !include ../outside.yaml\nok: 1\n"}
        with tempfile.TemporaryDirectory(prefix="hamcp642yt-") as tmp:
            Path(tmp, "outside.yaml").write_text(OUTSIDE + "\n")
            reply, opened, _ = call(files, {"yaml_path": "outer"}, links={"link.yaml": f"{tmp}/outside.yaml"})
        self.assertNotIn(OUTSIDE, json.dumps(reply))
        self.assertTrue(reply["success"])
        self.assertIn("outside_mount", reply["data"]["not_read"])
        self.assertEqual(reply["data"]["completeness"], "partial")

    def test_a_symlinked_include_to_an_outside_file_is_not_read(self):
        with tempfile.TemporaryDirectory(prefix="hamcp642yt-") as tmp:
            Path(tmp, "outside.yaml").write_text(f"leak: {OUTSIDE}\n")
            reply, _, _ = call({"configuration.yaml": "inc: !include link.yaml\n"}, {"yaml_path": "inc"},
                               links={"link.yaml": f"{tmp}/outside.yaml"})
        self.assertNotIn(OUTSIDE, json.dumps(reply))
        self.assertTrue(reply["success"])
        self.assertTrue(reply["data"]["not_read"])

    def test_an_include_cycle_ends_with_a_disclosure_not_a_hang(self):
        files = {"configuration.yaml": "a: !include a.yaml\n", "a.yaml": "b: !include configuration.yaml\n"}
        reply, _, _ = call(files, {"yaml_path": "a"})
        # either a disclosed partial read or a classified parse failure; never a hang or a leak
        self.assertIn(reply["success"], (True, False))
        if not reply["success"]:
            self.assertIn(reply["error_code"], (yaml_config.PARSE_ERROR, yaml_config.READ_FAILED))


class FailureTests(unittest.TestCase):
    def test_a_missing_configuration_is_resource_not_found(self):
        reply, _, _ = call({}, {"yaml_path": "recorder"})
        self.assertEqual(reply["error_code"], yaml_config.FILE_NOT_FOUND)
        self.assertEqual(reply["details"], {"failure_category": "resource_not_found"})
        self.assertFalse(reply["retryable"])

    def test_an_unparsable_configuration_is_a_parse_failure_without_its_text(self):
        reply, _, _ = call({"configuration.yaml": f"a: [1,\n  {SECRET}: {{\n"}, {"yaml_path": "a"})
        self.assertEqual(reply["error_code"], yaml_config.PARSE_ERROR)
        self.assertEqual(reply["details"], {"failure_category": "source_failed"})
        self.assertNotIn(SECRET, json.dumps(reply))

    def test_an_unknown_tag_is_a_parse_failure_without_its_text(self):
        for node in (f"!HAMCP319_{SECRET} value", f"!synthetic {SECRET}",
                     f"!!python/object/apply:os.getenv [{SECRET}]", f"!<tag:example.invalid,2026:{SECRET}> v"):
            with self.subTest(node=node.split()[0][:12]):
                reply, _, _ = call({"configuration.yaml": f"a:\n  b: {node}\nc: 1\n"}, {"yaml_path": "c"})
                self.assertEqual(reply["error_code"], yaml_config.PARSE_ERROR)
                self.assertEqual(reply["details"], {"failure_category": "source_failed"})
                self.assertNotIn(SECRET, json.dumps(reply))

    def test_an_unexpected_error_is_a_fixed_retryable_failure(self):
        with mock.patch.object(config_files, "read_yaml_path", side_effect=RuntimeError("boom " + SECRET)):
            reply, _, _ = call({"configuration.yaml": CONFIGURATION}, {"yaml_path": "recorder"})
        self.assertEqual(reply["error_code"], yaml_config.READ_FAILED)
        self.assertTrue(reply["retryable"])
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertNotIn("boom", json.dumps(reply))

    def test_no_failure_names_an_upstream(self):
        for code, (_category, message) in yaml_config.FAILURES.items():
            with self.subTest(code=code):
                self.assertNotIn("upstream", message.lower())
                self.assertNotIn("ha-mcp", message.lower())

    def test_every_failure_code_is_the_public_contract(self):
        self.assertEqual(set(yaml_config.FAILURES), {
            "yaml_read_arguments_invalid", "yaml_file_not_allowed", "yaml_path_invalid",
            "yaml_path_sensitive", "yaml_file_not_found", "yaml_parse_error", "yaml_read_failed",
        })

    def test_an_oversize_value_is_disclosed_partial_not_complete(self):
        big = "big:\n" + "".join(f"  k{i}: {'v' * 40}\n" for i in range(3000))
        reply, _, _ = call({"configuration.yaml": big}, {"yaml_path": "big"})
        self.assertTrue(reply["success"])
        self.assertEqual(reply["metadata"]["completeness"], "partial")
        self.assertIn(yaml_config.OVERSIZE_WARNING, reply["warnings"])
        self.assertTrue(reply["response_completeness"]["truncated"])
        # a deeper path inside the same file is complete
        reply, _, _ = call({"configuration.yaml": big}, {"yaml_path": "big.k1"})
        self.assertEqual(reply["data"]["value"], "v" * 40)
        self.assertEqual(reply["metadata"]["completeness"], "complete")


class PolicyAndRouteTests(unittest.TestCase):
    def test_the_route_is_native_with_no_fallback(self):
        self.assertTrue(yaml_config.yaml_config_policy_allows_read())
        decision = provider_routing.routing_for_tool("ha_config_get_yaml")
        self.assertEqual(decision.preferred_provider, "engineering")
        self.assertEqual(decision.fallback_providers, ())
        policy = provider_routing.ANALYTICAL_PROVIDER_POLICIES["ha_config_get_yaml"]
        self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"], policy["fallback_policy"]),
                         ("yaml_config_read_v1", "read", "none", "none"))

    def test_each_policy_condition_is_checked(self):
        real = provider_routing.routing_for_tool("ha_config_get_yaml")
        from dataclasses import replace

        for change in (
            {"preferred_provider": "ha_mcp_delegated"},
            {"fallback_providers": ("ha_mcp_delegated",)},
            {"explicit_direct_fallback_allowed": True},
            {"route": provider_routing.CapabilityRoute.UPSTREAM_DASHBOARD},
            {"capability": ProviderCapability.DASHBOARD_INVENTORY},
        ):
            with self.subTest(change=change):
                with mock.patch.object(provider_routing, "routing_for_tool", return_value=replace(real, **change)):
                    self.assertFalse(yaml_config.yaml_config_policy_allows_read())

    def test_a_changed_policy_refuses_before_any_read(self):
        for patch in (
            mock.patch.object(provider_routing, "TOOL_CAPABILITY_POLICY", {}),
            mock.patch.object(yaml_config, "yaml_config_policy_allows_read", return_value=False),
        ):
            with self.subTest(patch=str(patch)), patch:
                reply, opened, _ = call({"configuration.yaml": CONFIGURATION}, {"yaml_path": "recorder"})
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], "provider_prohibited")
                self.assertEqual(opened, [])

    def test_the_tool_module_reaches_no_upstream_or_home_assistant_client(self):
        tree = ast.parse(Path(yaml_config.__file__).read_text())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imported.add(("." * node.level) + (node.module or ""))
                imported.update(("." * node.level) + (node.module or "") + "." + a.name for a in node.names)
            elif isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
        for name in imported:
            with self.subTest(name=name):
                for forbidden in ("clients", "upstream", "gateway", "websocket", "ha_client"):
                    self.assertNotIn(forbidden, name)
        source = Path(yaml_config.__file__).read_text()
        for forbidden in ("upstream_read_gateway", "upstream_yaml_reader", "call_tool", "rest_path"):
            self.assertNotIn(forbidden, source.replace("upstream_calls", ""))


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_tool_is_registered_with_the_reviewed_schema(self):
        self.assertIn("ha_config_get_yaml", ENGINEERING_STATIC_TOOL_NAMES)
        tools = {tool.name: tool for tool in await get_registered_server().list_tools()}
        tool = tools["ha_config_get_yaml"]
        schema = tool.inputSchema
        self.assertEqual(schema, yaml_config.PUBLIC_SCHEMA)
        digest = hashlib.sha256(json.dumps(schema, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(digest, SCHEMA_SHA256)
        self.assertEqual(tool.annotations.readOnlyHint, True)
        self.assertEqual(tool.annotations.destructiveHint, False)
        self.assertEqual(tool.annotations.idempotentHint, True)
        self.assertEqual(tool.annotations.openWorldHint, False)
        self.assertEqual(tool.description, yaml_config.DESCRIPTION)

    async def test_the_registered_tool_runs_on_raw_arguments(self):
        tool = get_registered_server()._tool_manager.get_tool("ha_config_get_yaml")
        rendered = await tool.run({"yaml_path": "a b"})
        self.assertEqual(json.loads(rendered)["error_code"], yaml_config.PATH_INVALID)
        rendered = await tool.run({"yaml_path": "x", "unknown": 1})
        self.assertEqual(json.loads(rendered)["error_code"], yaml_config.ARGUMENTS_INVALID)

    def test_the_capability_catalog_names_the_native_route(self):
        from ha_mcp_engineering import capabilities

        entry = capabilities.capability_for_tool("ha_config_get_yaml")
        self.assertEqual((entry["status"], entry["routing"], entry["provider"], entry["policy"]),
                         ("beta_native", "engineering_native", "engineering", "yaml_config_read_v1"))
        [row] = [r for r in capabilities.CAPABILITY_PROVIDER_MATRIX if r["tool"] == "ha_config_get_yaml"]
        self.assertEqual(row["selected_provider"], "engineering")
        self.assertEqual(row["fallback_policy"], "none")
        self.assertNotIn("ha_mcp_delegated", json.dumps(row))


if __name__ == "__main__":
    unittest.main()
