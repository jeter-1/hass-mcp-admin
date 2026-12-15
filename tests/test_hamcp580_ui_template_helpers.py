"""HAMCP-580 (release 2.18.0, B3): UI template helpers in the dependency index.

Josh's D54 (J-B2 "Yes") and architect ruling E3a: a UI template helper's
configuration is read from the stored config-entry options file
(``native_reads/options_reader.read_entry_options``, D29/D31), never through an
options flow. Core 2026.12.2 (9bb855bb) ``template/helpers.py``
``async_setup_template_entry`` (:264-289) builds the entity from the options:
``template_type`` dropped, ``additional_options`` merged, ``value_template``
renamed ``state`` for alarm_control_panel, cover, event, light and switch.

These tests prove, over a disposable synthetic mount:

* a readable helper is indexed as a template source, with its registry entity;
* a withheld option value never reaches the output, and keeps the row partial;
* every helper that cannot be read is counted and keeps the row partial, and
  the row is complete only when nothing was counted;
* helpers share the YAML template source cap;
* the blocking read runs off the event loop, once, and only when a helper
  exists and the YAML template read succeeded;
* without an options reader the behaviour is today's: counted, never read;
* no options-flow, config-entry or other Core request is sent;
* the stored-options read itself is unchanged (D54: docstring only).

Every value is synthetic. No network, no live Home Assistant.
"""

from __future__ import annotations

import ast
import asyncio
from collections import Counter
import hashlib
import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering.dependency import ui_template_helpers as uth  # noqa: E402
from ha_mcp_engineering.dependency import yaml_sources as ys  # noqa: E402
from ha_mcp_engineering.dependency.index import DependencyIndex  # noqa: E402
from ha_mcp_engineering.dependency.provider import DirectHaDependencyProvider  # noqa: E402
from ha_mcp_engineering.native_reads import options_reader  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402
from tests.hamcp209_fixtures import read_blueprint  # noqa: E402
from tests.test_hamcp209_fast_dependency_index import _AnalysisRest  # noqa: E402
from tests.test_hamcp227_global_sources import (  # noqa: E402
    BLUEPRINT_READER,
    SECRET,
    CountingWebSocket,
    Home,
    state,
)

ENTRY = "01SYNTHETICTEMPLATEENTRY0580"
OTHER_ENTRY = "01SYNTHETICTEMPLATEENTRY0581"
HELPER = "sensor.synthetic_ui_helper_580"
OTHER_HELPER = "switch.synthetic_ui_helper_581"
TARGET = "sensor.synthetic_ui_target_580"
SWITCH_TARGET = "switch.synthetic_ui_switch_target_580"
CANARY = "SYNTHETIC-NOT-A-REAL-SECRET-0580"
DATA_CANARY = "SYNTHETIC-ENTRY-DATA-0580"
TITLE_CANARY = "Synthetic Title 0580"
YAML_TEMPLATE = (
    "template:\n  - sensor:\n      - name: yaml_one\n"
    "        state: \"{{ states('sensor.yaml_one_src') }}\"\n"
)


def helper_row(entry_id: str = ENTRY, entity_id: str = HELPER) -> dict:
    return {"entity_id": entity_id, "platform": "template", "unique_id": entry_id,
            "config_entry_id": entry_id}


def stored_entry(entry_id: str = ENTRY, options: dict | None = None, domain: str = "template") -> dict:
    return {
        "created_at": "2026-12-01T00:00:00+00:00",
        "data": {"note": DATA_CANARY},
        "disabled_by": None,
        "discovery_keys": {},
        "domain": domain,
        "entry_id": entry_id,
        "minor_version": 1,
        "modified_at": "2026-12-01T00:00:00+00:00",
        "options": options if options is not None else sensor_options(),
        "pref_disable_new_entities": False,
        "pref_disable_polling": False,
        "source": "user",
        "subentries": [],
        "title": TITLE_CANARY,
        "unique_id": None,
        "version": 1,
    }


def sensor_options(target: str = TARGET, **extra) -> dict:
    return {"template_type": "sensor", "name": "Synthetic UI helper",
            "state": "{{ states('" + target + "') | float(0) * 2 }}", **extra}


