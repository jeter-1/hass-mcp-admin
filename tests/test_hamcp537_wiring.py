"""HAMCP-537 PR 2: the configuration files read wired into native ``ha_search``.

Design revision 3 sections 4.2, 5, 6.1, 6.4 and 9.1 to 9.2; decisions D-5,
D-7, D-8 and B5. The engine-level body tests are in
``test_hamcp481_native_search_engine`` (``NativeBodyTests``) and the reader's
own tests in ``test_hamcp537_config_files``; these run through the registered
tool, the production ``SearchRuntime`` and the pinned declarations.

Every value is synthetic.
"""

from __future__ import annotations

import builtins
import contextlib
import functools
import io
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import MappingProxyType
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests import test_hamcp481_native_search_engine as w3  # noqa: E402
from tests import test_hamcp501_search_subcall_readers as w4  # noqa: E402
from tests.config_files_fixtures import ConfigTree, dump, failed_reader  # noqa: E402
from tests.test_hamcp481_native_search_engine import reasons_of  # noqa: E402
from tests.test_hamcp476_automation_run_counts import (  # noqa: E402
    ACCESS_SECRET, HA_TOKEN, settings as gateway_settings)
from tests.test_hamcp501_native_search_cutover import NativeBase  # noqa: E402
from ha_mcp_engineering.configuration import parse_upstream_dashboard_endpoint  # noqa: E402
from ha_mcp_engineering.ha_core_readmission import routes  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.providers import upstream_read_gateway as gw  # noqa: E402
from ha_mcp_engineering.search import config_files, reply as reply_module, subcalls  # noqa: E402
from ha_mcp_engineering.search import core_contracts as c  # noqa: E402
from ha_mcp_engineering.tools import search as search_module  # noqa: E402
from tests.support.retired_2_21 import lift_last_retirements_for_module


def setUpModule():
    # These tests cover the gateway class, which stays until HAMCP-652 deletes it.
    lift_last_retirements_for_module()

# Design section 6.4: the closed keys of the audit summary.
AUDIT_KEYS = {"outcome", "basis", "files_read", "bytes_read", "skipped", "duration_ms", "items",
              "items_not_read", "mapped", "cause"}
CORE_SEARCH_REQUIREMENTS = ("core.basic_rest_read", "core.basic_websocket_read",
                            "core.non_device_registry_read", "core.direct_device_registry_read")
ENDPOINT = "https://synthetic-upstream.invalid/synthetic-endpoint-path-537/mcp"