def switch_options() -> dict:
    return {
        "template_type": "switch", "name": "Synthetic UI switch",
        "value_template": "{{ is_state('" + SWITCH_TARGET + "', 'on') }}",
        "turn_on": [{"action": "switch.turn_on", "target": {"entity_id": SWITCH_TARGET}}],
        "turn_off": [{"action": "switch.turn_off", "target": {"entity_id": SWITCH_TARGET}}],
    }


class Mount:
    """A disposable configuration mount with an optional stored entries file."""

    def __init__(self, entries: list | None, configuration: str = YAML_TEMPLATE) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hamcp580-")
        self.base = Path(self._tmp.name)
        (self.base / "configuration.yaml").write_text(configuration)
        if entries is not None:
            storage = self.base / ".storage"
            storage.mkdir()
            (storage / "core.config_entries").write_text(json.dumps({
                "version": 1, "minor_version": 5, "key": "core.config_entries",
                "data": {"entries": entries},
            }))

    @property
    def bases(self) -> tuple[tuple[str, str], ...]:
        return ((os.fspath(self.base), "mount_config"),)

    def close(self) -> None:
        self._tmp.cleanup()


class HelperCase(unittest.TestCase):
    def setUp(self) -> None:
        self.calls: list[int] = []

    def mount(self, entries: list | None, configuration: str = YAML_TEMPLATE) -> Mount:
        mount = Mount(entries, configuration)
        self.addCleanup(mount.close)
        patcher = patch.object(options_reader, "_BASES", mount.bases)
        patcher.start()
        self.addCleanup(patcher.stop)
        return mount

    def counting_reader(self):
        def read():
            self.calls.append(threading.get_ident())
            return options_reader.read_entry_options((CANARY,))
        return read

    def collect(self, entries: list | None, registry: list, *, configuration: str = YAML_TEMPLATE,
                options=True, yaml_reader=True):
        mount = self.mount(entries, configuration)
        reader = (config_files.native_yaml_config_reader(purpose="dependency_index", bases=mount.bases)
                  if yaml_reader else None)
        read = self.counting_reader() if options is True else options
        return asyncio.run(ys.collect_yaml_sources(
            reader, registry, registry_complete=True, secret="", options_reader=read,
        ))

    def gaps(self, sources) -> list[str]:
        return [line for line in sources.template_coverage.warnings if line.startswith("ui_template_helper")]


# ---------------------------------------------------------------------------
# Core's rule.


class CoreRule(unittest.TestCase):
    def test_config_flow_types_are_core_2026_12_2_template_types(self) -> None:
        self.assertEqual(uth.CONFIG_FLOW_TEMPLATE_TYPES, frozenset({
            "alarm_control_panel", "binary_sensor", "button", "climate", "cover",
            "device_tracker", "event", "fan", "image", "light", "lock", "media_player",
            "number", "select", "sensor", "switch", "update", "vacuum", "water_heater",
            "weather",
        }))

    def test_template_type_is_dropped_and_additional_options_merged(self) -> None:
        template_type, config = uth.core_config({
            "template_type": "sensor", "name": "n", "state": "{{ 1 }}",
            "additional_options": {"unit_of_measurement": "W", "name": "override"},
        })
        self.assertEqual(template_type, "sensor")
        self.assertEqual(config, {"name": "override", "state": "{{ 1 }}", "unit_of_measurement": "W"})

    def test_value_template_becomes_state_for_the_five_replacing_types_only(self) -> None:
        for template_type in sorted(uth.CONFIG_FLOW_TEMPLATE_TYPES):
            with self.subTest(template_type=template_type):
                _, config = uth.core_config({"template_type": template_type, "value_template": "{{ 1 }}"})
                if template_type in {"alarm_control_panel", "cover", "event", "light", "switch"}:
                    self.assertEqual(config, {"state": "{{ 1 }}"})
                else:
                    self.assertEqual(config, {"value_template": "{{ 1 }}"})

    def test_the_input_options_are_not_mutated(self) -> None:
        options = {"template_type": "switch", "value_template": "x", "additional_options": {"a": 1}}
        before = json.dumps(options, sort_keys=True)
        uth.core_config(options)
        self.assertEqual(json.dumps(options, sort_keys=True), before)


# ---------------------------------------------------------------------------
# Reading helpers through the collector.


class HelpersAreRead(HelperCase):
    def test_a_sensor_helper_is_indexed_with_its_registry_entity(self) -> None:
        sources = self.collect([stored_entry()], [helper_row()])
        helper = [item for item in sources.findings if item.source_id == f"config_entry.{ENTRY}"]
        self.assertEqual({item.target_entity_id for item in helper}, {TARGET})
        self.assertEqual({item.source_entity_id for item in helper}, {HELPER})
        self.assertEqual({item.source_type for item in helper}, {"template"})
        template = sources.template_coverage
        self.assertEqual(template.completeness, "complete", template.warnings)
        self.assertEqual(self.gaps(sources), [])
        self.assertEqual(sources.profile["ui_template_helpers"], 1)
        self.assertEqual(sources.profile["ui_template_helpers_read"], 1)
        self.assertIn("sensor.yaml_one_src", {item.target_entity_id for item in sources.findings})

    def test_a_switch_helper_actions_and_state_are_indexed(self) -> None:
        sources = self.collect([stored_entry(options=switch_options())], [helper_row(entity_id=OTHER_HELPER)])
        helper = [item for item in sources.findings if item.source_id == f"config_entry.{ENTRY}"]
        self.assertEqual({item.target_entity_id for item in helper}, {SWITCH_TARGET})
        self.assertEqual({item.source_entity_id for item in helper}, {OTHER_HELPER})
        self.assertEqual(sources.template_coverage.completeness, "complete", sources.template_coverage.warnings)

    def test_helpers_are_read_in_entry_order_with_one_read(self) -> None:
        sources = self.collect(
            [stored_entry(OTHER_ENTRY, options=switch_options()), stored_entry()],
            [helper_row(OTHER_ENTRY, OTHER_HELPER), helper_row()],
        )
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(sources.profile["ui_template_helpers_read"], 2)
        ids = {item.source_id for item in sources.findings}
        self.assertTrue({f"config_entry.{ENTRY}", f"config_entry.{OTHER_ENTRY}"} <= ids)

    def test_entry_data_and_title_never_reach_the_output(self) -> None:
        sources = self.collect([stored_entry()], [helper_row()])
        self.assertNotIn(DATA_CANARY, repr(sources))
        self.assertNotIn(TITLE_CANARY, repr(sources))

    def test_the_fingerprint_follows_the_helper_configuration(self) -> None:
        first = self.collect([stored_entry()], [helper_row()])
        second = self.collect([stored_entry(options=sensor_options("sensor.synthetic_other_target"))],
                              [helper_row()])
        self.assertNotEqual(first.fingerprint, second.fingerprint)


class WithheldValues(HelperCase):
    def test_a_withheld_value_never_appears_and_keeps_the_row_partial(self) -> None:
        sources = self.collect([stored_entry(options=sensor_options(password=CANARY))], [helper_row()])
        self.assertNotIn(CANARY, repr(sources))
        self.assertNotIn(CANARY, json.dumps([item.__dict__ if hasattr(item, "__dict__") else repr(item)
                                             for item in sources.findings], default=repr))
        self.assertEqual(sources.template_coverage.completeness, "partial")
        self.assertIn("ui_template_helper_values_withheld: 1", self.gaps(sources))
        # The helper is still indexed: only the withheld value is lost.
        self.assertIn(TARGET, {item.target_entity_id for item in sources.findings})

    def test_a_known_secret_value_is_withheld(self) -> None:
        sources = self.collect([stored_entry(options=sensor_options(note=CANARY))], [helper_row()])
        self.assertNotIn(CANARY, repr(sources))
        self.assertEqual(sources.template_coverage.completeness, "partial")

    def test_withheld_nodes_become_the_reference_constant(self) -> None:
        documents = uth.ui_helper_documents(
            _Read({ENTRY: _Stored(options={"template_type": "sensor",
                                           "state": options_reader.WITHHELD})}),
            {ENTRY: [HELPER]}, registry_complete=True, reference_withheld="<w>", gaps=Counter(),
        )
        self.assertEqual(documents[0].config, {"state": "<w>"})