class DeclarationTests(unittest.TestCase):
    """Q2 and D-8: the mounted source is declared, closed and exact; no Core
    requirement, Core-independence entry, lease or route changes."""

    def test_the_mounted_source_declaration_equals_the_reader_constants(self):
        source = c.CONFIG_FILES
        self.assertEqual(source.name, "config_files")
        self.assertEqual(source.bases, config_files.DEFAULT_BASES)
        self.assertEqual(source.entry_file, config_files.ROOT_FILE)
        self.assertEqual(source.roles, ("automation", "script", "package", "blueprint"))
        self.assertIsInstance(source.bounds, MappingProxyType)
        self.assertEqual(dict(source.bounds), {
            "file_bytes": config_files.MAX_FILE_BYTES, "search_bytes": config_files.MAX_SEARCH_BYTES,
            "files": config_files.MAX_FILES, "include_depth": config_files.MAX_INCLUDE_DEPTH,
            "item_nodes": config_files.MAX_ITEM_NODES, "search_nodes": config_files.MAX_SEARCH_NODES,
            "items": config_files.MAX_ITEMS, "deadline_seconds": config_files.DEADLINE_SECONDS})
        # The production reader takes these bases: its default, unbound.
        self.assertEqual(config_files.read_bodies.__kwdefaults__["bases"], source.bases)

    def test_the_mounted_source_table_is_closed_and_read_only(self):
        self.assertIsInstance(routes.STATIC_TOOL_MOUNTED_SOURCES, MappingProxyType)
        self.assertEqual(dict(routes.STATIC_TOOL_MOUNTED_SOURCES), {"ha_search": (c.CONFIG_FILES.name,),
                                                                 "list_helpers": (c.CONFIG_FILES.name,),
                                                                 "get_scene_config": (c.CONFIG_FILES.name,),
                                                                 "list_config_entries": (c.CONFIG_FILES.name,)})
        with self.assertRaises(TypeError):
            routes.STATIC_TOOL_MOUNTED_SOURCES["get_entity"] = ("config_files",)  # type: ignore[index]

    def test_core_requirements_independence_and_routing_are_unchanged(self):
        self.assertEqual(routes.STATIC_TOOL_CORE_REQUIREMENTS["ha_search"], CORE_SEARCH_REQUIREMENTS)
        self.assertEqual(routes.DELEGATED_CORE_REQUIREMENTS["ha_search"], ("core.delegated_device_effective_area",))
        self.assertEqual(routes.delegated_requirements("ha_search"), ("core.delegated_device_effective_area",))
        self.assertNotIn("ha_search", routes.CORE_INDEPENDENT_STATIC_TOOLS)
        # A body search takes the same Core requirements as any other search:
        # the files are no Core read.
        for types in (None, ["automation"], ["script"], ["automation", "script"], ["scene"], ["helper"]):
            with self.subTest(types=types):
                arguments = {"query": "synthetic"} | ({"search_types": types} if types else {})
                self.assertEqual(routes.static_tool_requirements("ha_search", arguments),
                                 tuple(sorted(CORE_SEARCH_REQUIREMENTS)))
        decision = routing.routing_for_tool("ha_search")
        self.assertEqual((decision.capability, decision.route, decision.preferred_provider,
                          decision.fallback_providers, decision.explicit_direct_fallback_allowed),
                         (routing.ProviderCapability.NATIVE_SEARCH, routing.CapabilityRoute.ENGINEERING_NATIVE,
                          "engineering", (), False))

    def test_the_provider_names_and_disclosure_value_are_closed(self):
        # B5: one closed provider name; D-5: one disclosure value. HAMCP-700:
        # no upstream_read_gateway; the reply names only what its call reached.
        self.assertEqual(search_module.DATA_PROVIDERS,
                         ("direct_ha_api", "mounted_configuration"))
        self.assertEqual(search_module.CONFIG_BODIES, "files_as_saved")
        # Q24 a: the catalog row names the same closed providers as the reply.
        from ha_mcp_engineering.capabilities import BETA_NATIVE_CAPABILITIES
        entry = next(item for item in BETA_NATIVE_CAPABILITIES if item["tool"] == "ha_search")
        self.assertEqual((entry["data_providers"], entry["fallback"]),
                         (list(search_module.DATA_PROVIDERS), "none"))
        self.assertNotIn(search_module.CONFIG_BODIES, reply_module.WARNING_CODES.values())
        self.assertIn("read from the configuration files as saved", search_module.DESCRIPTION)
        self.assertIn("!secret or !env_var", search_module.DESCRIPTION)

    def test_the_sub_call_readers_are_helper_only(self):
        # D-7: no automation, script or scene sub-call remains to fall back to.
        self.assertEqual(subcalls.SUBCALL_TYPES, ("helper",))
        self.assertEqual(dict(subcalls.BUCKETS), {"helper": "helpers"})
        self.assertEqual(dict(gw.SEARCH_SUBCALL_BUCKETS), {"helper": "helpers"})