class UnreadHelpersAreCounted(HelperCase):
    def assert_partial(self, sources, *lines: str) -> None:
        self.assertEqual(sources.template_coverage.completeness, "partial")
        for line in lines:
            self.assertIn(line, self.gaps(sources))
        self.assertNotIn(f"config_entry.{ENTRY}", {item.source_id for item in sources.findings})

    def test_no_stored_file(self) -> None:
        sources = self.collect(None, [helper_row()])
        self.assert_partial(sources, "ui_template_helpers_not_read: 1",
                            "ui_template_helper_options_storage_unavailable: 1")

    def test_an_entry_not_yet_stored(self) -> None:
        sources = self.collect([stored_entry(OTHER_ENTRY)], [helper_row()])
        self.assert_partial(sources, "ui_template_helper_not_stored: 1")

    def test_a_stored_entry_of_another_domain(self) -> None:
        sources = self.collect([stored_entry(domain="synthetic_other")], [helper_row()])
        self.assert_partial(sources, "ui_template_helper_domain_mismatch: 1")

    def test_options_over_the_entry_cap_are_omitted(self) -> None:
        big = {f"k{index}": "Living room light schedule. " * 40 for index in range(40)}
        sources = self.collect([stored_entry(options=sensor_options(**big))], [helper_row()])
        self.assert_partial(sources, "ui_template_helper_options_omitted: 1")

    def test_an_unknown_template_type(self) -> None:
        sources = self.collect([stored_entry(options={"template_type": "synthetic_kind", "state": "x"})],
                               [helper_row()])
        self.assert_partial(sources, "ui_template_helper_type_unknown: 1")

    def test_a_missing_template_type(self) -> None:
        sources = self.collect([stored_entry(options={"state": "{{ 1 }}"})], [helper_row()])
        self.assert_partial(sources, "ui_template_helper_type_unknown: 1")

    def test_truncated_options_keep_the_row_partial(self) -> None:
        long = "Living room light schedule. " * 400
        sources = self.collect([stored_entry(options=sensor_options(note=long))], [helper_row()])
        self.assertEqual(sources.template_coverage.completeness, "partial")
        self.assertIn("ui_template_helper_options_truncated: 1", self.gaps(sources))

    def test_a_raising_reader(self) -> None:
        def boom():
            raise RuntimeError(CANARY)
        sources = self.collect([stored_entry()], [helper_row()], options=boom)
        self.assert_partial(sources, "ui_template_helpers_not_read: 1",
                            "ui_template_helper_options_read_failed: 1")
        self.assertNotIn(CANARY, repr(sources))

    def test_a_result_of_another_type(self) -> None:
        sources = self.collect([stored_entry()], [helper_row()],
                               options=lambda: _Read({ENTRY: _Stored(options=sensor_options())}))
        self.assert_partial(sources, "ui_template_helper_options_read_failed: 1")

    def test_a_slow_reader_times_out(self) -> None:
        def slow():
            time.sleep(0.3)
            return options_reader.read_entry_options()
        with patch.object(ys, "YAML_READ_SECONDS", 0.05):
            sources = self.collect([stored_entry()], [helper_row()], options=slow)
        self.assert_partial(sources, "ui_template_helper_options_timeout: 1")

    def test_a_spent_deadline_is_a_timeout_and_never_starts_the_read(self) -> None:
        calls: list[int] = []

        def read():
            calls.append(1)
            return options_reader.read_entry_options()
        for remaining in (0, -1.0):
            result = asyncio.run(ys._read_options(read, remaining))
            self.assertEqual((result.status, result.cause), ("failed", "timeout"))
        self.assertEqual(calls, [])

    def test_an_unnamed_cause_is_read_failed(self) -> None:
        gaps: Counter = Counter()
        failed = options_reader.OptionsRead("failed", "synthetic_cause", None, None, None, {}, 0)
        uth.ui_helper_documents(failed, {ENTRY: [HELPER]}, registry_complete=True,
                                reference_withheld="<w>", gaps=gaps)
        self.assertEqual(gaps, Counter({"ui_template_helpers_not_read": 1,
                                        "ui_template_helper_options_read_failed": 1}))

    def test_one_unread_helper_keeps_the_row_partial_while_another_is_read(self) -> None:
        sources = self.collect([stored_entry(OTHER_ENTRY, options=switch_options())],
                               [helper_row(), helper_row(OTHER_ENTRY, OTHER_HELPER)])
        self.assertEqual(sources.template_coverage.completeness, "partial")
        self.assertIn("ui_template_helper_not_stored: 1", self.gaps(sources))
        self.assertIn(SWITCH_TARGET, {item.target_entity_id for item in sources.findings})

    def test_a_failed_read_counts_every_registry_row_as_today(self) -> None:
        registry = [helper_row(), helper_row(entity_id="sensor.synthetic_twin")]
        failed = self.collect(None, registry)
        unwired = self.collect(None, registry, options=None)
        self.assertIn("ui_template_helpers_not_read: 2", self.gaps(failed))
        self.assertEqual(self.gaps(unwired), ["ui_template_helpers_not_read: 2"])

    def test_a_row_whose_entry_id_is_not_a_string_is_counted(self) -> None:
        odd = {**helper_row(), "config_entry_id": 580}
        sources = self.collect([stored_entry()], [odd])
        self.assertEqual(sources.template_coverage.completeness, "partial")
        self.assertEqual(self.gaps(sources), ["ui_template_helper_entry_id_invalid: 1"])
        self.assertEqual(sources.profile["ui_template_helpers_read"], 0)

    def test_every_counted_helper_row_is_grouped_or_invalid(self) -> None:
        registry = [helper_row(), helper_row(entity_id="sensor.synthetic_twin"),
                    {**helper_row(OTHER_ENTRY), "entity_id": None}, {**helper_row(), "config_entry_id": 580},
                    {**helper_row(), "config_entry_id": ""}, {**helper_row(), "platform": "script"}, "row"]
        _, _, counted, _ = ys._registry_maps(registry)
        helpers, invalid = uth.registry_helpers(registry)
        self.assertEqual(counted, 4)
        self.assertEqual(sum(len(rows) for rows in helpers.values()) + invalid, counted)
        self.assertEqual(helpers, {ENTRY: [HELPER, "sensor.synthetic_twin"], OTHER_ENTRY: [None]})

    def test_a_shared_entity_is_not_attributed(self) -> None:
        sources = self.collect([stored_entry()], [helper_row(), helper_row(entity_id="sensor.synthetic_twin")])
        helper = [item for item in sources.findings if item.source_id == f"config_entry.{ENTRY}"]
        self.assertTrue(helper)
        self.assertEqual({item.source_entity_id for item in helper}, {None})