class RuntimeSecretsTests(unittest.TestCase):
    """Design section 4.2: the files read withholds the gateway's whole
    redaction set, bound by the production runtime."""

    def runtime(self, **values):
        runtime = search_module.SearchRuntime()
        runtime.configure(gateway_settings(**values), session_factory=lambda reads: None)
        return runtime

    def test_the_known_secrets_are_the_gateway_redaction_set(self):
        endpoint = parse_upstream_dashboard_endpoint(ENDPOINT)
        runtime = self.runtime(upstream_dashboard_mcp_url=ENDPOINT)
        self.assertEqual(runtime.known_secrets,
                         tuple(dict.fromkeys((ACCESS_SECRET, HA_TOKEN, *endpoint.secret_values))))
        self.assertIn("synthetic-endpoint-path-537", runtime.known_secrets)
        self.assertEqual(self.runtime().known_secrets, (ACCESS_SECRET, HA_TOKEN))

    def test_the_reader_binds_the_secrets_and_the_default_bases(self):
        runtime = self.runtime(upstream_dashboard_mcp_url=ENDPOINT)
        reader = runtime.config_reader()
        self.assertIsInstance(reader, functools.partial)
        self.assertIs(reader.func, config_files.read_bodies)
        self.assertEqual((reader.args, reader.keywords), ((), {"known_secrets": runtime.known_secrets}))

    def test_a_value_equal_to_an_endpoint_secret_is_withheld(self):
        runtime = self.runtime(upstream_dashboard_mcp_url=ENDPOINT)
        tree = ConfigTree.of([{"id": "1700000000001", "alias": "Morning routine",
                               "actions": [{"action": "notify.notify",
                                            "data": {"message": "synthetic-endpoint-path-537"}}]}])
        (body,) = tree.read(runtime.known_secrets).automations
        self.assertNotIn("synthetic-endpoint-path-537", json.dumps(body.corpus))
        (body,) = tree.read(self.runtime().known_secrets).automations
        self.assertIn("synthetic-endpoint-path-537", json.dumps(body.corpus))