class WhenTheReadHappens(HelperCase):
    def test_no_options_reader_keeps_todays_count(self) -> None:
        sources = self.collect([stored_entry()], [helper_row()], options=None)
        self.assertEqual(sources.template_coverage.completeness, "partial")
        self.assertEqual(self.gaps(sources), ["ui_template_helpers_not_read: 1"])
        self.assertEqual(sources.profile["ui_template_helpers_read"], 0)

    def test_no_helper_means_no_read(self) -> None:
        sources = self.collect([stored_entry()], [])
        self.assertEqual(self.calls, [])
        self.assertEqual(sources.template_coverage.completeness, "complete", sources.template_coverage.warnings)

    def test_no_read_when_the_yaml_reader_is_not_admitted(self) -> None:
        sources = self.collect([stored_entry()], [helper_row()], yaml_reader=False)
        self.assertEqual(self.calls, [])
        self.assertEqual(sources.template_coverage.completeness, "unavailable")

    def test_no_read_when_the_template_read_failed(self) -> None:
        mount = self.mount([stored_entry()])
        native = config_files.native_yaml_config_reader(purpose="dependency_index", bases=mount.bases)

        async def failing(path):
            if path == "template":
                raise RuntimeError("synthetic")
            return await native.read(path)

        reader = config_files.NativeYamlReader(read=failing, current=native.current,
                                               provenance=native.provenance, purpose=native.purpose)
        sources = asyncio.run(ys.collect_yaml_sources(
            reader, [helper_row()], registry_complete=True, secret="", options_reader=self.counting_reader()))
        self.assertEqual(self.calls, [])
        self.assertEqual(sources.template_coverage.completeness, "unavailable")
        self.assertIn("ui_template_helpers_not_read: 1", self.gaps(sources))

    def test_the_read_runs_off_the_event_loop(self) -> None:
        loop_threads: list[int] = []
        mount = self.mount([stored_entry()])
        native = config_files.native_yaml_config_reader(purpose="dependency_index", bases=mount.bases)

        async def run():
            loop_threads.append(threading.get_ident())
            return await ys.collect_yaml_sources(native, [helper_row()], registry_complete=True, secret="",
                                                 options_reader=self.counting_reader())

        asyncio.run(run())
        self.assertEqual(len(self.calls), 1)
        self.assertNotEqual(self.calls[0], loop_threads[0])

    def test_helpers_share_the_yaml_template_source_cap(self) -> None:
        configuration = "template:\n" + "".join(
            f"  - sensor:\n      - name: y{index}\n        state: \"{{{{ states('sensor.y{index}') }}}}\"\n"
            for index in range(2)
        )
        with patch.object(ys, "MAX_YAML_TEMPLATE_SOURCES", 2):
            sources = self.collect([stored_entry()], [helper_row()], configuration=configuration)
        self.assertIn("yaml_template_source_limit_exceeded: 1", sources.template_coverage.warnings)
        self.assertNotIn(f"config_entry.{ENTRY}", {item.source_id for item in sources.findings})
        self.assertEqual(sources.template_coverage.completeness, "partial")
        self.assertEqual(sources.profile["template_sources"], 2)