class ToolBase(NativeBase):
    """The registered tool; ``self.files`` replaces the configuration reader."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.files = None
        self.telemetry.audit_context.pop("config_files", None)

    def tool_config_reader(self):
        if self.files is not None:
            return self.files
        return super().tool_config_reader()

    async def searched(self, **arguments):
        self.telemetry.audit_context.pop("config_files", None)
        data = await self.ok(**arguments)
        return data, self.metadata, self.telemetry.audit_context.get("config_files")


class DisclosureTests(ToolBase):
    """D-5 and design section 6.4, through the registered tool."""

    def check_not_a_warning_or_reason(self, data, metadata):
        self.assertNotIn(search_module.CONFIG_BODIES, metadata["warning_codes"])
        self.assertNotIn(search_module.CONFIG_BODIES, json.dumps(data.get("partial_reasons", [])))
        self.assertNotIn(search_module.CONFIG_BODIES, json.dumps(data.get("warnings", [])))

    async def test_present_when_an_automation_or_script_body_was_searched(self):
        for types in (["automation"], ["script"], ["automation", "script", "scene"], None):
            with self.subTest(types=types):
                arguments = {"query": "routine"} | ({"search_types": types} if types else {})
                data, metadata, audit = await self.searched(**arguments)
                self.assertEqual(metadata["config_bodies"], "files_as_saved")
                self.check_not_a_warning_or_reason(data, metadata)
                self.assertEqual(audit["outcome"], "read")
        # The reply is not partial because of it.
        data, metadata, _ = await self.searched(query="routine", search_types=["automation"])
        self.assertEqual((data["partial"], data["partial_reasons"]), (False, []))

    async def test_present_with_some_name_only_rows(self):
        porch = w3.BODIES["automation.porch_lights"]
        self.files = ConfigTree.of([w3.BODIES["automation.morning"], porch, {**porch, "alias": "Copy"}]).reader()
        data, metadata, audit = await self.searched(query="porch", search_types=["automation"])
        self.assertEqual(reasons_of(data), {("not_searched", "automation", "body_not_read"): 1})
        self.assertEqual(metadata["config_bodies"], "files_as_saved")
        self.assertIn("config_files_differ", metadata["warning_codes"])
        self.check_not_a_warning_or_reason(data, metadata)
        self.assertEqual(audit["mapped"], {"automation": 1})

    async def test_absent_when_no_body_type_is_searched(self):
        w4.native_dashboards(self.values)
        for arguments in ({"search_types": ["scene"]}, {"search_types": ["helper"]},
                          {"search_types": ["dashboard"]}, {"domain_filter": "light"}):
            with self.subTest(arguments=arguments):
                data, metadata, audit = await self.searched(query="kitchen", **arguments)
                self.assertNotIn("config_bodies", metadata)
                self.assertIsNone(audit)
                self.check_not_a_warning_or_reason(data, metadata)

    async def test_absent_when_the_source_failed(self):
        for files, outcome, cause in ((failed_reader(), "source_failed", "mount_unavailable"),
                                      (failed_reader("deadline"), "source_failed", "deadline"),
                                      (lambda: None, "source_failed", "internal")):
            with self.subTest(cause=cause):
                self.files = files
                data, metadata, audit = await self.searched(query="routine", search_types=["automation", "script"])
                self.assertNotIn("config_bodies", metadata)
                self.assertEqual(reasons_of(data), {
                    ("not_searched", "automation", "body_source_failed"): None,
                    ("not_searched", "script", "body_source_failed"): None})
                self.assertEqual((audit["outcome"], audit.get("cause")), (outcome, cause))
                self.assertLessEqual(set(audit), AUDIT_KEYS)

    async def test_the_audit_summary_is_closed_counts_and_causes(self):
        tree = ConfigTree.of([w3.BODIES["automation.morning"], w3.BODIES["automation.porch_lights"]],
                             {"wake": w3.BODIES["script.wake"]})
        tree.files["configuration.yaml"] += "automation gone: !include missing_file_537.yaml\n"
        self.files = tree.reader()
        _, _, audit = await self.searched(query="routine", search_types=["automation", "script"])
        self.assertLessEqual(set(audit), AUDIT_KEYS)
        self.assertEqual({key: audit[key] for key in ("outcome", "basis", "files_read", "skipped", "items",
                                                       "items_not_read", "mapped")},
                         {"outcome": "read", "basis": "mount_config", "files_read": 3, "skipped": {"missing": 1},
                          "items": 3, "items_not_read": 0, "mapped": {"automation": 2, "script": 1}})
        self.assertIsInstance(audit["bytes_read"], int)
        self.assertIsInstance(audit["duration_ms"], int)
        self.assertLessEqual(set(audit["skipped"]), set(config_files.FILE_CAUSES))
        # No path, file name, alias, key or content.
        shown = json.dumps(audit)
        for text in ("missing_file_537", "automations.yaml", "configuration", "Morning", "wake", "light.",
                     tempfile.gettempdir()):
            self.assertNotIn(text, shown)


class HelperParityTests(ToolBase):
    """L-3: the files read never changes a helper row or a helper code."""

    async def test_a_failed_files_read_leaves_the_helpers_unchanged(self):
        self.serve("helper", w4.pages_of("helper", [w4.flow(index) for index in range(3)]))
        arguments = {"query": "kitchen", "search_types": ["automation", "script", "helper"]}
        read = await self.ok(**arguments)
        self.files = failed_reader()
        failed = await self.ok(**arguments)
        self.assertEqual(failed["helpers"], read["helpers"])
        self.assertEqual({key: count for key, count in reasons_of(failed).items() if key[1] == "helper"},
                         {key: count for key, count in reasons_of(read).items() if key[1] == "helper"})
        self.assertEqual({key[1] for key in reasons_of(failed)} - {"helper"}, {"automation", "script"})


class Tripwire:
    """A replacement for ``os.environ``: an access from a thread running the
    configuration reader is recorded and fails; other threads (the event
    loop's own reads) pass through to the real environment."""

    def __init__(self, accesses, real, threads):
        self.accesses = accesses
        self.real = real
        self.threads = threads

    def __getattr__(self, name):
        if threading.get_ident() not in self.threads:
            return getattr(self.real, name)
        self.accesses.append(name)
        raise AssertionError("the process environment was read")

    def getenv(self, key, default=None):
        if threading.get_ident() not in self.threads:
            return self.real.get(key, default)
        return self.__getattr__("getenv")

    def __getitem__(self, key):
        return self.__getattr__("__getitem__")(key)

    def __contains__(self, key):
        return self.__getattr__("__contains__")(key)

    def __iter__(self):
        return self.__getattr__("__iter__")()

    def __len__(self):
        return self.__getattr__("__len__")()


def canary_tree(variant: dict[str, str]) -> dict[str, object]:
    """A tree with ``secrets.yaml`` in every directory, an ``extra.yaml``
    symlink to it both included and walked, and files skipped under several
    closed causes (design section 9.2). Only the secrets files vary."""

    automations = [
        {**w3.BODIES["automation.morning"],
         "actions": [{"action": "notify.notify",
                      "data": {"message": "!secret synthetic_canary_note", "title": "!env_var SYNTHETIC_CANARY_TITLE",
                               "count": "!secret synthetic_canary_count", "flag": True, "level": 0.5}}]},
        w3.BODIES["automation.porch_lights"],
    ]
    text = dump(automations)
    for tag in ("!secret synthetic_canary_note", "!secret synthetic_canary_count",
                "!env_var SYNTHETIC_CANARY_TITLE"):
        text = text.replace(f"'{tag}'", tag)
    secrets = "".join(f"{name}: '{value}'\n" for name, value in (
        ("synthetic_canary_note", variant["root"]), ("synthetic_canary_count", variant["root_digits"])))
    nested = "".join(f"{name}: '{value}'\n" for name, value in (
        ("synthetic_canary_note", variant["nested"]), ("synthetic_canary_count", variant["nested_digits"])))
    return {
        "configuration.yaml": (
            "homeassistant:\n  packages: !include_dir_named packages\n"
            "automation: !include automations.yaml\n"
            "automation walked: !include_dir_merge_list walked\n"
            "automation explicit: !include extra.yaml\n"
            "automation hidden: !include secrets.yaml\n"
            "automation gone: !include missing_file_537.yaml\n"
            "automation text: !include notes.txt\n"
            "script: !include scripts.yaml\n"),
        "automations.yaml": text,
        "scripts.yaml": dump({"wake": w3.BODIES["script.wake"]}),
        "secrets.yaml": secrets,
        "extra.yaml": os.path.join(".", "secrets.yaml"),
        "notes.txt": "- alias: Not a yaml file\n",
        "walked/secrets.yaml": nested,
        "walked/extra.yaml": os.path.join("..", "secrets.yaml"),
        "walked/items.yaml": "[]\n",
        "packages/secrets.yaml": nested,
        "packages/broken.yaml": "automation: [unclosed\n",
        "packages/empty.yaml": "{}\n",
    }


SYMLINKS = frozenset({"extra.yaml", "walked/extra.yaml"})


def write_tree(base: str, files: dict[str, object]) -> None:
    for rel, content in files.items():
        path = Path(base, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        if rel in SYMLINKS:
            os.symlink(str(content), path)
        else:
            path.write_text(str(content))


class MountedTreeBase(ToolBase):
    """The production ``SearchRuntime.config_reader`` over a tree written
    once, outside the read; the reader's default bases point at it."""

    VARIANT: dict[str, str] = {}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mount = tempfile.mkdtemp(prefix="hamcp537-mount-")
        self.addCleanup(self.remove_mount)
        write_tree(self.mount, canary_tree(self.VARIANT or CANARIES[0]))
        bases = patch.dict(config_files.read_bodies.__kwdefaults__,
                           {"bases": ((self.mount, "mount_config"),)})
        bases.start()
        self.addCleanup(bases.stop)

    def remove_mount(self):
        import shutil

        shutil.rmtree(self.mount, ignore_errors=True)

    def tool_config_reader(self):
        # The production method: ``functools.partial(read_bodies, known_secrets=...)``.
        reader = search_module.SearchRuntime.config_reader(search_module.SEARCH)
        threads = getattr(self, "reader_threads", None)
        if threads is None:
            return reader

        def marked():
            threads.add(threading.get_ident())
            try:
                return reader()
            finally:
                threads.discard(threading.get_ident())
        return marked

    def rewrite_secrets(self, variant):
        for rel in ("secrets.yaml", "walked/secrets.yaml", "packages/secrets.yaml"):
            Path(self.mount, rel).unlink()
        files = canary_tree(variant)
        for rel in ("secrets.yaml", "walked/secrets.yaml", "packages/secrets.yaml"):
            Path(self.mount, rel).write_text(str(files[rel]))


# Two variants of every secret source: (i) the secrets files, root and
# nested; (ii) the Core-side environment; (iii) Engineering's own secrets.
# Each value is at least 12 characters, each digit-only value 12 digits.
CANARIES = (
    {"root": "CanaryRootAlphaQ7x", "nested": "CanaryNestedAlphaK2w", "root_digits": "481736295017",
     "nested_digits": "592847163058", "env": "CanaryEnvAlphaR4m", "env_digits": "736401958273",
     "known": "CanaryKnownAlphaZ9p", "known_digits": "305918274660"},
    {"root": "CanaryRootBravoH3v", "nested": "CanaryNestedBravoT8n", "root_digits": "627193845028",
     "nested_digits": "849120375661", "env": "CanaryEnvBravoW5c", "env_digits": "918374620539",
     "known": "CanaryKnownBravoJ6d", "known_digits": "460281937744"},
)
ALL_CANARIES = tuple(value for variant in CANARIES for value in variant.values())
# Loggers whose records carry wall-clock timing only (the event loop's
# slow-callback warning): excluded from the equality, not from the scan.
TIMING_LOGGERS = frozenset({"asyncio"})


def untimed(value):
    """The reply without its wall-clock durations (``*_ms`` keys)."""
    if isinstance(value, dict):
        return {key: untimed(item) for key, item in value.items() if not key.endswith("_ms")}
    if isinstance(value, list):
        return [untimed(item) for item in value]
    return value


class SafetyTests(MountedTreeBase):
    """Design section 9.2: the open and environment hooks, and the
    non-interference canary, over full searches through the tool."""

    QUERIES_FIXED = ("synthetic_canary_note", "synthetic_canary_count", "SYNTHETIC_CANARY_TITLE", "secret",
                     "!secret", "true", "false", "inf", "nan", "0.5", "routine", "light.kitchen", "Canary")
    MODES = ({}, {"search_types": ["automation", "script"], "exact_match": False})

    def queries(self):
        # A query equal to one of Engineering's own secrets is redacted from
        # the reply's query echo by the existing sanitizer, per variant by
        # design; its substrings still run.
        found = list(self.QUERIES_FIXED)
        for variant in CANARIES:
            for key, value in variant.items():
                found += [value[:8], value[-6:]] + ([] if key.startswith("known") else [value])
        return list(dict.fromkeys(found))

    async def test_no_secrets_file_or_outside_path_is_opened_and_the_environment_is_never_read(self):
        opened: list = []
        accesses: list = []
        self.reader_threads = threads = set()
        real = {"os.open": os.open, "open": builtins.open, "io.open": io.open, "scandir": os.scandir}

        def recorder(name):
            def record(path, *args, **kwargs):
                if threading.get_ident() in threads:
                    opened.append((name, path))
                return real[name](path, *args, **kwargs)
            return record

        tripwire = Tripwire(accesses, os.environ, threads)
        with patch.object(os, "open", recorder("os.open")), patch.object(builtins, "open", recorder("open")), \
                patch.object(io, "open", recorder("io.open")), patch.object(os, "scandir", recorder("scandir")), \
                patch.object(os, "environ", tripwire), patch.object(os, "getenv", tripwire.getenv):
            for mode in self.MODES:
                for query in ("routine", "synthetic_canary_note", CANARIES[0]["root"]):
                    data = await self.ok(query=query, **mode)
                    self.assertEqual(self.metadata["config_bodies"], "files_as_saved")
                    self.assertNotIn(("not_searched", "automation", "body_source_failed"), reasons_of(data))
        self.reader_threads = None
        self.assertEqual(accesses, [])
        mount = os.path.realpath(self.mount)
        paths = [path for _, path in opened if isinstance(path, (str, bytes, os.PathLike))]
        self.assertTrue(paths)
        self.assertEqual(len(paths), len(opened))
        resolved = {os.path.realpath(path) for path in paths}
        self.assertIn(os.path.join(mount, "automations.yaml"), resolved)
        self.assertIn(os.path.join(mount, "walked"), resolved)
        for path in resolved:
            self.assertNotIn(os.path.basename(path), config_files.SECRETS_BASENAMES, path)
            self.assertEqual(os.path.commonpath((mount, path)), mount, path)
        # The skips the tree holds, counted by closed cause.
        self.telemetry.audit_context.pop("config_files", None)
        await self.ok(query="routine", search_types=["automation"])
        skipped = self.telemetry.audit_context["config_files"]["skipped"]
        self.assertEqual(skipped, {"secrets_name": 3, "missing": 1, "extension": 1, "parse_error": 1})

    async def run_variant(self, variant):
        self.rewrite_secrets(variant)
        records: list[logging.LogRecord] = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(record)

        handler = Capture(level=logging.DEBUG)
        root = logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        stderr = io.StringIO()
        results = {}
        try:
            with patch.dict(os.environ, {"SYNTHETIC_CANARY_TITLE": variant["env"],
                                         "SYNTHETIC_CANARY_DIGITS": variant["env_digits"]}), \
                    patch.object(search_module.SEARCH, "known_secrets",
                                 (variant["known"], variant["known_digits"])), \
                    contextlib.redirect_stderr(stderr):
                for mode_index, mode in enumerate(self.MODES):
                    for query in self.queries():
                        records.clear()
                        self.telemetry.audit_context.pop("config_files", None)
                        result = await self.call(query=query, **mode)
                        audit = dict(self.telemetry.audit_context.get("config_files") or {})
                        logs = [(record.name, record.levelno, record.getMessage()) for record in records
                                if record.name not in TIMING_LOGGERS]
                        shown = json.dumps([record.getMessage() for record in records])
                        results[(mode_index, query)] = (untimed(result), audit, logs, shown)
        finally:
            root.removeHandler(handler)
            root.setLevel(level)
        return results, stderr.getvalue()

    async def test_the_secret_sources_never_change_the_reply_audit_or_logs(self):
        first, first_err = await self.run_variant(CANARIES[0])
        second, second_err = await self.run_variant(CANARIES[1])
        self.assertEqual(set(first), set(second))
        source_messages = set()
        for key in first:
            with self.subTest(key=key):
                (reply_a, audit_a, logs_a, _), (reply_b, audit_b, logs_b, _) = first[key], second[key]
                # L-1: the canonical reply, the audit summary without its
                # duration, the log records and the skip counts.
                self.assertEqual(json.dumps(reply_a, sort_keys=True), json.dumps(reply_b, sort_keys=True))
                self.assertEqual({k: v for k, v in audit_a.items() if k != "duration_ms"},
                                 {k: v for k, v in audit_b.items() if k != "duration_ms"})
                self.assertEqual(logs_a, logs_b)
                self.assertEqual(audit_a.get("skipped"), audit_b.get("skipped"))
                # No canary byte anywhere but the caller's own query echo.
                for reply, audit, _, every_log in (first[key], second[key]):
                    shown = json.dumps({k: v for k, v in reply.get("data", {}).items() if k != "query"}) \
                        + json.dumps({k: v for k, v in reply.items() if k != "data"}) \
                        + json.dumps(audit) + every_log
                    for canary in ALL_CANARIES:
                        self.assertNotIn(canary, shown)
                    source_messages |= {message for name, _, message in logs_a + logs_b
                                        if name == config_files.__name__}
        # Standard error carries the same records through the console
        # handler, with times; no canary byte reaches it.
        for canary in ALL_CANARIES:
            self.assertNotIn(canary, first_err + second_err)
        # M-4: the source logs only a closed cause.
        self.assertTrue(source_messages)
        allowed = {f"Configuration file skipped: {cause}" for cause in config_files.FILE_CAUSES}
        self.assertLessEqual(source_messages, allowed)
        self.assertTrue(any(reply["success"] and reply["data"].get("automations")
                            for reply, _, _, _ in first.values()))


if __name__ == "__main__":
    unittest.main()