# ---------------------------------------------------------------------------
# The provider's factory and the Core requests it sends.


class ProviderWiring(unittest.IsolatedAsyncioTestCase):
    """The real provider build, with the synthetic Core of HAMCP-227."""

    def test_the_factory_defaults_to_none(self) -> None:
        provider = DirectHaDependencyProvider(object(), object())
        self.assertIsNone(provider.options_reader_factory)

    async def build(self, options_reader_factory):
        mount = Mount([stored_entry()])
        self.addCleanup(mount.close)
        patcher = patch.object(options_reader, "_BASES", mount.bases)
        patcher.start()
        self.addCleanup(patcher.stop)
        ha = Home(scenes=False, extra_states=[state(HELPER), state(TARGET)], extra_registry=[helper_row()])
        websocket = CountingWebSocket(ha)
        index = DependencyIndex(DirectHaDependencyProvider(
            _AnalysisRest(ha), websocket, secret=SECRET,
            yaml_reader_factory=lambda: config_files.native_yaml_config_reader(
                purpose="dependency_index", bases=mount.bases),
            options_reader_factory=options_reader_factory,
        ))
        with patch(BLUEPRINT_READER, side_effect=read_blueprint):
            snapshot, _, _ = await index.get(refresh=True)
        return snapshot, websocket

    async def test_the_factory_reader_indexes_the_helper_with_no_core_request(self) -> None:
        calls: list[int] = []

        def factory():
            def read():
                calls.append(1)
                return options_reader.read_entry_options()
            return read

        snapshot, websocket = await self.build(factory)
        self.assertEqual(calls, [1])
        template = snapshot.global_sources.coverage_for("template")
        self.assertEqual(template.completeness, "complete", template.warnings)
        helper = [item for item in snapshot.global_sources.findings
                  if item.source_id == f"config_entry.{ENTRY}"]
        self.assertEqual({(item.source_entity_id, item.target_entity_id) for item in helper}, {(HELPER, TARGET)})
        # No config-entry, options-flow or helper request reached Core.
        self.assertFalse([kind for kind in websocket.ha.ws_counts
                          if "config_entries" in kind or "options" in kind or "flow" in kind])

    async def test_no_factory_keeps_todays_count(self) -> None:
        snapshot, _ = await self.build(None)
        template = snapshot.global_sources.coverage_for("template")
        self.assertEqual(template.completeness, "partial")
        self.assertIn("ui_template_helpers_not_read: 1", template.warnings)

    async def test_a_raising_factory_supplies_no_reader(self) -> None:
        def boom():
            raise RuntimeError("synthetic")

        snapshot, _ = await self.build(boom)
        template = snapshot.global_sources.coverage_for("template")
        self.assertEqual(template.completeness, "partial")
        self.assertIn("ui_template_helpers_not_read: 1", template.warnings)


class NoOptionsFlow(unittest.TestCase):
    def test_no_options_flow_or_core_request_is_reachable(self) -> None:
        for module in (uth, ys):
            source = inspect.getsource(module)
            tree = ast.parse(source)
            imported = {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
            imported |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                         for alias in node.names}
            for name in imported:
                with self.subTest(module=module.__name__, imported=name):
                    self.assertNotIn("helper_options", name)
                    self.assertNotIn("governance", name)
                    self.assertNotIn("websocket", name)
                    self.assertNotIn("rest", name.rsplit(".", 1)[-1])
            self.assertNotIn("options_flow", source.replace("an options flow", ""))
            self.assertNotIn("config_entries/options", source)


class WarningsFitTheIntegrityReply(unittest.TestCase):
    def test_the_scope_and_helper_warnings_are_not_cut(self) -> None:
        # integrity/models.py cuts each coverage warning at 240 characters.
        for text in (ys.SCOPE_WARNINGS["template"], ys.UI_HELPER_WARNING.format(count=1000, plural="s")):
            with self.subTest(text=text[:40]):
                self.assertLessEqual(len(text), 240)


class StoredOptionsReadIsUnchanged(unittest.TestCase):
    """D54: only the docstring of ``native_reads/options_reader.py`` changes."""

    # sha256 of the module text after its docstring, at release/2.18.0
    # 6e3ee2c4 (before HAMCP-580).
    PINNED = "511d1b52c7b5efa7a3187239d3f382bc780858d8ce2dcaf62c8498fffc457e2c"

    def test_the_module_code_is_byte_for_byte_the_reviewed_read(self) -> None:
        text = Path(options_reader.__file__).read_text().replace("\r\n", "\n")
        docstring = ast.parse(text).body[0]
        self.assertIsInstance(docstring, ast.Expr)
        code = "".join(text.splitlines(keepends=True)[docstring.end_lineno:])
        self.assertEqual(hashlib.sha256(code.encode()).hexdigest(), self.PINNED)


# ---------------------------------------------------------------------------


class ApplicationWiringTests(unittest.TestCase):
    """J-B3 (D57): the runtime wires the options read with its secrets bound."""

    def setUp(self):
        from test_beta_observability import preserve_create_application_state

        preserve_create_application_state(self)

    def test_application_wires_the_search_options_reader(self):
        from ha_mcp_engineering import application
        from ha_mcp_engineering.tools import search
        from test_beta_observability import settings

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        application.create_application(settings(str(Path(directory.name) / "audit.jsonl")))
        provider = application.DEPENDENCY_ANALYSIS.require().index.provider
        self.assertEqual(provider.options_reader_factory, search.SEARCH.options_reader)
        calls: list[tuple] = []
        with patch.object(search, "read_entry_options", side_effect=lambda *args: calls.append(args)):
            provider.options_reader_factory()()
        self.assertEqual(calls, [(search.SEARCH.known_secrets,)])
        self.assertTrue(search.SEARCH.known_secrets)


class _Stored:
    def __init__(self, *, options, domain="template", omitted=False, truncated=False, redacted=0):
        self.entry_id = ENTRY
        self.domain = domain
        self.disabled = False
        self.ignored = False
        self.options = options
        self.omitted = omitted
        self.truncated = truncated
        self.redacted = redacted


class _Read:
    status = "read"
    cause = None

    def __init__(self, entries):
        self.entries = entries


def tearDownModule():
    # ApplicationWiringTests calls create_application, which installs the
    # process-wide secret-path redaction; reset it for the next module.
    from ha_mcp_engineering import secret_paths

    secret_paths.reset()
    # HAMCP-726: and the process-wide known-secret set it installs.
    from ha_mcp_engineering import secret_set as _hamcp726_secret_set

    _hamcp726_secret_set.reset()


if __name__ == "__main__":
    unittest.main()
