"""HAMCP-481 W3: the native ``ha_search`` engine (design sections 2 to 8).

The engine runs over the W2 Core reads (``CoreReadSession``) against the
synthetic Core 2026.11.3 transport of ``tests.test_hamcp481_core_reads`` and
injected sub-call page readers. Everything is synthetic and offline; no live
Home Assistant and no delegated route. The engine is not registered or
routed, so these tests drive it directly.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import functools
import itertools
import json
from pathlib import Path
import sys
import threading
import time
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.config_files_fixtures import ConfigTree, dump, failed_reader  # noqa: E402
from tests.test_hamcp481_core_reads import NOW, Base, entity_row  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.native_reads.options_reader import (  # noqa: E402
    WITHHELD, OptionsRead, StoredOptions)
from ha_mcp_engineering.errors import HomeAssistantApiError, HomeAssistantUnavailableError  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_2 as u  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_2_keys as k  # noqa: E402
from ha_mcp_engineering.search import configs, engine, entities, reply, subcalls  # noqa: E402
from ha_mcp_engineering.search import core_contracts as c  # noqa: E402
from ha_mcp_engineering.search.core_reads import CoreReadSession, ReadResult  # noqa: E402
from ha_mcp_engineering.search.reply import SearchError, warning_codes  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
# HAMCP-447: the native dashboard search module is held to the same checks.
W3_MODULES = ("engine", "entities", "configs", "subcalls", "reply", "dashboards")
BUCKETS = ("entities", "automations", "scripts", "scenes", "helpers", "dashboards")
ADMITTED = k.ROWS["ha_search"].admitted
# Design section 5.1 names that Row 25 does not admit yet (W6 admits them).
NATIVE_ONLY = frozenset({"applied", "partial_reasons"})
# 9.2.0 top-level names Row 25 does not admit; never emitted, counted.
NINE_TWO_WITHHELD = frozenset({"area_filter", "area_names", "by_domain", "message", "partial_reason",
                               "state_filter_note"})
BATCH_COMMANDS = frozenset(c.READS[name].command for name in c.BATCH_READS)
SINGLE_COMMANDS = frozenset(read.command for read in c.READS.values()
                            if read.transport == "websocket") - BATCH_COMMANDS
SECRET = "synthetic-secret-value-not-real"
MARKER = "SYNTHETIC-CALLER-MARKER-NOT-REAL"


def st(entity_id, value, name, /, **attributes):
    return {"entity_id": entity_id, "state": value,
            "attributes": {"friendly_name": name, **attributes},
            "last_changed": "2026-11-25T11:00:00+00:00", "context": {"id": "01JSYNTHETICCONTEXT"}}


STATES = (
    ("light.kitchen", "on", "Kitchen ceiling", {}),
    ("sensor.temperature", "21", "Temperature", {}),
    ("light.hall", "off", "Hall light", {}),
    ("light.porch", "on", "Porch light", {}),
    ("switch.fan", "off", "Fan", {}),
    ("group.downstairs", "on", "Downstairs", {"entity_id": ["light.kitchen", "light.hall"]}),
    # HAMCP-537: an automation's state carries its configuration id (the
    # mapping key, design 3.9); a Home Assistant scene's state carries its
    # id and its entities (the scene corpus, design 3.8).
    ("automation.morning", "on", "Morning routine", {"id": "1700000000001"}),
    ("automation.porch_lights", "on", "Porch lights", {"id": "1700000000002"}),
    ("script.wake", "off", "Wake up", {}),
    ("scene.movie", "unknown", "Movie time", {"id": "movie_uid", "entity_id": ["light.kitchen"]}),
    ("scene.other", "unknown", "Other scene", {}),
    ("input_boolean.guest_mode", "off", "Guest toggle", {}),
    ("sensor.probe", "5", "Probe reading", {}),
    ("sensor.blank", "1", "Blank sensor", {}),
    ("sensor.deep", "2", "Deep sensor", {}),
)
REGISTRY = {
    "light.kitchen": {"area_id": "kitchen", "labels": ["food"]},
    "sensor.temperature": {"device_id": "dev1"},
    "light.hall": {"hidden_by": "user", "area_id": "kitchen"},
    "light.porch": {"device_id": "dev3"},
    # HAMCP-537 (design 3.9): an automation's and a script's registry rows
    # carry the configuration id or key and the entity's own name.
    "automation.morning": {"platform": "automation", "unique_id": "1700000000001",
                           "original_name": "Morning routine"},
    "automation.porch_lights": {"platform": "automation", "unique_id": "1700000000002",
                                "original_name": "Porch lights"},
    "script.wake": {"platform": "script", "unique_id": "wake", "original_name": "Wake up"},
    "scene.movie": {"platform": "homeassistant", "unique_id": "movie_uid", "original_name": "Movie time"},
    "scene.other": {"platform": "hue", "unique_id": "hue_other", "original_name": "Other scene"},
    "input_boolean.guest_mode": {"platform": "input_boolean", "unique_id": "guest_mode",
                                 "name": "Guest toggle"},
    "sensor.probe": {"device_id": "dev2"},
    "sensor.blank": {"area_id": "", "device_id": "dev1"},
    "sensor.deep": {"device_id": "dev5"},
}
# The configuration bodies. HAMCP-537: native search reads automation and
# script bodies from the synthetic configuration files (``ConfigTree``), never
# from Core or the delegated route.
BODIES = {
    "automation.morning": {"id": "1700000000001", "alias": "Morning routine",
                           "triggers": [{"trigger": "time", "at": "07:00:00"}],
                           "actions": [{"action": "light.turn_on",
                                        "target": {"entity_id": "light.kitchen"}}]},
    "automation.porch_lights": {"id": "1700000000002", "alias": "Porch lights",
                                "triggers": [{"trigger": "sun", "event": "sunset"}],
                                "actions": [{"action": "light.turn_on",
                                             "target": {"entity_id": "light.porch"}}]},
    "script.wake": {"alias": "Wake up",
                    "sequence": [{"action": "switch.turn_on", "target": {"entity_id": "switch.fan"}}]},
}
RELATED = {"light.kitchen": {"automation": ["automation.morning"], "script": ["script.wake"],
                             "scene": ["scene.movie"], "area": ["kitchen"]}}
# HAMCP-537 (design 3.8): a scene's corpus is its state's name, id, icon and
# entities; the scene configuration is never read.
SCENE_BODIES = {"scene.movie": {"id": "movie_uid", "name": "Movie time",
                                "entities": ["light.kitchen"]}}
ALIASES = {"light.porch": ["Veranda"]}
OTHER_INPUTS = ("input_number", "input_select", "input_text", "input_datetime", "input_button")


def area(area_id, name, aliases, floor_id, labels):
    return {"aliases": aliases, "area_id": area_id, "floor_id": floor_id, "humidity_entity_id": None,
            "icon": None, "labels": labels, "name": name, "picture": None,
            "temperature_entity_id": None, "created_at": 1.0, "modified_at": 1.0}


def floor(floor_id, name, level):
    return {"aliases": [], "created_at": 1.0, "floor_id": floor_id, "icon": None, "level": level,
            "name": name, "modified_at": 1.0}


def device(device_id, area_id, parent=None, labels=()):
    return {"area_id": area_id, "id": device_id, "labels": list(labels), "name": device_id.title(),
            "name_by_user": None, "parent_device_id": parent, "disabled_by": None}


def related_reply(payloads):
    return [(True, copy.deepcopy(RELATED.get(payload["item_id"], {}))) for payload in payloads]


def entries_reply(payload):
    return {entity_id: {"aliases": list(ALIASES.get(entity_id, []))} for entity_id in payload["entity_ids"]}


def world():
    return {
        "states": [st(entity_id, value, name, **attributes)
                   for entity_id, value, name, attributes in STATES],
        "config/area_registry/list": [area("kitchen", "Kitchen", ["Cookhouse"], "ground", ["food"]),
                                      area("garden", "Garden", ["Yard"], "outside", [])],
        "config/floor_registry/list": [floor("ground", "Ground", 0), floor("outside", "Outside", 1)],
        "config/label_registry/list": [
            {"color": None, "created_at": 1.0, "description": None, "icon": None, "label_id": label_id,
             "name": name, "modified_at": 1.0} for label_id, name in (("food", "Food"), ("night", "Night"))],
        "config/entity_registry/list": [entity_row(entity_id, **REGISTRY.get(entity_id, {}))
                                        for entity_id, *_ in STATES],
        "config/device_registry/list": [device("dev1", "kitchen", labels=["night"]),
                                        device("dev2", None, "dev1"), device("dev3", None, "dev4"),
                                        device("dev4", "garden"), device("dev5", None, "dev2")],
        # HAMCP-643: flow helpers are the config entries of the helper integrations.
        "config_entries/get": [],
        "input_boolean/list": [{"id": "guest_mode", "name": "Guest mode", "icon": "mdi:account"}],
        **{f"{domain}/list": [] for domain in OTHER_INPUTS},
        "config/entity_registry/get_entries": entries_reply,
        "search/related": related_reply,
    }


HELPER_SCOPE = ("not_searched", "helper", "helper_domain_scope")


def reasons_of(result):
    """The reasons other than the fixed flow-helper scope disclosure that every
    search asking for helpers carries (HAMCP-643; ``ScopeTests`` pins it)."""

    found = {(entry["reason"], entry["search_type"], entry["code"]): entry["count"]
             for entry in result["partial_reasons"]}
    found.pop(HELPER_SCOPE, None)
    return found


# HAMCP-501 W6 S1: a scan's first pages are of the ladder's first size.
FIRST = subcalls.PAGE_SIZE_LADDER[0]


def config_tree(bodies):
    """The synthetic configuration files for ``bodies`` (HAMCP-537)."""

    automations = [body for entity_id, body in bodies.items() if entity_id.startswith("automation.")]
    scripts = {entity_id.split(".", 1)[1]: body for entity_id, body in bodies.items()
               if entity_id.startswith("script.")}
    return ConfigTree.of(automations, scripts)


# ``World.files`` for a search given no configuration files reader.
NO_READER = object()


def page(rows=(), partial=False, has_more=False, total=0, withheld=frozenset(),
         scrub=subcalls.SCRUB_CLEAN):
    # W6 F1: a synthetic page is clean unless a test says otherwise.
    return subcalls.PageResult(tuple(rows), partial, has_more, total, frozenset(withheld), scrub)


class World(Base):
    def setUp(self):
        super().setUp()
        # The REST and websocket fakes share this dict.
        self.values.clear()
        self.values.update(world())
        self.reads: list = []
        self.pages: list = []
        self.bodies = copy.deepcopy(BODIES)
        # HAMCP-537 (D-7): the retired automation, script and scene sub-calls
        # are offered and must never be called; check_calls asserts it.
        self.retired: list = []
        self.secrets: tuple = ()
        self.monotonic = time.monotonic
        self.config_reads = 0
        self.report: dict = {}
        self.files = None
        # HAMCP-643: the injected stored-options read (None = no reader).
        self.options_reader = None

    async def retired_reader(self, arguments):
        self.retired.append(arguments)
        raise AssertionError("a retired sub-call was read")

    def config_reader(self):
        """The real configuration files read over ``self.files`` when a test
        sets a tree or a reader, else over ``self.bodies``; None when a test
        sets ``self.files`` to ``NO_READER``."""

        if self.files is NO_READER:
            return None
        if callable(self.files) and not isinstance(self.files, ConfigTree):
            source = self.files
        else:
            tree = self.files if self.files is not None else config_tree(self.bodies)

            def source():
                return tree.read(self.secrets)

        def read():
            self.config_reads += 1
            return source()

        return read

    async def no_helpers(self, arguments):
        self.pages.append(arguments)
        return page()

    def factory(self, reads):
        self.reads.append(reads)
        return CoreReadSession(self.rest, self.socket, self.core, reads, clock=lambda: NOW)

    def search(self, arguments):
        self.report = {}
        return engine.search(arguments, session_factory=self.factory,
                             known_secrets=self.secrets, config_reader=self.config_reader(),
                             options_reader=self.options_reader, report=self.report, monotonic=self.monotonic)

    async def go(self, **arguments):
        result = await self.search(arguments)
        self.check_calls()
        self.check_reply(result, projected="fields" in arguments)
        return result

    async def refused(self, reason, arguments):
        with self.assertRaises(SearchError) as error:
            await self.search(arguments)
        self.assertEqual(error.exception.reason, reason)
        self.check_calls()
        return error.exception

    def check_calls(self):
        # HAMCP-537 (D-7): no retired sub-call is ever read.
        self.assertEqual(self.retired, [])
        # Read-only Core commands only: the declared reads, nothing else.
        for call in self.calls:
            if call[0] == "rest":
                self.assertEqual(call[1], "GET")
                # S1 b+: no configuration body read.
                self.assertEqual(call[2], "/states", call)
            elif call[0] == "command":
                self.assertIn(call[1]["type"], SINGLE_COMMANDS)
            else:
                self.assertEqual(call[0], "batch")
                self.assertEqual(len({payload["type"] for payload in call[1]}), 1)
                self.assertIn(call[1][0]["type"], BATCH_COMMANDS)
        for reads in self.reads:
            self.assertLessEqual(set(reads), set(c.READS))

    def check_reply(self, result, *, projected=False):
        self.assertIs(result["success"], True)
        self.assertIs(result["partial"], bool(result["partial_reasons"]))
        shown = sum(len(result.get(bucket, ())) for bucket in BUCKETS)
        # HAMCP-558: a projection hides buckets, so fewer rows than counted.
        (self.assertGreaterEqual if projected else self.assertEqual)(result["count"], shown)
        self.assertLessEqual(set(result), ADMITTED | set(k.ENGINEERING_ADDED) | NATIVE_ONLY)
        for bucket in BUCKETS:
            for record in result.get(bucket, ()):
                self.assertLessEqual(set(record), ADMITTED, (bucket, record))
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=True)), reply.RESPONSE_BUDGET_BYTES)
        for entry in result["partial_reasons"]:
            self.assertEqual(list(entry), ["reason", "search_type", "count", "code"])
            self.assertIn(entry["code"], reply.REASON_CODES[entry["reason"]])

    def batches(self, command):
        return [call[1] for call in self.calls if call[0] == "batch" and call[1][0]["type"] == command]


class SchemaBindingTests(unittest.TestCase):
    """The engine's arguments are the public ``ha_search`` schema's."""

    schema = u.PUBLIC_SCHEMAS["ha_search"]

    def test_parameters_and_defaults_are_the_public_schema(self):
        properties = self.schema["properties"]
        self.assertIs(self.schema.get("additionalProperties"), False)
        self.assertEqual(set(engine.DEFAULTS), set(properties))
        self.assertEqual(set(engine.PARAMETERS), set(properties))
        self.assertEqual(list(engine.PARAMETERS), sorted(properties))
        self.assertEqual(SearchError.PARAMETERS, frozenset(properties))
        for name, value in properties.items():
            if "default" in value:
                self.assertEqual(engine.DEFAULTS[name], value["default"], name)

    def test_bounds_are_the_public_schema(self):
        properties = self.schema["properties"]
        self.assertEqual(properties["limit"]["minimum"], 1)
        self.assertEqual(properties["offset"]["minimum"], 0)
        budget = [branch for branch in properties["config_time_budget"]["anyOf"]
                  if branch.get("type") == "number"]
        self.assertEqual(len(budget), 1)
        self.assertEqual((budget[0]["minimum"], budget[0]["maximum"]), configs.TIME_BUDGET_RANGE)

    def test_reply_constants_are_bound_to_row_25(self):
        self.assertEqual(reply.COUNT_CAP, k.COUNT_CAP)
        self.assertLessEqual(set(reply.ENGINEERING_COUNTS), set(k.ENGINEERING_ADDED))
        self.assertLessEqual(set(entities.RECORD_KEYS) | set(entities.ENRICHMENT_FIELDS)
                             | set(entities.MEMBERSHIP_FIELDS), ADMITTED)
        self.assertNotIn(entities.COMPOSED_NAME_FIELD, entities.RECORD_KEYS)
        # Disclosed for W6: the section 5.1 names are not Row 25 names yet.
        self.assertFalse(NATIVE_ONLY & ADMITTED)
        # The 9.2.0 keep set names six keys Row 25 does not admit; the
        # engine withholds them (``engine.withheld_names``) and counts them.
        self.assertEqual(reply.ALWAYS_KEPT - ADMITTED - set(k.ENGINEERING_ADDED),
                         NATIVE_ONLY | NINE_TWO_WITHHELD)
        self.assertEqual((set(subcalls._ROW_KINDS) | {"score"}) - ADMITTED, set())


class PageSizeTests(unittest.TestCase):
    """Design section 2.6, HAMCP-501 W6 S1: a full page of each sub-call
    type's largest rows passes the gateway's size check and its bounded
    reply, with margin."""

    # A four-byte UTF-8 character: the widest a name character encodes.
    WIDE = "\U0001F600"

    @staticmethod
    def gateway_limit():
        policy = json.loads((PACKAGE / "upstream_tool_policy_9_2_0.json").read_text(encoding="utf-8"))
        entries = [tool for tool in policy["tools"] if tool["upstream_name"] == "ha_search"]
        assert len(entries) == 1
        default = Settings.__dataclass_fields__["response_size_limit"].default
        # ``upstream_read_gateway.py``: min(policy limit, settings limit).
        return min(entries[0]["response_limit_bytes"], default)

    @classmethod
    def largest(cls, search_type):
        """The largest Row 25 row of ``search_type`` at the name bounds.

        Every name or id string is ``RECORD_STRING_MAX`` four-byte
        characters; an entity id is 255 characters (four-byte for a helper,
        whose entity id is not checked as strict); the score is a
        21-character integer and every flag is false.
        """

        name = cls.WIDE * reply.RECORD_STRING_MAX
        # HAMCP-537: the helper is the one sub-call type left.
        rows = {
            # HAMCP-447: a flow helper also carries its entry_id.
            "helper": {"entity_id": cls.WIDE * 255, "helper_type": name, "name": name,
                       "entry_id": name},
        }
        row = {**rows[search_type], "score": -(10 ** 19), "match_in_name": False,
               "match_in_config": False, "match_in_references": False}
        return row

    @staticmethod
    def encoded(value):
        # The gateway's encoding (``upstream_read_gateway.py``).
        return len(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                              allow_nan=False, default=str).encode("utf-8"))

    @staticmethod
    def escaped(value):
        # The compact encoding of the gateway's bounded reply
        # (``models/responses.py``), ASCII-escaped.
        return len(json.dumps(value, separators=(",", ":"), allow_nan=False, default=str))

    @classmethod
    def envelope(cls, search_type, rows, warnings=()):
        """A projected 9.2.0 page with its widest fields: the longest echoed
        query, the last offsets, every bucket and Row 25's counts."""

        value = {"success": True, "query": cls.WIDE * reply.QUERY_ECHO_MAX, "entities": [],
                 "entity_total_matches": 0, "automations": [], "scripts": [], "scenes": [],
                 "helpers": [], "dashboards": [], "search_types": [search_type],
                 "config_total_matches": 20_000, "partial": False, "errors": [],
                 "warnings": list(warnings), "count": len(rows), "offset": 19_999,
                 "limit": len(rows), "has_more": False, "next_offset": 20_000,
                 "config_has_more": False, "config_next_offset": 20_000,
                 "fields_withheld": 20_000, "fields_dropped_by_policy": 20_000,
                 "upstream_warnings_replaced": 20_000}
        value[subcalls.BUCKETS[search_type]] = list(rows)
        return value

    def test_each_row_bound_is_its_largest_row_rounded_up(self):
        self.assertEqual(set(subcalls.ROW_BYTES), set(subcalls.SUBCALL_TYPES))
        for search_type in subcalls.SUBCALL_TYPES:
            with self.subTest(search_type=search_type):
                row = self.largest(search_type)
                # The row carries every key its type may carry, and is valid.
                self.assertEqual(set(row), subcalls._ROW_KEYS[search_type])
                self.assertTrue(subcalls._row_valid(search_type, row))
                # Its escaped bytes with the comma between rows, rounded up
                # to ten; never fewer than its UTF-8 bytes.
                size = self.escaped(row) + 1
                self.assertEqual(subcalls.ROW_BYTES[search_type], -(-size // 10) * 10)
                self.assertGreaterEqual(self.escaped(row), self.encoded(row))

    def test_the_ladder_steps_down_to_each_types_worst_case(self):
        limit = self.gateway_limit()
        self.assertEqual(limit, 60_000)
        # The limit less the gateway's 8,000-byte margin, a 13,000-byte
        # envelope and 2,000 bytes of warnings and errors.
        self.assertEqual(subcalls.PAGE_BUDGET_BYTES, limit - 8_000 - 13_000 - 2_000)
        for search_type in subcalls.SUBCALL_TYPES:
            with self.subTest(search_type=search_type):
                self.assertLessEqual(self.escaped(self.envelope(search_type, [])), 13_000)
        # HAMCP-501 W6 S1 (an architect decision): one ladder for every type,
        # each size dividing the one above it, the last a page of one.
        ladder = subcalls.PAGE_SIZE_LADDER
        self.assertEqual(ladder, (150, 30, 6, 1))
        self.assertTrue(all(larger > smaller and larger % smaller == 0
                            for larger, smaller in zip(ladder, ladder[1:])))
        # The worst case, as documentation: the rows a page of a type's
        # largest rows holds, and the ladder size a scan of them steps down
        # to at most.
        fits = {search_type: subcalls.PAGE_BUDGET_BYTES // size
                for search_type, size in subcalls.ROW_BYTES.items()}
        self.assertEqual({search_type: min(rows, ladder[0]) for search_type, rows in fits.items()}, {
            "helper": 2})
        self.assertEqual({search_type: max(size for size in ladder if size <= rows)
                          for search_type, rows in fits.items()}, {
            "helper": 1})
        # The call bound: a whole scan in pages of 150, and ten spans each
        # read again down to a page of one.
        whole = -(-subcalls.MAX_SCAN_ROWS // ladder[0])
        again = sum(larger // smaller for larger, smaller in zip(ladder, ladder[1:]))
        self.assertEqual((whole, again, subcalls.MAX_PAGE_CALLS), (134, 16, 300))
        self.assertLessEqual(whole + 10 * again, subcalls.MAX_PAGE_CALLS)

    def test_a_full_page_of_each_types_largest_rows_fits_both_bounds(self):
        limit = self.gateway_limit()
        # The reserve: 2,000 bytes of warnings in place of the empty list.
        warnings = ["w" * 1_996]
        self.assertEqual(self.escaped(warnings), 2_000)
        # Every ladder size the budget holds, a page of one included.
        sizes = [(search_type, size) for search_type in subcalls.SUBCALL_TYPES
                 for size in subcalls.PAGE_SIZE_LADDER
                 if size * subcalls.ROW_BYTES[search_type] <= subcalls.PAGE_BUDGET_BYTES]
        self.assertEqual(sizes, [("helper", 1)])
        for search_type, size in sizes:
            with self.subTest(search_type=search_type, size=size):
                value = self.envelope(search_type, [self.largest(search_type)] * size, warnings)
                # The gateway's check, and the reply with the margin holding
                # the reply around the data.
                self.assertLessEqual(self.encoded(value) + 8_000, limit)
                self.assertLessEqual(self.escaped(value) + 8_000, limit)
        # A 150-row page of the largest rows overflows for every type: a scan
        # of them steps down the ladder.
        for search_type in subcalls.SUBCALL_TYPES:
            with self.subTest(search_type=search_type, rows=FIRST):
                rows = [self.largest(search_type)] * FIRST
                self.assertGreater(self.encoded(self.envelope(search_type, rows)) + 8_000, limit)
        # Sizes taken from the gateway's UTF-8 check alone overflow the
        # escaped reply.
        for search_type, rows in (("helper", 11),):
            with self.subTest(search_type=search_type, rows=rows):
                value = self.envelope(search_type, [self.largest(search_type)] * rows)
                self.assertLessEqual(self.encoded(value) + 8_000, limit)
                self.assertGreater(self.escaped(value), limit)

    def test_each_type_admits_only_its_own_row_keys(self):
        admitted = set(subcalls._ROW_KINDS) | {"score"}
        self.assertEqual(set().union(*subcalls._ROW_KEYS.values()), admitted)
        self.assertEqual(set(subcalls._ROW_KEYS), set(subcalls.SUBCALL_TYPES))
        for search_type, keys in subcalls._ROW_KEYS.items():
            for key in sorted(admitted - keys):
                with self.subTest(search_type=search_type, key=key):
                    row = {**self.largest(search_type), key: subcalls._ROW_KINDS[key]()}
                    self.assertFalse(subcalls._row_valid(search_type, row))

    def test_page_arguments_are_fixed(self):
        for search_type in subcalls.SUBCALL_TYPES:
            for size in subcalls.PAGE_SIZE_LADDER:
                self.assertEqual(subcalls.page_arguments(search_type, "q", False, 3, size), {
                    "query": "q", "search_types": [search_type], "exact_match": False,
                    "include_config": False, "offset": 3 * size, "limit": size})
        # HAMCP-537 (D-7): the retired automation, script and scene
        # sub-calls have no page arguments.
        for bad in (("entity", "q", True, 0, FIRST), ("automations", "q", True, 0, FIRST),
                    ("automation", "q", True, 0, FIRST), ("script", "q", True, 0, FIRST),
                    ("scene", "q", True, 0, FIRST),
                    ("helper", 1, True, 0, FIRST), ("helper", "q", 1, 0, FIRST),
                    ("helper", "q", True, -1, FIRST), ("helper", "q", True, True, FIRST),
                    ("helper", "q", True, 1.0, FIRST),
                    # HAMCP-501 W6 S1: the size is a ladder size.
                    ("helper", "q", True, 0, 0), ("helper", "q", True, 0, 10),
                    ("helper", "q", True, 0, 2 * FIRST), ("helper", "q", True, 0, float(FIRST)),
                    ("helper", "q", True, 0, True), ("helper", "q", True, 0, None)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                subcalls.page_arguments(*bad)
        with self.assertRaises(TypeError):
            # The size has no default.
            subcalls.page_arguments(*("helper", "q", True, 0))
        # The scan deadline is the policy's ha_search timeout.
        policy = json.loads((PACKAGE / "upstream_tool_policy_9_2_0.json").read_text(encoding="utf-8"))
        entry = next(tool for tool in policy["tools"] if tool["upstream_name"] == "ha_search")
        self.assertEqual(subcalls.SCAN_DEADLINE_SECONDS, float(entry["timeout_seconds"]))


class LadderTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-501 W6 S1 (an architect decision): a scan steps down the
    page-size ladder only for a page too large for the reply bound."""

    def setUp(self):
        self.calls = []

    # HAMCP-537: the helper is the one sub-call type left; a scan keeps its
    # flow-helper rows (a storage helper row is the native read's).
    @staticmethod
    def row(index):
        return {"entity_id": f"sensor.flow_{index:05}", "name": f"Flow {index}",
                "helper_type": "template", "score": 90, "match_in_name": True,
                "match_in_config": False, "match_in_references": False}

    def reader(self, count, fits=None, failing=None):
        """A 9.2.0 table of ``count`` rows: a page holding row ``i`` is too
        large when its size exceeds ``fits[i]``, and a page in ``failing``
        fails with its exception."""

        rows = [self.row(index) for index in range(count)]
        fits, failing = fits or {}, failing or {}

        async def read(arguments):
            offset, size = arguments["offset"], arguments["limit"]
            self.calls.append((offset, size))
            # The fixed arguments, the offset a multiple of the page's size.
            self.assertEqual(arguments, subcalls.page_arguments("helper", "flow", True,
                                                                offset // size, size))
            window = rows[offset:offset + size]
            if (offset, size) in failing:
                raise failing[(offset, size)]
            if any(size > fits.get(offset + index, size) for index in range(len(window))):
                raise subcalls.PageTooLarge()
            return page(window, has_more=offset + len(window) < count, total=count)

        return rows, read

    async def scan(self, read):
        return await subcalls.scan("helper", read, query="flow", exact_match=True)

    async def test_a_normal_install_is_one_call_per_150_rows(self):
        rows, read = self.reader(2 * FIRST + 40)
        outcome = await self.scan(read)
        self.assertEqual((outcome.status, outcome.pages, outcome.total), (subcalls.COMPLETE, 3, len(rows)))
        self.assertEqual(self.calls, [(0, FIRST), (FIRST, FIRST), (2 * FIRST, FIRST)])
        self.assertEqual(outcome.rows, tuple(rows))

    async def test_one_large_row_steps_down_for_its_span_only(self):
        # Row 200 fits only a page of one: its 150-row span is read again in
        # pages of 30, its 30-row span in pages of 6 and its 6-row span in
        # pages of one, and the scan climbs back after each span. Every other
        # span stays at 150.
        rows, read = self.reader(600, fits={200: 1})
        outcome = await self.scan(read)
        self.assertEqual(self.calls, [
            (0, 150), (150, 150), (150, 30), (180, 30), (180, 6), (186, 6), (192, 6), (198, 6),
            (198, 1), (199, 1), (200, 1), (201, 1), (202, 1), (203, 1),
            (204, 6), (210, 30), (240, 30), (270, 30), (300, 150), (450, 150)])
        self.assertEqual((outcome.status, outcome.pages), (subcalls.COMPLETE, 4 + 16))
        self.assertEqual(outcome.rows, tuple(rows))

    async def test_a_row_that_ends_its_spans_climbs_back_at_once(self):
        # Row 299 is the last row of its 150-, 30- and 6-row spans: after it
        # the scan is back at 150 in one step.
        rows, read = self.reader(600, fits={299: 1})
        outcome = await self.scan(read)
        self.assertEqual(self.calls, [
            (0, 150), (150, 150), (150, 30), (180, 30), (210, 30), (240, 30), (270, 30),
            (270, 6), (276, 6), (282, 6), (288, 6), (294, 6),
            (294, 1), (295, 1), (296, 1), (297, 1), (298, 1), (299, 1), (300, 150), (450, 150)])
        self.assertEqual((outcome.status, outcome.pages), (subcalls.COMPLETE, 20))
        self.assertEqual(outcome.rows, tuple(rows))

    async def test_mixed_sizes_hold_the_rows_of_a_single_size_scan(self):
        # Large rows in several spans, at the first and last rows and at span
        # ends: none skipped and none repeated, in the order of a scan that
        # never steps down.
        count = 457
        rows, read = self.reader(count, fits={0: 30, 149: 6, 150: 1, 299: 1, 300: 6, 455: 1, 456: 30})
        outcome = await self.scan(read)
        stepped, self.calls = self.calls, []
        _, plain = self.reader(count)
        single = await self.scan(plain)
        self.assertEqual((outcome.status, single.status), (subcalls.COMPLETE, subcalls.COMPLETE))
        self.assertEqual(outcome.rows, single.rows)
        self.assertEqual(outcome.rows, tuple(rows))
        self.assertEqual((outcome.total, single.pages), (single.total, 4))
        self.assertEqual(self.calls, [(0, 150), (150, 150), (300, 150), (450, 150)])
        self.assertEqual({size for _, size in stepped}, set(subcalls.PAGE_SIZE_LADDER))
        self.assertEqual(outcome.pages, len(stepped))

    async def test_a_row_too_large_for_a_page_of_one_is_incomplete(self):
        rows, read = self.reader(400, fits={170: 0})
        outcome = await self.scan(read)
        self.assertEqual(self.calls, [(0, 150), (150, 150), (150, 30), (150, 6), (156, 6), (162, 6),
                                      (168, 6), (168, 1), (169, 1), (170, 1)])
        # The rows before it are kept; the bucket is incomplete.
        self.assertEqual((outcome.status, outcome.pages), (subcalls.INCOMPLETE, 10))
        self.assertEqual(outcome.rows, tuple(rows[:170]))

    async def test_another_failure_is_not_read_again(self):
        # Only ``PageTooLarge`` steps down: a failure named for the size bound,
        # an exception class of the same name and a timeout fail the scan with
        # no retry, at the first size or after a step-down.
        named = type("PageTooLarge", (Exception,), {})
        for error in (RuntimeError("response_too_large"), ValueError("page_too_large"), named(),
                      TimeoutError()):
            for span, fits, expected in (
                    ((150, 150), {}, [(0, 150), (150, 150)]),
                    ((150, 30), {160: 6}, [(0, 150), (150, 150), (150, 30)])):
                with self.subTest(error=type(error).__name__, span=span):
                    self.calls = []
                    rows, read = self.reader(400, fits=fits, failing={span: error})
                    outcome = await self.scan(read)
                    self.assertEqual(self.calls, expected)
                    self.assertEqual((outcome.status, outcome.rows), (subcalls.INCOMPLETE, tuple(rows[:150])))

    async def test_the_call_bound_ends_a_pathological_scan(self):
        # Every row fits only a page of one: a 6-row span takes 7 calls, and
        # the scan stops at the call bound, incomplete, with the rows read.
        count = 1_000
        rows, read = self.reader(count, fits={index: 1 for index in range(count)})
        outcome = await self.scan(read)
        self.assertEqual((outcome.status, outcome.pages, len(self.calls)),
                         (subcalls.INCOMPLETE, subcalls.MAX_PAGE_CALLS, subcalls.MAX_PAGE_CALLS))
        held = len(outcome.rows)
        self.assertEqual(outcome.rows, tuple(rows[:held]))
        self.assertEqual((held, sum(size == 1 for _, size in self.calls)), (247, 247))
        self.calls = []
        with patch.object(subcalls, "MAX_PAGE_CALLS", 7):
            outcome = await self.scan(read)
        self.assertEqual(self.calls, [(0, 150), (0, 30), (0, 6), (0, 1), (1, 1), (2, 1), (3, 1)])
        self.assertEqual((outcome.status, outcome.rows), (subcalls.INCOMPLETE, tuple(rows[:4])))
        # The row bound still holds a scan that steps down.
        self.calls = []
        with patch.object(subcalls, "MAX_SCAN_ROWS", 5):
            outcome = await self.scan(read)
        self.assertEqual((outcome.status, len(outcome.rows), len(self.calls)), (subcalls.INCOMPLETE, 5, 8))

    async def test_a_repeated_row_ends_the_scan_incomplete(self):
        # An entity id seen twice in one scan, in one page or across pages:
        # the upstream order moved under the scan. The rows already held are
        # kept; the repeated page adds none.
        rows = [self.row(index) for index in range(FIRST)]
        for label, pages, held in (
                ("one page", [page([rows[0], rows[1], rows[0]], total=3)], ()),
                ("across pages", [page(rows, has_more=True, total=FIRST + 1),
                                  page([rows[0]], total=FIRST + 1)], tuple(rows))):
            with self.subTest(label=label):
                reader = AsyncMock(side_effect=pages)
                outcome = await self.scan(reader)
                self.assertEqual((outcome.status, outcome.rows, outcome.pages),
                                 (subcalls.INCOMPLETE, held, len(pages)))

    async def test_the_deadline_spans_the_step_downs(self):
        rows, read = self.reader(400, fits={160: 1})
        clock = iter([0.0, 0.0, 0.0, 0.0, 61.0])
        outcome = await subcalls.scan("helper", read, query="flow", exact_match=True,
                                      monotonic=lambda: next(clock))
        # A spent deadline sends no page, also after a step-down.
        self.assertEqual(self.calls, [(0, 150), (150, 150), (150, 30)])
        self.assertEqual((outcome.status, outcome.rows), (subcalls.INCOMPLETE, tuple(rows[:150])))


class ReachabilityTests(unittest.TestCase):
    """The W3 modules reach Core only through the injected W2 session and
    the delegated route only through the injected page readers."""

    ALLOWED_IMPORTS = {
        # HAMCP-643: the engine runs the injected options reader and keeps one
        # failed-read value, so it imports the reader's result type (not its
        # reader) and ``MappingProxyType``. HAMCP-801: it runs the readers on
        # the bounded bulk pool (a leaf module), no longer ``asyncio.to_thread``.
        "engine": {"..bulk_executor", "..native_reads.options_reader", ".:config_files,configs,entities",
                   ".:core_contracts", ".reply", "__future__", "dataclasses", "json", "math", "time", "types",
                   "typing"},
        "entities": {".:core_contracts", ".:scoring", ".core_reads", ".reply", "__future__",
                     "dataclasses", "re", "types", "typing"},
        "configs": {"..entity_ids", ".:config_files", ".:core_contracts", ".:dashboards", ".:scoring",
                    ".:flow_helpers", ".core_reads",
                    ".entities", ".reply", "__future__", "asyncio", "dataclasses", "math", "re", "time",
                    "types", "typing"},
        # HAMCP-537: the entity-id probe left with the automation, script and
        # scene sub-calls, so subcalls no longer imports ..entity_ids.
        "subcalls": {".:core_contracts", ".:scoring", "__future__", "asyncio",
                     "dataclasses", "time", "types", "typing"},
        "reply": {"..errors", "..sanitization", "__future__", "dataclasses", "json", "typing"},
        "dashboards": {".:core_contracts", ".:scoring", ".:subcalls", ".core_reads", ".reply",
                       "__future__", "time", "typing"},
    }
    FORBIDDEN_CALLS = {"request", "command", "command_batch", "call_service", "send_json", "subscribe",
                       "write", "call_tool", "dispatch"}

    def tree(self, name):
        return ast.parse((PACKAGE / f"search/{name}.py").read_text(encoding="utf-8"))

    def test_imports_are_exactly_the_allowlist(self):
        for name in W3_MODULES:
            imports = set()
            for node in ast.walk(self.tree(name)):
                if isinstance(node, ast.ImportFrom):
                    if node.module is None:
                        imports.add("." * node.level + ":" + ",".join(alias.name for alias in node.names))
                    else:
                        imports.add("." * node.level + node.module)
                elif isinstance(node, ast.Import):
                    imports.update(alias.name for alias in node.names)
            self.assertEqual(imports, self.ALLOWED_IMPORTS[name], name)

    def test_no_transport_or_write_call(self):
        for name in W3_MODULES:
            for node in ast.walk(self.tree(name)):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    self.assertNotIn(node.func.attr, self.FORBIDDEN_CALLS, (name, node.lineno))
                if isinstance(node, (ast.Name, ast.Attribute)):
                    label = node.id if isinstance(node, ast.Name) else node.attr
                    self.assertNotIn(label, {"eval", "exec", "__import__", "importlib"}, name)

    def test_no_configuration_body_read_is_reachable(self):
        # S1 b+ (approved by Josh, as relayed by the architect): the delegated
        # route matches automation, script and scene bodies and scrubs them;
        # native search reads none, so no native score can carry a resolved
        # secret.
        # HAMCP-645 adds the dedicated sanitized ``scene_config`` GET
        # (``/config/scene/config/{id}``, ``list``-style tool ``get_scene_config``);
        # search never reads it (``reads_for`` below), so it is the one
        # declared command allowed to carry ``scene/config``.
        body_reads = ("automation/config", "script/config", "scene/config")
        dedicated = {c.READS["scene_config"].command, "/config/scene/config/{}"}
        trees = {name: self.tree(name) for name in (*W3_MODULES, "core_contracts", "core_reads", "scoring")}
        trees["tools/search"] = ast.parse((PACKAGE / "tools/search.py").read_text(encoding="utf-8"))
        for name, tree in trees.items():
            docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                          if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                          and node.body and isinstance(node.body[0], ast.Expr)
                          and isinstance(node.body[0].value, ast.Constant)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and type(node.value) is str and id(node) not in docstrings:
                    for read in body_reads:
                        if node.value in dedicated:
                            continue
                        self.assertNotIn(read, node.value, (name, node.lineno))
        for read in c.READS.values():
            if read.command in dedicated:
                continue
            self.assertFalse([text for text in body_reads if text in read.command], read.name)
        # ``CoreReadSession.scene_config`` is HAMCP-645's dedicated read for
        # ``get_scene_config``; search never calls it (``reads_for`` below).
        # Search scores no scene, automation or script body: none of those
        # reads is among what any search type requests.
        requested = set()
        for types in (("scene",), ("automation",), ("script",), ("helper",), ("dashboard",)):
            requested.update(configs.reads_for(configs.ConfigRequest("synthetic", False, types, 10, 0)))
        self.assertFalse({"scene_config", "automation_config", "script_config"} & requested)
        # The only native configuration scores are the storage helpers', the
        # dashboards' (HAMCP-447) and, under HAMCP-537, the automation, script
        # and scene records' (``_native_record``: a file body read by
        # config_files, or a scene's state attributes); each body is scored,
        # then dropped.
        callers = {}
        for name in W3_MODULES:
            for function in ast.walk(self.tree(name)):
                if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(function):
                    if isinstance(node, ast.Call):
                        callee = (node.func.attr if isinstance(node.func, ast.Attribute)
                                  else getattr(node.func, "id", None))
                        if callee in {"_score", "config_match_score"}:
                            callers.setdefault(callee, set()).add((name, function.name))
        self.assertEqual(callers, {"_score": {("configs", "_storage_helpers"), ("configs", "_native_record")},
                                   "config_match_score": {("configs", "_score"),
                                                          ("dashboards", "search_dashboards")}})
        reads = set()
        for size in range(1, len(configs.CONFIG_TYPES) + 1):
            for types in itertools.combinations(configs.CONFIG_TYPES, size):
                for query in ("routine", "light.kitchen"):
                    names = set(configs.reads_for(configs.ConfigRequest(query, True, types, 10, 0)))
                    # HAMCP-447: the dashboard reads only when dashboards are searched.
                    self.assertEqual(names >= {"dashboards", "dashboard_config"}, "dashboard" in types)
                    self.assertEqual(bool(names & {"dashboards", "dashboard_config"}), "dashboard" in types)
                    reads |= names
        self.assertEqual(reads, {"states", "entity_registry", "search_related", *configs._HELPER_LISTS,
                                 "dashboards", "dashboard_config", "config_entries"})

    # Design section 8.3 (HAMCP-537): the files read is confined to one module.
    FILE_OPENERS = {"open", "scandir", "listdir", "walk", "read_text", "read_bytes", "iterdir",
                    "glob", "rglob", "fdopen", "readlink"}
    ENVIRONMENT = {"environ", "environb", "getenv", "getenvb", "putenv", "unsetenv"}

    def test_config_files_is_the_only_file_reader(self):
        search = PACKAGE / "search"
        sources = {path.relative_to(PACKAGE).as_posix(): ast.parse(path.read_text(encoding="utf-8"))
                   for path in sorted(search.glob("*.py"))}
        sources["tools/search.py"] = ast.parse((PACKAGE / "tools/search.py").read_text(encoding="utf-8"))
        openers = {}
        for name, tree in sources.items():
            for node in ast.walk(tree):
                label = (node.attr if isinstance(node, ast.Attribute)
                         else node.id if isinstance(node, ast.Name) else None)
                if label in self.FILE_OPENERS:
                    openers.setdefault(name, set()).add(label)
                if label in self.ENVIRONMENT:
                    self.fail((name, node.lineno, label))
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    modules = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                               else [node.module or ""])
                    self.assertFalse([module for module in modules if "annotatedyaml" in module
                                      or module.split(".")[0] in {"pathlib", "io", "glob", "shutil"}],
                                     (name, node.lineno))
        self.assertEqual(set(openers), {"search/config_files.py"})
        self.assertLessEqual(openers["search/config_files.py"], {"open", "walk", "readlink"})

    def test_config_files_names_a_secrets_basename_only_in_its_deny_set(self):
        tree = ast.parse((PACKAGE / "search/config_files.py").read_text(encoding="utf-8"))
        docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                      if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                      and node.body and isinstance(node.body[0], ast.Expr)
                      and isinstance(node.body[0].value, ast.Constant)}
        deny = {id(constant) for node in tree.body if isinstance(node, ast.Assign)
                and [target.id for target in node.targets if isinstance(target, ast.Name)]
                in (["SECRETS_BASENAMES"], ["_SECRET_YAML"])
                for constant in ast.walk(node.value) if isinstance(constant, ast.Constant)}
        named = [node.lineno for node in ast.walk(tree)
                 if isinstance(node, ast.Constant) and type(node.value) is str
                 and id(node) not in docstrings and id(node) not in deny
                 and "secrets." in node.value.lower()]
        self.assertEqual(named, [])


class GoldenTests(World):
    async def test_an_entity_id_query_searches_both_surfaces(self):
        result = await self.go(query="light.kitchen")
        defaults = ["automation", "script", "scene", "helper"]
        expected = {
            "success": True, "query": "light.kitchen",
            "entities": [{"entity_id": "light.kitchen", "friendly_name": "Kitchen ceiling", "domain": "light",
                          "state": "on", "score": 100, "match_type": "exact_match",
                          "name": "Light.Kitchen"}],
            "entity_total_matches": 1,
            "automations": [{"entity_id": "automation.morning", "friendly_name": "Morning routine",
                             "score": result["automations"][0]["score"], "match_in_name": False,
                             "match_in_config": True, "match_in_references": True}],
            "scripts": [{"entity_id": "script.wake", "friendly_name": "Wake up", "score": 100,
                         "match_in_name": False, "match_in_config": False, "match_in_references": True,
                         "script_id": "wake"}],
            "scenes": [{"entity_id": "scene.movie", "scene_id": "movie_uid", "friendly_name": "Movie time",
                        "score": result["scenes"][0]["score"], "match_in_name": False,
                        "match_in_config": True, "match_in_references": True}],
            "helpers": [], "search_types": defaults, "config_total_matches": 3, "partial": True,
            "errors": [],
            "applied": {"search_types": defaults, "domain_filter": None, "area_filter_set": False,
                        "state_filter_set": False, "exact_match": True, "include_hidden": True,
                        "limit": 10, "offset": 0, "entity_search_ran": True, "config_search_ran": True},
            "partial_reasons": [{"reason": "not_searched", "search_type": "helper", "count": None,
                                 "code": "helper_domain_scope"}],
            "count": 4, "offset": 0, "limit": 10, "has_more": False,
            "next_offset": None, "entity_has_more": False, "entity_next_offset": None,
            "config_has_more": False, "config_next_offset": None, "search_type": "exact_match",
            "fields_withheld": 0, "fields_dropped_by_policy": 0, "upstream_warnings_replaced": 0,
        }
        self.assertEqual(result, expected)
        self.assertEqual(list(result), list(expected))
        self.assertGreaterEqual(result["automations"][0]["score"], 1)
        self.assertGreaterEqual(result["scenes"][0]["score"], 1)
        # One session; the reads this call needs, in READS order. W6b: a
        # query scores the component's joined texts (search.py 548-564).
        # S1 b+: no configuration body read.
        self.assertEqual(self.reads, [(
            "states", "area_registry", "floor_registry", "label_registry", "entity_registry",
            "device_registry", "search_related", "input_boolean_list", "input_number_list",
            "input_select_list", "input_text_list", "input_datetime_list", "input_button_list",
            "entity_registry_entries", "config_entries")])
        self.assertEqual(self.batches("search/related"),
                         [[{"type": "search/related", "item_type": "entity", "item_id": "light.kitchen"}]])
        self.assertEqual([call[2] for call in self.calls if call[0] == "rest"], ["/states"])
        # HAMCP-643: no sub-call is left; the flow helpers come from the
        # config entries read above.
        self.assertEqual(self.pages, [])
        self.assertEqual(self.config_reads, 1)

    async def test_search_entities_oracle_match_sets(self):
        # Design section 8.3 as G-d (as relayed by the architect): match sets
        # and per-record fields on a well-formed ASCII fixture, not order.
        # W6b: the substring oracle is a subset; the component route also
        # scores the area, floor, label and device texts (search.py 548-564).
        states = copy.deepcopy(self.values["states"])
        joined = {"kitchen": {("light.hall", "off", "Hall light"), ("sensor.probe", "5", "Probe reading"),
                              ("sensor.temperature", "21", "Temperature")},
                  # Garden's floor "Outside", through dev3's parent dev4.
                  "s": {("light.porch", "on", "Porch light")}}
        for query in ("light", "kitchen", "temp", "LIGHT ", "xyz", "Sensor", "s"):
            with self.subTest(query=query):
                with patch.object(compatibility, "rest", new=AsyncMock(return_value=states)):
                    oracle = json.loads(await compatibility.search_entities(query, "", 100))
                expected = {(row["entity_id"], row["state"], row["friendly_name"])
                            for row in oracle["data"]["results"]}
                self.assertFalse(oracle["data"]["truncated"])
                self.assertFalse(expected & joined.get(query, set()))
                expected |= joined.get(query, set())
                result = await self.go(query=query, limit=100, search_types=None)
                self.assertEqual({(record["entity_id"], record["state"], record["friendly_name"])
                                  for record in result["entities"]}, expected)
                self.assertEqual(result["entity_total_matches"], len(expected))


class EntityModeTests(World):
    async def test_fuzzy_reads_aliases_for_the_candidates(self):
        result = await self.go(query="veranda", exact_match=False, search_types=None)
        self.assertEqual(result["search_type"], "fuzzy_search")
        self.assertIn("light.porch", [record["entity_id"] for record in result["entities"]])
        entries = [call[1] for call in self.calls if call[0] == "command"
                   and call[1]["type"] == "config/entity_registry/get_entries"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["entity_ids"], [entity_id for entity_id, *_ in STATES])
        self.assertIn("entity_registry_entries", self.reads[0])

    async def test_include_hidden_false_drops_hidden_candidates(self):
        result = await self.go(query="hall", exact_match=False, include_hidden=False)
        self.assertNotIn("light.hall", [record["entity_id"] for record in result["entities"]])
        entries = next(call[1] for call in self.calls if call[0] == "command"
                       and call[1]["type"] == "config/entity_registry/get_entries")
        self.assertNotIn("light.hall", entries["entity_ids"])
        shown = await self.go(query="hall light")
        self.assertEqual([(r["entity_id"], r["score"]) for r in shown["entities"]],
                         [("light.hall", 100 - 20)])
        exact = await self.go(query="light.hall", include_hidden=False)
        self.assertEqual((exact["entities"], exact["entity_total_matches"]), ([], 0))

    async def test_exact_mode_reads_aliases_and_a_listing_reads_none(self):
        # W6b: the exact tier compares aliases too (search.py 548-564).
        exact = await self.go(query="veranda", search_types=None)
        self.assertEqual([(r["entity_id"], r["score"]) for r in exact["entities"]], [("light.porch", 100)])
        self.assertIn("entity_registry_entries", self.reads[-1])
        self.calls.clear()
        await self.go(domain_filter="light")
        self.assertNotIn("entity_registry_entries", self.reads[-1])
        self.assertFalse([call for call in self.calls if call[0] == "command"
                          and call[1]["type"] == "config/entity_registry/get_entries"])

    async def test_area_only_ladder(self):
        expected = [("light.kitchen", 100), ("sensor.probe", 100), ("sensor.temperature", 100),
                    ("light.hall", 80)]
        for area_filter in ("Kitchen", "kitchen", "Cookhouse", "Ground"):
            with self.subTest(area_filter=area_filter):
                result = await self.go(area_filter=area_filter)
                self.assertEqual([(r["entity_id"], r["score"]) for r in result["entities"]], expected)
                self.assertEqual({r["match_type"] for r in result["entities"]}, {"area_match"})
                self.assertEqual(result["search_type"], "area_only")
                self.assertEqual(result["fields_withheld"], 2)  # area_filter, area_names
                self.assertTrue(result["applied"]["area_filter_set"])
                self.assertFalse(result["applied"]["config_search_ran"])
                self.assertEqual((result["automations"], result["config_total_matches"]), ([], 0))
                self.assertNotIn("config_has_more", result)
        result = await self.go(area_filter="Garden")
        self.assertEqual([r["entity_id"] for r in result["entities"]], ["light.porch"])
        self.assertIn("area_registry", self.reads[-1])
        self.assertIn("device_registry", self.reads[-1])
        hidden = await self.go(area_filter="Kitchen", include_hidden=False)
        self.assertNotIn("light.hall", [r["entity_id"] for r in hidden["entities"]])

    async def test_area_only_with_no_match_withholds_the_message(self):
        result = await self.go(area_filter="Attic")
        self.assertEqual((result["entities"], result["entity_total_matches"]), ([], 0))
        self.assertEqual(result["fields_withheld"], 3)  # area_filter, area_names, message

    async def test_an_ambiguous_floor_selects_no_area(self):
        self.values["config/floor_registry/list"] = [floor("level_1", "Level 1", 1),
                                                     floor("level_2", "Level 2", 2)]
        self.values["config/area_registry/list"] = [area("kitchen", "Kitchen", [], "level_1", []),
                                                    area("garden", "Garden", [], "level_2", [])]
        result = await self.go(area_filter="Level")
        self.assertEqual(result["entities"], [])
        self.assertEqual(result["warnings"], [reply.WARNING_AMBIGUOUS_FLOOR])

    async def test_floors_are_read_but_required_only_after_an_area_miss(self):
        self.values["config/floor_registry/list"] = HomeAssistantApiError()
        result = await self.go(area_filter="Kitchen")
        self.assertEqual(len(result["entities"]), 4)
        error = await self.refused("source_unavailable", {"area_filter": "Ground"})
        self.assertEqual(error.details, {"reason": "source_unavailable", "source": "floor_registry"})

    async def test_area_filtered_query(self):
        result = await self.go(area_filter="Kitchen", query="light")
        self.assertEqual(result["search_type"], "area_filtered_query")
        ids = [r["entity_id"] for r in result["entities"]]
        self.assertIn("light.kitchen", ids)
        self.assertNotIn("light.porch", ids)
        self.assertEqual(result["warnings"], [reply.WARNING_CONFIG_SKIPPED])
        entries = next(call[1] for call in self.calls if call[0] == "command"
                       and call[1]["type"] == "config/entity_registry/get_entries")
        self.assertEqual(entries["entity_ids"],
                         ["light.kitchen", "sensor.temperature", "light.hall", "sensor.probe"])

    async def test_domain_and_state_listings(self):
        result = await self.go(domain_filter=" LIGHT ")
        self.assertEqual([(r["entity_id"], r["score"], r["match_type"]) for r in result["entities"]],
                         [("light.kitchen", 100, "domain_listing"), ("light.porch", 100, "domain_listing"),
                          ("light.hall", 80, "domain_listing")])
        self.assertEqual((result["search_type"], result["domain_filter"]), ("domain_listing", "light"))
        self.assertEqual(result["applied"]["domain_filter"], "light")
        shown = await self.go(domain_filter="light", include_hidden=False)
        self.assertEqual([r["entity_id"] for r in shown["entities"]], ["light.kitchen", "light.porch"])
        result = await self.go(state_filter="OFF", include_hidden=False)
        self.assertEqual([r["entity_id"] for r in result["entities"]],
                         ["input_boolean.guest_mode", "script.wake", "switch.fan"])
        self.assertEqual(result["search_type"], "state_listing")
        self.assertTrue(result["applied"]["state_filter_set"])
        self.assertNotIn("warnings", result)

    async def test_a_query_with_a_filter_skips_configuration_search(self):
        result = await self.go(query="kitchen", domain_filter="light")
        self.assertEqual(result["warnings"], [reply.WARNING_CONFIG_SKIPPED])
        self.assertFalse(result["applied"]["config_search_ran"])
        self.assertEqual([(r["entity_id"], r["score"]) for r in result["entities"]],
                         [("light.kitchen", 100), ("light.hall", 80)])
        self.assertNotIn("automation_config", self.reads[0])

    async def test_the_state_filter_applies_before_paging(self):
        # W6b P5: the component route filters by state before scoring and
        # paging (search.py 361-372), so totals count the filtered matches.
        for exact_match in (True, False):
            with self.subTest(exact_match=exact_match):
                unfiltered = await self.go(query="a", exact_match=exact_match, limit=100, search_types=None)
                off = [r["entity_id"] for r in unfiltered["entities"] if r["state"] == "off"]
                self.assertGreater(len(unfiltered["entities"]), len(off))
                self.assertGreater(len(off), 1)
                filtered = await self.go(query="a", exact_match=exact_match, limit=1, state_filter="OFF")
                self.assertEqual(filtered["entity_total_matches"], len(off))
                self.assertIs(filtered["entity_has_more"], True)
                self.assertEqual([r["entity_id"] for r in filtered["entities"]], off[:1])
                self.assertEqual(filtered["warnings"], [reply.WARNING_CONFIG_SKIPPED])
                self.assertEqual(filtered["fields_withheld"], 0)  # no state_filter_note
                rest = await self.go(query="a", exact_match=exact_match, limit=100, offset=1,
                                     state_filter="off")
                self.assertEqual([r["entity_id"] for r in rest["entities"]], off[1:])
        exact = await self.go(query="light", state_filter="off")
        self.assertEqual([r["entity_id"] for r in exact["entities"]], ["light.hall"])
        self.assertEqual(exact["entity_total_matches"], 1)

    async def test_enrichment_only_when_requested(self):
        plain = await self.go(query="light.kitchen")
        self.assertEqual(list(plain["entities"][0]), [*entities.RECORD_KEYS, entities.COMPOSED_NAME_FIELD])
        listing = await self.go(domain_filter="light")
        self.assertEqual(list(listing["entities"][0]), [*entities.RECORD_KEYS, entities.COMPOSED_NAME_FIELD])
        self.assertFalse({"area_registry", "floor_registry", "label_registry"} & set(self.reads[-1]))
        result = await self.go(query="temperature", result_fields=["entity_id", "area", "floor", "labels",
                                                                     "aliases"])
        self.assertEqual(result["entities"], [{"entity_id": "sensor.temperature", "area": "Kitchen",
                                               "floor": "Ground", "labels": ["Night"], "aliases": []}])
        self.assertLessEqual({"area_registry", "floor_registry", "label_registry", "device_registry",
                              "entity_registry_entries"}, set(self.reads[-1]))
        csv = await self.go(query="light.kitchen", result_fields="entity_id,labels")
        self.assertEqual(csv["entities"], [{"entity_id": "light.kitchen", "labels": ["Food"]}])

    async def test_an_unusable_enrichment_source_is_null_and_disclosed(self):
        self.values["config/area_registry/list"] = HomeAssistantApiError()
        result = await self.go(state_filter="21", result_fields=["entity_id", "area"])
        self.assertEqual(result["entities"], [{"entity_id": "sensor.temperature", "area": None}])
        self.assertEqual(reasons_of(result), {("source_unavailable", "entity", "area_registry"): 1})
        # W6b: a query scores the area name, so it needs the registry.
        error = await self.refused("source_unavailable", {"query": "temperature",
                                                           "result_fields": ["entity_id", "area"]})
        self.assertEqual(error.details, {"reason": "source_unavailable", "source": "area_registry"})

    async def test_drifted_labels_are_read_only_for_a_labels_request(self):
        # Labels another projection carries are never iterated; a labels
        # request still needs them valid.
        entry = next(row for row in self.values["config/entity_registry/list"]
                     if row["entity_id"] == "sensor.temperature")
        entry["labels"] = 7
        for fields, enrichment in ((["entity_id", "area"], {"area": "Kitchen"}),
                                   (["entity_id", "aliases"], {"aliases": []})):
            with self.subTest(fields=fields):
                result = await self.go(state_filter="21", result_fields=fields)
                self.assertEqual(result["entities"], [{"entity_id": "sensor.temperature", **enrichment}])
                self.assertEqual(reasons_of(result), {})
        for arguments in ({"state_filter": "21", "result_fields": ["entity_id", "labels"]},
                          # W6b: a query scores the label names (search.py 548-564).
                          {"query": "temperature", "result_fields": ["entity_id", "area"]}):
            with self.subTest(arguments=arguments):
                error = await self.refused("source_unavailable", arguments)
                self.assertEqual(error.details, {"reason": "source_unavailable", "source": "entity_registry"})

    async def test_drifted_device_labels_never_reach_area_enrichment(self):
        self.values["config/device_registry/list"][0]["labels"] = 7
        result = await self.go(state_filter="21", result_fields=["entity_id", "area", "name"])
        self.assertEqual(result["entities"], [{"entity_id": "sensor.temperature", "area": "Kitchen",
                                               "name": "Dev1 Sensor.Temperature"}])
        self.assertEqual(reasons_of(result), {})
        # The device rows are read valid for the area, not for the labels.
        both = await self.go(state_filter="21", result_fields=["entity_id", "area", "labels"])
        self.assertEqual(both["entities"], [{"entity_id": "sensor.temperature", "area": "Kitchen",
                                             "labels": None}])
        self.assertEqual(reasons_of(both), {("source_unavailable", "entity", "device_registry"): 1})
        # W6b: a query scores the device labels (search.py 548-564).
        error = await self.refused("source_unavailable", {"query": "temperature"})
        self.assertEqual(error.details, {"reason": "source_unavailable", "source": "device_registry"})

    async def test_membership(self):
        result = await self.go(query="downstairs", result_fields=["entity_id", "member_entity_ids"])
        self.assertEqual(result["entities"], [{"entity_id": "group.downstairs", "is_group": True,
                                               "member_entity_ids": ["light.hall", "light.kitchen"]}])
        hidden = await self.go(query="downstairs", result_fields=["entity_id", "member_entity_ids"],
                                include_hidden=False)
        # A denied member withholds the list, never just the member.
        self.assertEqual(hidden["entities"], [{"entity_id": "group.downstairs", "is_group": True}])
        # The first key whose every item is an entity id wins.
        self.values["states"].extend([
            st("group.mixed", "on", "Mixed", group_entities=["Light.Bad"], entity_id=["light.kitchen"]),
            st("group.invalid", "on", "Invalid", entity_id=["light.kitchen", "not an id"]),
        ])
        for entity_id, expected in (
            ("group.mixed", {"entity_id": "group.mixed", "is_group": True,
                             "member_entity_ids": ["light.kitchen"]}),
            ("group.invalid", {"entity_id": "group.invalid", "is_group": False}),
        ):
            with self.subTest(entity_id=entity_id):
                result = await self.go(query=entity_id, result_fields=["entity_id", "member_entity_ids"])
                self.assertEqual(result["entities"], [expected])

    async def test_the_composed_name_is_produced(self):
        # W6b P1: Core's composed name (entity_registry.py 663-682).
        result = await self.go(query="light.kitchen", result_fields=["entity_id", "name"])
        self.assertEqual(result["entities"], [{"entity_id": "light.kitchen", "name": "Light.Kitchen"}])
        self.assertNotIn("warnings", result)


class PartialSourceTests(World):
    async def test_failed_alias_reads_are_partial_in_fuzzy_mode(self):
        # G-h (as relayed by the architect): partial, never a failed read.
        self.values["config/entity_registry/get_entries"] = HomeAssistantApiError()
        result = await self.go(query="kitchen", exact_match=False, search_types=None)
        self.assertEqual(reasons_of(result)[("source_unavailable", "entity", "entity_aliases")], len(STATES))
        self.assertIn("light.kitchen", [r["entity_id"] for r in result["entities"]])
        veranda = await self.go(query="veranda", exact_match=False)
        self.assertNotIn("light.porch", [r["entity_id"] for r in veranda["entities"]])

    async def test_failed_alias_reads_are_partial_in_area_query_mode(self):
        self.values["config/entity_registry/get_entries"] = HomeAssistantApiError()
        result = await self.go(area_filter="Kitchen", query="light")
        self.assertEqual(reasons_of(result)[("source_unavailable", "entity", "entity_aliases")], 4)
        self.assertIn("light.kitchen", [r["entity_id"] for r in result["entities"]])

    async def test_one_failed_entries_chunk_counts_its_entities(self):
        self.values["states"].extend(st(f"light.l{i:03}", "on", f"Lamp {i}") for i in range(600))
        failed = []

        def first_chunk_fails(payload):
            if not failed:
                failed.append(payload["entity_ids"])
                return HomeAssistantApiError()
            return entries_reply(payload)

        self.values["config/entity_registry/get_entries"] = first_chunk_fails
        result = await self.go(query="lamp", domain_filter="light", exact_match=False)
        self.assertEqual(len(failed[0]), c.GET_ENTRIES_CHUNK)
        self.assertEqual(reasons_of(result)[("source_unavailable", "entity", "entity_aliases")],
                         c.GET_ENTRIES_CHUNK)

    async def test_malformed_state_rows_are_one_reason(self):
        # G-f: dropped rows plus kept rows with an invalid state or attributes.
        self.values["states"].extend([
            st("light.bad_state", 7, "Bad state"),
            {**st("light.bad_attributes", "on", "x"), "attributes": "not a mapping"},
            st("Light.Bad", "on", "Bad id"),
        ])
        self.values["config/entity_registry/list"].append(entity_row("light.bad_state", area_id="kitchen"))
        result = await self.go(query="bad", search_types=None)
        self.assertEqual(reasons_of(result)[("source_unavailable", None, "malformed_state_row")], 3)
        self.assertEqual(result["entities"], [])
        area_result = await self.go(area_filter="Kitchen")
        self.assertNotIn("light.bad_state", [r["entity_id"] for r in area_result["entities"]])

    async def test_an_alias_reply_for_another_read_fails_closed(self):
        for value in (ReadResult("states", c.COMPLETE, None, MappingProxyType({})), None):
            with self.subTest(value=value), \
                    patch.object(CoreReadSession, "entity_entries", AsyncMock(return_value=value)):
                error = await self.refused("source_unavailable",
                                           {"query": "kitchen", "exact_match": False, "search_types": None})
                self.assertEqual(error.details, {"reason": "source_unavailable",
                                                 "source": "entity_registry_entries"})


class SourceFailureTests(World):
    async def assertSource(self, source, arguments=None, observed=None):
        error = await self.refused("source_unavailable" if observed is None else "inventory_bound_exceeded",
                                   arguments or {"query": "light.kitchen"})
        details = {"reason": error.reason, "source": source}
        if observed is not None:
            details["observed"] = observed
        self.assertEqual(error.details, details)
        return error

    async def test_required_sources_fail_closed(self):
        self.values["states"] = HomeAssistantUnavailableError()
        await self.assertSource("states")

    async def test_entity_registry_failure_fails_closed(self):
        self.values["config/entity_registry/list"] = HomeAssistantApiError()
        await self.assertSource("entity_registry")
        await self.assertSource("entity_registry", {"query": "guest", "search_types": ["helper"]})
        await self.assertSource("entity_registry", {"query": "movie", "search_types": ["scene"]})

    async def test_registry_drift_fails_closed(self):
        self.values["config/entity_registry/list"][2]["hidden_by"] = 7
        await self.assertSource("entity_registry")

    async def test_dropped_registry_rows_fail_closed(self):
        rows = self.values["config/entity_registry/list"]
        for extra in (entity_row("light.kitchen"), "not a row", {"entity_id": 7}):
            with self.subTest(extra=extra):
                self.values["config/entity_registry/list"] = [*copy.deepcopy(rows), extra]
                await self.assertSource("entity_registry")

    async def test_an_invalid_helper_registry_name_fails_closed(self):
        rows = self.values["config/entity_registry/list"]
        next(row for row in rows if row["entity_id"] == "input_boolean.guest_mode")["name"] = 7
        await self.assertSource("entity_registry", {"query": "guest", "search_types": ["helper"]})

    async def test_an_invalid_registry_original_name_fails_closed(self):
        # HAMCP-537 (3.9): an automation, script or scene name is the
        # registry's ``original_name``; a drifted one is not scored.
        rows = self.values["config/entity_registry/list"]
        for entity_id, search_type in (("automation.morning", "automation"), ("script.wake", "script"),
                                       ("scene.movie", "scene")):
            with self.subTest(search_type=search_type):
                row = next(row for row in rows if row["entity_id"] == entity_id)
                saved, row["original_name"] = row["original_name"], 7
                await self.assertSource("entity_registry", {"query": "synthetic", "search_types": [search_type]})
                row["original_name"] = saved

    async def test_authority_and_declared_reads(self):
        self.authorized = False
        await self.assertSource("core_authority")
        self.authorized = True
        self.socket.hook = lambda command: setattr(self.core, "generation", self.core.generation + 1)
        await self.assertSource("core_authority")
        self.socket.hook = None
        original = self.factory
        self.factory = lambda reads: original(tuple(name for name in reads if name != "entity_registry"))
        await self.assertSource("core_reads")

    async def test_an_inventory_over_the_bound(self):
        self.values["states"] = [st(f"sensor.s{i:05}", "1", "S") for i in range(c.MAX_ITEMS + 1)]
        await self.assertSource("states", {"query": "kitchen", "search_types": None}, observed=c.MAX_ITEMS + 1)

    async def test_an_unexpected_exception_propagates(self):
        # Only CoreReadError is mapped. Anything else a read raises propagates
        # as itself: never a success and never a mapped SearchError.
        for method, arguments in (
                ("inventory", {"query": "light.kitchen"}),
                ("entity_entries", {"query": "veranda", "exact_match": False, "search_types": None}),
                ("batch", {"query": "light.kitchen", "search_types": ["automation"]})):
            boom = RuntimeError(MARKER)
            read = AsyncMock(side_effect=boom)
            with self.subTest(method=method), patch.object(CoreReadSession, method, read):
                with self.assertRaises(RuntimeError) as error:
                    await self.search(arguments)
                self.assertIs(error.exception, boom)
                self.assertTrue(read.await_count)


class RefusalTests(World):
    CASES = (
        ({"query": 5}, "invalid_argument", "query"),
        ({"query": "x", "unknown": 1}, "invalid_argument", None),
        ({"query": "x", "limit": True}, "invalid_argument", "limit"),
        ({"query": "x", "limit": 0}, "invalid_argument", "limit"),
        ({"query": "x", "limit": 1.0}, "invalid_argument", "limit"),
        ({"query": "x", "offset": -1}, "invalid_argument", "offset"),
        ({"query": "x", "exact_match": "yes"}, "invalid_argument", "exact_match"),
        ({"query": "x", "include_hidden": 1}, "invalid_argument", "include_hidden"),
        ({"query": "x", "include_config": None}, "invalid_argument", "include_config"),
        ({"query": "x", "group_by_domain": "false"}, "invalid_argument", "group_by_domain"),
        ({"query": "x", "per_domain_limit": "3"}, "invalid_argument", "per_domain_limit"),
        ({"query": "x", "config_time_budget": 0}, "invalid_argument", "config_time_budget"),
        ({"query": "x", "config_time_budget": 301}, "invalid_argument", "config_time_budget"),
        ({"query": "x", "config_time_budget": float("nan")}, "invalid_argument", "config_time_budget"),
        ({"query": "x", "config_time_budget": float("inf")}, "invalid_argument", "config_time_budget"),
        ({"query": "x", "config_time_budget": "5"}, "invalid_argument", "config_time_budget"),
        ({"query": "x", "config_time_budget": True}, "invalid_argument", "config_time_budget"),
        ({"query": "x", "area_filter": ["Kitchen"]}, "invalid_argument", "area_filter"),
        ({"query": "x", "search_types": []}, "empty_search_types", "search_types"),
        ({"query": "x", "search_types": ["automation", "entity"]}, "invalid_argument", "search_types"),
        ({"query": "x", "search_types": "automation,script"}, "invalid_argument", "search_types"),
        ({"query": "x", "search_types": [MARKER]}, "invalid_argument", "search_types"),
        ({"query": "x", "result_fields": []}, "empty_result_fields", "result_fields"),
        ({"query": "x", "result_fields": ["entity_id", MARKER]}, "invalid_argument", "result_fields"),
        ({"query": "x", "fields": [1]}, "invalid_argument", "fields"),
        ({}, "no_criteria", "query"),
        ({"query": "   "}, "no_criteria", "query"),
        ({"query": None, "domain_filter": " ", "search_types": ["automation"]}, "no_criteria", "query"),
        ({"domain_filter": "light", "search_types": ["automation"]}, "no_criteria", "query"),
    )

    async def test_refusals_happen_before_any_read(self):
        for arguments, reason, parameter in self.CASES:
            with self.subTest(arguments=arguments):
                error = await self.refused(reason, arguments)
                expected = {"reason": reason}
                if parameter is not None:
                    expected["parameter"] = parameter
                self.assertEqual(error.details, expected)
                self.assertEqual(error.safe_message, SearchError.MESSAGES[reason])
                self.assertNotIn(MARKER, repr(error.details) + error.safe_message)
        self.assertEqual((self.reads, self.calls), ([], []))

    async def test_a_non_mapping_and_a_non_string_key(self):
        for arguments in (["query", "x"], "query=x", None, {1: "x"}):
            with self.subTest(arguments=arguments):
                await self.refused("invalid_argument", arguments)
        self.assertEqual((self.reads, self.calls), ([], []))

    async def test_accepted_argument_forms(self):
        result = await self.go(query="routine", search_types='["automation"]')
        self.assertEqual(result["search_types"], ["automation"])
        result = await self.go(query="routine", search_types=["automation", "automation"])
        # The echo keeps the caller's list; ``applied`` shows the effective types.
        self.assertEqual(result["search_types"], ["automation", "automation"])
        self.assertEqual(result["applied"]["search_types"], ["automation"])
        self.assertEqual(result["warnings"], [reply.WARNING_ENTITY_SKIPPED])
        # HAMCP-537: automation bodies come from the configuration files; no
        # sub-call page is read for an automation-only search.
        self.assertEqual(self.pages, [])
        # A JSON list is never split on its commas.
        result = await self.go(query="light.kitchen", result_fields='["entity_id", "labels"]')
        self.assertEqual(result["entities"], [{"entity_id": "light.kitchen", "labels": ["Food"]}])
        result = await self.go(query="light.kitchen", fields='["entities"]')
        self.assertEqual(set(result) - reply.ALWAYS_KEPT, {"entities"})
        before = len(self.pages)
        await self.go(query="routine", config_time_budget=0.001, search_types=["script"])
        await self.go(query="routine", config_time_budget=300, search_types=["script"])
        self.assertEqual(self.pages[before:], [])


class ConfigTests(World):
    async def test_storage_helpers(self):
        result = await self.go(query="guest", search_types=["helper"])
        self.assertEqual([{key: record[key] for key in ("entity_id", "helper_type", "name",
                                                         "match_in_name", "match_in_references")}
                          for record in result["helpers"]],
                         [{"entity_id": "input_boolean.guest_mode", "helper_type": "input_boolean",
                           "name": "Guest toggle", "match_in_name": True, "match_in_references": False}])
        self.assertEqual(set(result["helpers"][0]), {"entity_id", "helper_type", "name", "score",
                                                     "match_in_name", "match_in_config",
                                                     "match_in_references"})
        self.assertEqual(result["entities"], [])
        self.assertEqual(result["entity_total_matches"], 0)
        self.assertNotIn("search_type", result)
        self.assertNotIn("entity_has_more", result)
        self.assertEqual(self.pages, [])

    async def test_include_config_withholds_bodies(self):
        result = await self.go(query="guest", search_types=["helper"], include_config=True)
        self.assertEqual(reasons_of(result), {("filtered", "config", "config_bodies_withheld"): 1})
        self.assertEqual(result["fields_withheld"], 1)
        self.assertNotIn("config", result["helpers"][0])
        quiet = await self.go(query="guest", search_types=["helper"])
        self.assertEqual((reasons_of(quiet), quiet["fields_withheld"]), ({}, 0))

    async def test_a_search_that_asks_for_helpers_always_says_flow_helpers_outside_the_17_are_not_searched(self):
        # HAMCP-643 check (a): the retired route flagged a custom helper entry as
        # unsearched; native cannot tell one apart, so the reply says it every time.
        scope = {"reason": "not_searched", "search_type": "helper", "count": None,
                 "code": "helper_domain_scope"}
        for label, arguments in (("helper only", {"query": "guest", "search_types": ["helper"]}),
                                 ("default types", {"query": "guest"}),
                                 ("no helper match", {"query": "zzz-no-match", "search_types": ["helper"]})):
            with self.subTest(label):
                result = await self.go(**arguments)
                self.assertIn(scope, result["partial_reasons"])
                self.assertIs(result["partial"], True)

    async def test_a_search_that_does_not_ask_for_helpers_carries_no_helper_disclosure(self):
        for types in (["automation"], ["script"], ["scene"], ["dashboard"]):
            with self.subTest(types):
                result = await self.go(query="guest", search_types=types)
                self.assertNotIn(HELPER_SCOPE, {(e["reason"], e["search_type"], e["code"])
                                                for e in result["partial_reasons"]})
        # A filter-only search reads no configuration, so no helper type is searched.
        entities = await self.go(domain_filter="light")
        self.assertNotIn(HELPER_SCOPE, {(e["reason"], e["search_type"], e["code"])
                                        for e in entities["partial_reasons"]})

    async def test_flow_helper_rows_come_from_the_config_entries(self):
        # HAMCP-643: a flow helper is a config entry of a helper integration;
        # no ha-mcp page is read; the entry's screened stored options are searched (D29 A).
        self.values["config_entries/get"] = [
            {"entry_id": "t1", "domain": "template", "title": "Guest template", "state": "loaded",
             "options": {"state": "synthetic-options-needle"}},
            {"entry_id": "h1", "domain": "hue", "title": "Guest bridge", "state": "loaded"}]
        result = await self.go(query="guest", search_types=["helper"])
        self.assertEqual(sorted(record.get("entity_id", record["name"]) for record in result["helpers"]),
                         ["Guest template", "input_boolean.guest_mode"])
        flow = next(record for record in result["helpers"] if "entity_id" not in record)
        self.assertEqual(flow, {"entry_id": "t1", "helper_type": "template", "name": "Guest template",
                                "score": flow["score"], "match_in_name": True, "match_in_config": False,
                                "match_in_references": False})
        self.assertEqual(reasons_of(result), {("not_searched", "helper", "body_not_read"): 1})
        self.assertEqual((self.pages, self.retired), ([], []))
        self.assertNotIn("synthetic-options-needle", json.dumps(result))

    def stored_options(self, **by_entry):
        entries = {key: StoredOptions(key, "template", False, False, options, False, False, 0)
                   for key, options in by_entry.items()}
        return OptionsRead("read", None, 5, 0.0, "synthetic", MappingProxyType(entries), 0)

    async def test_flow_helper_options_match_through_the_injected_reader(self):
        # HAMCP-643, D29: a flow helper matches by its screened stored options;
        # the row carries no option text, a withheld value never matches.
        self.values["config_entries/get"] = [
            {"entry_id": "t1", "domain": "template", "title": "Alpha", "state": "loaded"},
            {"entry_id": "t2", "domain": "template", "title": "Beta", "state": "loaded"}]
        read = self.stored_options(t1={"state": "synthetic-options-needle"}, t2={"api_key": WITHHELD})
        calls = []
        self.options_reader = lambda: calls.append(1) or read
        result = await self.go(query="synthetic-options-needle", search_types=["helper"])
        self.assertEqual([(r["entry_id"], r["match_in_config"], r["match_in_name"])
                          for r in result["helpers"]], [("t1", True, False)])
        self.assertEqual(reasons_of(result), {})
        self.assertNotIn("synthetic-options-needle", json.dumps(result["helpers"]))
        self.assertEqual(calls, [1])
        self.assertEqual(self.pages, [])
        quiet = await self.go(query="withheld", search_types=["helper"])
        self.assertEqual(quiet["helpers"], [])

    async def test_a_kept_flow_helper_row_counts_options_withheld(self):
        # HAMCP-643 (architect ruling, relayed): the retired route counted
        # ``options_withheld`` in ``fields_withheld`` for a kept flow row; the
        # native reply must not report 0 while the options are withheld.
        self.values["config_entries/get"] = [
            {"entry_id": "t1", "domain": "template", "title": "Alpha", "state": "loaded"},
            {"entry_id": "t2", "domain": "template", "title": "Beta", "state": "loaded"}]
        self.options_reader = lambda: self.stored_options(t1={"api_key": WITHHELD}, t2={"state": "x"})
        kept = await self.go(query="alpha", search_types=["helper"])
        self.assertEqual([r["entry_id"] for r in kept["helpers"]], ["t1"])
        self.assertEqual(kept["fields_withheld"], 1)
        none = await self.go(query="nothing-matches-here", search_types=["helper"])
        self.assertEqual((none["helpers"], none["fields_withheld"]), ([], 0))
        # A storage helper row (it has an entity_id) does not count the name.
        other = await self.go(query="alpha", search_types=["automation"])
        self.assertEqual(other["fields_withheld"], 0)

    async def test_a_numeric_query_drops_the_options_match_through_the_engine(self):
        self.values["config_entries/get"] = [
            {"entry_id": "t1", "domain": "template", "title": "Alpha", "state": "loaded"},
            {"entry_id": "t2", "domain": "template", "title": "Heater 2468", "state": "loaded"}]
        self.options_reader = lambda: self.stored_options(t1={"threshold": 2468}, t2={"threshold": 1})
        result = await self.go(query="2468", search_types=["helper"])
        self.assertEqual([(r["entry_id"], r["match_in_name"], r["match_in_config"])
                          for r in result["helpers"]], [("t2", True, False)])
        self.assertEqual(reasons_of(result), {("not_searched", "helper", "body_numeric_query"): None})
        self.assertNotIn("threshold", json.dumps(result["helpers"]))

    async def test_the_options_reader_runs_only_for_a_helper_search(self):
        calls = []
        self.options_reader = lambda: calls.append(1) or self.stored_options()
        await self.go(query="guest", search_types=["automation"])
        self.assertEqual(calls, [])

    async def test_a_failed_or_misbehaving_options_reader_is_body_source_failed(self):
        self.values["config_entries/get"] = [
            {"entry_id": "t1", "domain": "template", "title": "Guest template", "state": "loaded"}]

        def boom():
            raise RuntimeError("synthetic-options-reader-failure")

        for reader in (boom, lambda: {"not": "an OptionsRead"},
                       lambda: OptionsRead("failed", "storage_unreadable", None, None, None,
                                           MappingProxyType({}), 0)):
            with self.subTest(reader=reader):
                self.options_reader = reader
                result = await self.go(query="guest", search_types=["helper"])
                self.assertEqual(reasons_of(result), {("not_searched", "helper", "body_source_failed"): None})
                flow = next(r for r in result["helpers"] if "entity_id" not in r)
                self.assertEqual((flow["entry_id"], flow["match_in_config"]), ("t1", False))
                self.assertNotIn("synthetic-options-reader-failure", json.dumps(result))

    async def test_a_failed_config_entries_read_is_disclosed(self):
        self.values["config_entries/get"] = HomeAssistantApiError()
        result = await self.go(query="guest", search_types=["helper"])
        self.assertEqual(reasons_of(result), {("not_searched", "helper", "read_failed"): None})
        self.assertEqual([record["entity_id"] for record in result["helpers"]], ["input_boolean.guest_mode"])

    async def test_helper_lists_that_cannot_be_read(self):
        self.values["input_number/list"] = HomeAssistantApiError()
        self.values["input_boolean/list"].append({"id": "nameless", "icon": "mdi:help"})
        result = await self.go(query="guest", search_types=["helper"])
        self.assertEqual(reasons_of(result), {("not_searched", "helper", "read_failed"): None})
        self.assertEqual(len(result["helpers"]), 1)

    async def test_a_dropped_helper_row_is_counted(self):
        self.values["input_boolean/list"].append({"id": "guest_mode", "name": "Duplicate"})
        result = await self.go(query="guest", search_types=["helper"])
        self.assertEqual(reasons_of(result), {("not_searched", "helper", "read_failed"): 1})

    async def test_a_helper_with_a_drifted_field_is_skipped(self):
        # HAMCP-501 W6b: the tier scorer reads any text, so a drifted name
        # must be refused before scoring, not by a scorer error.
        self.values["input_boolean/list"].append({"id": "guest_drifted", "name": 7})
        result = await self.go(query="guest", search_types=["helper"])
        self.assertEqual(reasons_of(result), {("not_searched", "helper", "read_failed"): 1})
        self.assertEqual([helper["entity_id"] for helper in result["helpers"]], ["input_boolean.guest_mode"])




    async def test_dashboards_are_searched_natively(self):
        # HAMCP-447: the engine reads the dashboard list, then each storage
        # dashboard's configuration in one batch (the default first, the YAML
        # one never), scores each body and drops it. No dashboard sub-call.
        bodies = {None: {"views": [{"title": "Kitchen lights"}]},
                  "synthetic-board": {"views": [{"cards": [{"entity": "light.kitchen"}]}]},
                  "other-board": {"views": [{"title": "Garden"}]}}
        board = {"icon": None, "require_admin": False, "show_in_sidebar": True}
        self.values["lovelace/dashboards/list"] = [
            {**board, "id": "synthetic_board", "url_path": "synthetic-board", "mode": "storage",
             "title": "Synthetic"},
            {**board, "id": "other_board", "url_path": "other-board", "mode": "storage", "title": "Other"},
            {**board, "id": "yaml_board", "url_path": "yaml-board", "mode": "yaml", "title": "Yaml",
             "filename": "synthetic.yaml"}]
        self.values["lovelace/config"] = lambda payloads: [
            (True, copy.deepcopy(bodies[payload.get("url_path")])) for payload in payloads]
        result = await self.go(query="kitchen", search_types=["dashboard"])
        flags = {"score": 100, "match_in_config": True, "match_in_references": False}
        self.assertEqual(result["dashboards"], [
            {"url_path": "default", "title": "Default Dashboard", **flags},
            {"url_path": "synthetic-board", "title": "Synthetic", **flags}])
        self.assertEqual(result["config_total_matches"], 2)
        self.assertEqual(reasons_of(result), {("not_searched", "dashboard", "yaml_dashboards_skipped"): 1})
        self.assertEqual(self.batches("lovelace/config"), [[
            {"type": "lovelace/config"}, {"type": "lovelace/config", "url_path": "synthetic-board"},
            {"type": "lovelace/config", "url_path": "other-board"}]])
        self.assertEqual(self.pages, [])
        self.assertNotIn("Garden", json.dumps(result))
        plain = await self.go(query="kitchen", search_types=["automation"])
        self.assertNotIn("dashboards", plain)
        self.assertEqual(len(self.batches("lovelace/config")), 1)

    async def test_config_paging_and_order(self):
        result = await self.go(query="light.kitchen", limit=1, offset=1)
        self.assertEqual(result["entities"], [])
        self.assertEqual([r["entity_id"] for r in result["scripts"]], ["script.wake"])
        self.assertEqual((result["config_has_more"], result["config_next_offset"]), (True, 2))
        self.assertEqual((result["has_more"], result["next_offset"]), (True, 2))
        self.assertEqual(reasons_of(result), {("paged", "config", "more_matches"): 1})
        # HAMCP-643: flow-helper rows come from the config entries, in entry
        # id order; the highest score still comes first.
        self.values["config_entries/get"] = [
            {"entry_id": "a", "domain": "template", "title": "Kitchn lite", "state": "loaded"},
            {"entry_id": "b", "domain": "template", "title": "Kitchen light", "state": "loaded"}]
        result = await self.go(query="kitchen light", search_types=["helper"], exact_match=False)
        self.assertEqual([r["name"] for r in result["helpers"]], ["Kitchen light", "Kitchn lite"])


class NativeBodyTests(World):
    """HAMCP-537 (design sections 3.7 to 3.10, D-7): automation and script
    bodies are read from the configuration files as saved, a scene's corpus
    from its state; the retired automation, script and scene sub-calls are
    offered by every test and never read (``check_calls``)."""

    def tree(self, automations=None, scripts=None, **extra):
        """A tree over ``self.bodies`` with these lists replaced."""

        base = config_tree(self.bodies).files
        files = dict(base)
        if automations is not None:
            files["automations.yaml"] = automations if type(automations) is str else dump(automations)
        if scripts is not None:
            files["scripts.yaml"] = scripts if type(scripts) is str else dump(scripts)
        files.update(extra)
        return ConfigTree(files)

    def drop_registry(self, *entity_ids):
        self.values["config/entity_registry/list"] = [
            row for row in self.values["config/entity_registry/list"] if row["entity_id"] not in entity_ids]

    def state(self, entity_id):
        return next(row for row in self.values["states"] if row["entity_id"] == entity_id)

    async def test_rows_come_from_the_files_and_no_sub_call_is_read(self):
        result = await self.go(query="routine", search_types=["automation"])
        self.assertEqual(result["automations"], [{
            "entity_id": "automation.morning", "friendly_name": "Morning routine", "score": 100,
            "match_in_name": True, "match_in_config": True, "match_in_references": False}])
        self.assertEqual(reasons_of(result), {})
        self.assertEqual((self.pages, self.retired, self.config_reads), ([], [], 1))
        self.assertIs(self.report["config_bodies"], True)
        self.assertEqual(dict(self.report["config_files"])["mapped"], {"automation": 2})
        self.assertEqual([call[2] for call in self.calls if call[0] == "rest"], ["/states"])

    async def test_the_files_match_bodies(self):
        result = await self.go(query="switch.fan", search_types=["script"])
        self.assertEqual([(r["entity_id"], r["match_in_name"], r["match_in_config"]) for r in result["scripts"]],
                         [("script.wake", False, True)])
        # The match is the file's: a body without the target is no match.
        self.bodies["script.wake"] = {"alias": "Wake up"}
        result = await self.go(query="switch.fan", search_types=["script"])
        self.assertEqual(result["scripts"], [])

    async def test_a_numeric_body_leaf_matches(self):
        # D-2: numeric body search returns (the delegated route's numeric
        # leaves were withheld under the A'+ trigger).
        self.bodies["automation.morning"]["actions"][0]["data"] = {"brightness": 128, "transition": 2.5}
        for query in ("128", "2.5"):
            with self.subTest(query=query):
                result = await self.go(query=query, search_types=["automation"])
                self.assertEqual([(r["entity_id"], r["match_in_config"]) for r in result["automations"]],
                                 [("automation.morning", True)])
                self.assertEqual(reasons_of(result), {})

    async def test_ids_are_kept_or_filled(self):
        def ids(result, bucket, key):
            return [(record["entity_id"], record[key]) for record in result[bucket]]

        result = await self.go(query="movie", search_types=["scene"])
        self.assertEqual(ids(result, "scenes", "scene_id"), [("scene.movie", "movie_uid")])
        # A scene id the state does not carry: the registry's, else the slug.
        result = await self.go(query="other scene", search_types=["scene"])
        self.assertEqual(ids(result, "scenes", "scene_id"), [("scene.other", "hue_other")])
        self.drop_registry("scene.other")
        result = await self.go(query="other scene", search_types=["scene"])
        self.assertEqual(ids(result, "scenes", "scene_id"), [("scene.other", "other")])
        # A Home Assistant scene's state id is its id, with no registry row.
        self.values["states"].append(st("scene.created", "unknown", "Created scene",
                                        id="created_uid", entity_id=["light.hall"]))
        result = await self.go(query="created scene", search_types=["scene"])
        self.assertEqual(ids(result, "scenes", "scene_id"), [("scene.created", "created_uid")])
        # A script id: the registry's unique id (the file key), else the slug.
        result = await self.go(query="wake", search_types=["script"])
        self.assertEqual(ids(result, "scripts", "script_id"), [("script.wake", "wake")])
        for row in self.values["config/entity_registry/list"]:
            if row["entity_id"] == "script.wake":
                row["unique_id"] = "wake_up"
        self.files = self.tree(scripts={"wake_up": BODIES["script.wake"]})
        result = await self.go(query="switch.fan", search_types=["script"])
        self.assertEqual(ids(result, "scripts", "script_id"), [("script.wake", "wake_up")])
        self.drop_registry("script.wake")
        self.files = None
        result = await self.go(query="switch.fan", search_types=["script"])
        self.assertEqual(ids(result, "scripts", "script_id"), [("script.wake", "wake")])

    async def test_an_automation_maps_by_registry_then_id_attribute(self):
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual([r["entity_id"] for r in result["automations"]], ["automation.porch_lights"])
        # No registry row: the state's ``id`` attribute ties the item.
        self.drop_registry("automation.morning", "automation.porch_lights")
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual([r["entity_id"] for r in result["automations"]], ["automation.porch_lights"])
        self.assertEqual(reasons_of(result), {})
        self.assertEqual(warning_codes(result), ["entity_search_skipped"])
        # A drifted ``id`` attribute ties nothing: the entity is name-only,
        # counted, and its file item has no loaded entity.
        self.state("automation.porch_lights")["attributes"]["id"] = 1700000000002
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(result["automations"], [])
        self.assertEqual(reasons_of(result), {("not_searched", "automation", "body_not_read"): 1})
        self.assertEqual(warning_codes(result), ["entity_search_skipped", "config_files_differ"])

    async def test_a_duplicate_id_is_name_only_and_disclosed(self):
        porch = BODIES["automation.porch_lights"]
        self.files = self.tree(automations=[BODIES["automation.morning"], porch, {**porch, "alias": "Copy"}])
        result = await self.go(query="porch", search_types=["automation"])
        # Core loads one of them at most: neither is tied, and the entity
        # keeps its name match only.
        self.assertEqual([(r["entity_id"], r["match_in_name"], r["match_in_config"])
                          for r in result["automations"]], [("automation.porch_lights", True, False)])
        self.assertEqual(reasons_of(result), {("not_searched", "automation", "body_not_read"): 1})
        self.assertEqual(warning_codes(result), ["entity_search_skipped", "config_files_differ"])
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(result["automations"], [])

    async def test_an_item_with_no_loaded_entity_is_disclosed(self):
        extra = {"id": "1700000000099", "alias": "Not reloaded", "triggers": [],
                 "actions": [{"action": "light.turn_off", "target": {"entity_id": "light.hall"}}]}
        self.files = self.tree(automations=[BODIES["automation.morning"], BODIES["automation.porch_lights"],
                                            extra])
        result = await self.go(query="light.hall", search_types=["automation"])
        self.assertEqual(result["automations"], [])
        self.assertEqual(reasons_of(result), {})
        self.assertEqual(warning_codes(result), ["entity_search_skipped", "config_files_differ"])
        # A script key with no loaded entity, likewise.
        self.files = self.tree(scripts={"wake": BODIES["script.wake"], "unloaded": {"sequence": []}})
        result = await self.go(query="wake", search_types=["script"])
        self.assertEqual(warning_codes(result), ["entity_search_skipped", "config_files_differ"])
        self.assertEqual([r["entity_id"] for r in result["scripts"]], ["script.wake"])

    async def test_an_id_less_automation_maps_by_a_unique_alias(self):
        porch = {key: value for key, value in BODIES["automation.porch_lights"].items() if key != "id"}
        self.drop_registry("automation.porch_lights")
        del self.state("automation.porch_lights")["attributes"]["id"]
        self.files = self.tree(automations=[BODIES["automation.morning"], porch])
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual([r["entity_id"] for r in result["automations"]], ["automation.porch_lights"])
        self.assertEqual(reasons_of(result), {})
        # Two id-less items with the alias: neither is tied.
        self.files = self.tree(automations=[BODIES["automation.morning"], porch, dict(porch)])
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(result["automations"], [])
        self.assertEqual(reasons_of(result), {("not_searched", "automation", "body_not_read"): 1})
        self.assertEqual(dict(self.report["config_files"])["mapped"], {"automation": 1})
        self.assertEqual(warning_codes(result), ["entity_search_skipped"])

    async def test_an_entity_named_by_two_items_has_no_body(self):
        # An entity named by two items keeps its name match only (3.9);
        # neither item's body is its own.
        self.state("automation.porch_lights")["attributes"]["id"] = "1700000000003"
        porch = BODIES["automation.porch_lights"]
        self.files = self.tree(automations=[BODIES["automation.morning"], porch,
                                            {**porch, "id": "1700000000003", "triggers": []}])
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(result["automations"], [])
        self.assertEqual(reasons_of(result), {("not_searched", "automation", "body_not_read"): 1})
        self.assertEqual(dict(self.report["config_files"])["mapped"], {"automation": 3})
        # A script key by the registry and another by its slug, likewise.
        for row in self.values["config/entity_registry/list"]:
            if row["entity_id"] == "script.wake":
                row["unique_id"] = "wake_up"
        self.files = self.tree(scripts={"wake_up": BODIES["script.wake"], "wake": {"sequence": []}})
        result = await self.go(query="switch.fan", search_types=["script"])
        self.assertEqual(result["scripts"], [])
        self.assertEqual(reasons_of(result), {("not_searched", "script", "body_not_read"): 1})
        self.assertEqual(warning_codes(result), ["entity_search_skipped"])

    async def test_an_item_that_was_not_read_ties_no_body(self):
        # An include the reader skipped leaves the item unread: its entity
        # is name-only and counted, never matched on a partial body.
        porch = ('- id: "1700000000002"\n  alias: Porch lights\n'
                 '  triggers:\n  - trigger: sun\n    event: sunset\n'
                 '  actions: !include synthetic_missing_actions.yaml\n')
        self.files = self.tree(automations=dump([BODIES["automation.morning"]]) + porch)
        result = await self.go(query="porch", search_types=["automation"])
        self.assertEqual([(r["entity_id"], r["match_in_name"], r["match_in_config"])
                          for r in result["automations"]], [("automation.porch_lights", True, False)])
        self.assertEqual(reasons_of(result), {("not_searched", "automation", "body_not_read"): 1})
        self.assertEqual(dict(self.report["config_files"])["mapped"], {"automation": 2})
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(result["automations"], [])

    async def test_a_shared_name_or_id_attribute_ties_nothing(self):
        porch = {key: value for key, value in BODIES["automation.porch_lights"].items() if key != "id"}
        self.drop_registry("automation.porch_lights")
        # Two id-less loaded entities share the item's alias: neither is tied.
        del self.state("automation.porch_lights")["attributes"]["id"]
        self.values["states"].append(st("automation.porch_copy", "on", "Porch lights"))
        self.files = self.tree(automations=[BODIES["automation.morning"], porch])
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(result["automations"], [])
        self.assertEqual(reasons_of(result), {("not_searched", "automation", "body_not_read"): 2})
        self.assertEqual(warning_codes(result), ["entity_search_skipped"])
        # Two loaded entities share the item's ``id`` attribute: neither is
        # tied, and the item is disclosed.
        self.state("automation.porch_lights")["attributes"]["id"] = "1700000000002"
        self.state("automation.porch_copy")["attributes"]["id"] = "1700000000002"
        self.files = None
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(result["automations"], [])
        self.assertEqual(reasons_of(result), {("not_searched", "automation", "body_not_read"): 2})
        self.assertEqual(warning_codes(result), ["entity_search_skipped", "config_files_differ"])

    async def test_a_registry_row_ties_only_its_own_platform_and_loaded_entities(self):
        # Another platform's row with the same unique id ties nothing; the
        # item maps as if the row were absent.
        self.values["config/entity_registry/list"] += [
            entity_row("script.synthetic_other", platform="script", unique_id="1700000000002"),
            entity_row("automation.synthetic_other", platform="automation", unique_id="wake")]
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual([r["entity_id"] for r in result["automations"]], ["automation.porch_lights"])
        result = await self.go(query="switch.fan", search_types=["script"])
        self.assertEqual([r["entity_id"] for r in result["scripts"]], ["script.wake"])
        self.assertEqual(reasons_of(result), {})
        # A registry entity with no state (disabled) is not loaded: its item
        # is not counted as mapped and not disclosed as differing.
        self.values["states"] = [row for row in self.values["states"]
                                 if row["entity_id"] != "automation.porch_lights"]
        result = await self.go(query="routine", search_types=["automation"])
        self.assertEqual(dict(self.report["config_files"])["mapped"], {"automation": 1})
        self.assertEqual(warning_codes(result), ["entity_search_skipped"])

    async def test_a_withheld_script_key_is_neither_tied_nor_disclosed(self):
        # Rule K withholds a key equal to a known secret: the item cannot be
        # tied, and its key is never named, even as a differing item.
        hidden = "synthetic_hidden_key_537"
        self.secrets = (hidden,)
        self.files = self.tree(scripts={"wake": BODIES["script.wake"],
                                        hidden: {"alias": "Hidden", "sequence": []}})
        result = await self.go(query="wake", search_types=["script"])
        self.assertEqual([r["entity_id"] for r in result["scripts"]], ["script.wake"])
        self.assertEqual(warning_codes(result), ["entity_search_skipped"])
        self.assertEqual(dict(self.report["config_files"])["mapped"], {"script": 1})
        self.assertNotIn(hidden, json.dumps(result))

    async def test_the_files_are_read_off_the_event_loop(self):
        loop_thread = threading.get_ident()
        threads = []
        tree = config_tree(self.bodies)

        def reader():
            threads.append(threading.get_ident())
            return tree.read(())

        self.files = reader
        await self.go(query="routine", search_types=["automation"])
        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads[0], loop_thread)

    async def test_a_failed_files_read_is_name_only_and_disclosed(self):
        types = ["automation", "script", "scene"]
        baseline = await self.go(query="routine", search_types=types)
        for files, cause in ((failed_reader(), "mount_unavailable"), (failed_reader("deadline"), "deadline"),
                             (NO_READER, None), (self.raising_reader, "internal"),
                             (lambda: {"outcome": "read"}, "internal")):
            with self.subTest(cause=cause):
                self.files = files
                result = await self.go(query="routine", search_types=types)
                self.assertEqual(reasons_of(result), {
                    ("not_searched", "automation", "body_source_failed"): None,
                    ("not_searched", "script", "body_source_failed"): None})
                # The name tier is kept; no body match, no fallback.
                self.assertEqual([(r["entity_id"], r["match_in_name"], r["match_in_config"])
                                  for r in result["automations"]], [("automation.morning", True, False)])
                self.assertEqual(result["scenes"], baseline["scenes"])
                self.assertIs(self.report["config_bodies"], False)
                summary = dict(self.report["config_files"])
                self.assertEqual((summary["outcome"], summary.get("cause")),
                                 ("not_read", None) if cause is None else ("source_failed", cause))
                self.assertNotIn(MARKER, json.dumps(result) + json.dumps(summary, default=dict))
                result = await self.go(query="sunset", search_types=types)
                self.assertEqual(result["automations"], [])

    @staticmethod
    def raising_reader():
        raise RuntimeError(MARKER)

    async def test_scenes_follow_design_3_8(self):
        # A scene with no registry row qualifies when its ``entity_id``
        # attribute is a list of strings; its members are its corpus.
        self.values["states"].append(st("scene.created", "unknown", "Created scene",
                                        entity_id=["switch.fan", "switch.fan", "light.hall"]))
        result = await self.go(query="switch.fan", search_types=["scene"])
        self.assertEqual([(r["entity_id"], r["scene_id"], r["match_in_config"]) for r in result["scenes"]],
                         [("scene.created", "created", True)])
        # A qualifying scene with the wrong shape is name-only, counted.
        self.state("scene.movie")["attributes"]["entity_id"] = "light.kitchen"
        result = await self.go(query="movie", search_types=["scene"])
        self.assertEqual([(r["entity_id"], r["scene_id"], r["match_in_name"], r["match_in_config"])
                          for r in result["scenes"]], [("scene.movie", "movie_uid", True, False)])
        self.assertEqual(reasons_of(result), {("not_searched", "scene", "body_not_read"): 1})
        # Another integration's scene is name-only, with no code: there is
        # no body to withhold.
        self.state("scene.other")["attributes"]["entity_id"] = ["switch.fan"]
        result = await self.go(query="switch.fan", search_types=["scene"])
        self.assertEqual([r["entity_id"] for r in result["scenes"]], ["scene.created"])
        # No scene configuration is read, and no files read for scenes alone.
        self.assertEqual(self.config_reads, 0)
        self.assertNotIn("config_files", self.report)
        self.assertIs(self.report["config_bodies"], False)

    async def test_secret_names_match_and_values_never(self):
        # D-1: a !secret or !env_var reference's name is matchable; the
        # value is never read (secrets.yaml is never opened) and a value
        # equal to a known secret is withheld.
        self.secrets = (SECRET,)
        automations = (
            "- id: '1700000000001'\n"
            "  alias: Morning routine\n"
            "  actions:\n"
            "  - action: notify.notify\n"
            "    data:\n"
            "      message: !secret synthetic_note_537\n"
            "      title: !env_var SYNTHETIC_TITLE_537\n"
            f"      target: {SECRET}\n"
        )
        self.files = self.tree(automations=automations,
                               **{"secrets.yaml": "synthetic_note_537: SYNTHETIC-SECRET-VALUE-537\n"})
        for query, matched in (("synthetic_note_537", True), ("SYNTHETIC_TITLE_537", True),
                               ("SYNTHETIC-SECRET-VALUE-537", False), (SECRET, False)):
            with self.subTest(query=query):
                result = await self.go(query=query, search_types=["automation"])
                self.assertEqual([r["entity_id"] for r in result["automations"]],
                                 ["automation.morning"] if matched else [])
                # Only the caller's own query is echoed.
                shown = json.dumps({key: value for key, value in result.items() if key != "query"})
                self.assertFalse({"SYNTHETIC-SECRET-VALUE-537", SECRET} & {text for text in
                                 ("SYNTHETIC-SECRET-VALUE-537", SECRET) if text in shown})
                # Only morning is in the file; porch lights is name-only. A
                # query equal to a known secret is itself redacted.
                expected = {("not_searched", "automation", "body_not_read"): 1}
                if query == SECRET:
                    expected[("filtered", None, "sanitizer_redaction")] = 1
                self.assertEqual(reasons_of(result), expected)

    async def test_include_config_withholds_bodies(self):
        result = await self.go(query="routine", search_types=["automation"], include_config=True)
        self.assertEqual(reasons_of(result), {("filtered", "config", "config_bodies_withheld"): 1})
        self.assertEqual(result["fields_withheld"], 1)
        self.assertNotIn("config", result["automations"][0])
        self.assertEqual(self.pages, [])

    async def test_an_entity_scan_is_whole(self):
        # Every loaded automation is a row; one with no file item is
        # name-only and counted.
        extra = FIRST + 5
        self.values["states"].extend(st(f"automation.extra_{index:03}", "on", f"Extra routine {index}")
                                     for index in range(extra))
        result = await self.go(query="routine", search_types=["automation"], limit=1)
        self.assertEqual(result["config_total_matches"], extra + 1)
        self.assertEqual([record["entity_id"] for record in result["automations"]], ["automation.morning"])
        self.assertEqual(reasons_of(result), {("not_searched", "automation", "body_not_read"): extra,
                                              ("paged", "config", "more_matches"): extra})
        self.assertEqual((self.pages, self.config_reads), ([], 1))

    async def test_config_time_budget_is_validated_not_forwarded(self):
        # Changed (disclosed): no read takes a time budget, so a valid budget
        # has no effect.
        plain = await self.go(query="routine", search_types=["automation", "script"])
        for budget in (0.001, 300):
            with self.subTest(budget=budget):
                result = await self.go(query="routine", search_types=["automation", "script"],
                                       config_time_budget=budget)
                self.assertEqual({b: result[b] for b in ("automations", "scripts")},
                                 {b: plain[b] for b in ("automations", "scripts")})
                self.assertEqual(reasons_of(result), {})
        self.assertEqual(self.pages, [])
        codes = set().union(*reply.REASON_CODES.values())
        self.assertFalse({"time_budget", "not_readable"} & codes)


class GraphTests(World):
    async def test_an_unreadable_graph_is_disclosed(self):
        self.values["search/related"] = HomeAssistantApiError()
        result = await self.go(query="light.kitchen")
        self.assertEqual(reasons_of(result), {("not_searched", "config", "graph_unavailable"): None})
        self.assertEqual(result["scripts"], [])
        self.assertFalse(any(r["match_in_references"] for r in result["automations"]))

    async def test_graph_drift_is_unavailable(self):
        for related in ({"automation": ["script.wake"]}, {"automation": "automation.morning"},
                        {"script": ["script.Wake"]}):
            with self.subTest(related=related):
                with patch.dict(RELATED, {"light.kitchen": related}):
                    result = await self.go(query="light.kitchen")
                self.assertEqual(reasons_of(result)[("not_searched", "config", "graph_unavailable")], None)
                self.assertEqual(result["scripts"], [])

    async def test_a_graph_only_scene_takes_its_registry_id(self):
        # A scene the graph names but no corpus matches: its id is the
        # registry's unique id, else its slug.
        with patch.dict(RELATED, {"light.kitchen": {"scene": ["scene.other"]}}):
            result = await self.go(query="light.kitchen", search_types=["scene"])
            other = [(r["scene_id"], r["match_in_config"], r["match_in_references"])
                     for r in result["scenes"] if r["entity_id"] == "scene.other"]
            self.assertEqual(other, [("hue_other", False, True)])
            self.values["config/entity_registry/list"] = [
                row for row in self.values["config/entity_registry/list"]
                if row["entity_id"] != "scene.other"]
            result = await self.go(query="light.kitchen", search_types=["scene"])
            other = [r["scene_id"] for r in result["scenes"] if r["entity_id"] == "scene.other"]
            self.assertEqual(other, ["other"])

    async def test_a_non_ascii_entity_id_query_is_never_sent(self):
        result = await self.go(query="light.k٣")
        self.assertEqual(reasons_of(result), {("not_searched", "config", "graph_unavailable"): None})
        self.assertEqual(self.batches("search/related"), [])

    async def test_the_graph_needs_an_entity_id_shaped_query(self):
        result = await self.go(query="kitchen")
        self.assertNotIn("search_related", self.reads[0])
        self.assertEqual(self.batches("search/related"), [])
        self.assertNotIn(("not_searched", "config", "graph_unavailable"), reasons_of(result))
        await self.go(query="light.kitchen", search_types=["helper"])
        self.assertNotIn("search_related", self.reads[-1])


class ReplyTests(World):
    async def test_fields_projection(self):
        result = await self.go(query="light.kitchen", fields=["entities"])
        self.assertEqual(set(result) - reply.ALWAYS_KEPT, {"entities"})
        # HAMCP-558: the count covers every record on the page, shown or not.
        self.assertEqual(result["count"], 4)
        self.assertEqual(result["config_total_matches"], 3)
        csv = await self.go(query="light.kitchen", fields="entities,scripts")
        self.assertEqual(set(csv) - reply.ALWAYS_KEPT, {"entities", "scripts"})
        self.assertEqual(csv["count"], 4)

    async def test_the_count_does_not_depend_on_fields(self):
        """HAMCP-558: a projection hides buckets; it never changes the count."""

        whole = await self.go(query="light.kitchen")
        rows = sum(len(value) for key, value in whole.items() if key in (reply.ENTITY_BUCKET, *reply.CONFIG_BUCKETS))
        self.assertEqual(whole["count"], rows)
        for fields in (["entities"], ["scripts"], "entities,scripts", ["scenes"], []):
            with self.subTest(fields=fields):
                projected = await self.go(query="light.kitchen", fields=fields)
                for key in ("count", "has_more", "next_offset"):
                    self.assertEqual(projected[key], whole[key])

    async def test_the_response_budget_pages(self):
        self.values["states"].extend(st(f"sensor.s{i:03}", "1", f"Sensor number {i}") for i in range(200))
        budget = 6_000
        with patch.object(engine, "build_reply", functools.partial(reply.build_reply, budget=budget)):
            result = await self.go(domain_filter="sensor", limit=200)
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=True)), budget)
        kept = len(result["entities"])
        self.assertGreater(kept, 0)
        self.assertEqual((result["entity_has_more"], result["entity_next_offset"]), (True, kept))
        total = result["entity_total_matches"]
        self.assertEqual(total, 204)  # 4 fixture sensors + 200
        self.assertEqual(reasons_of(result), {("paged", "entity", "response_budget"): total - kept})
        # Records stop with the margin still free, not at the edge.
        self.assertLessEqual(reply._size(result) + reply.FIT_MARGIN_BYTES // 2, budget)

    async def test_the_first_record_is_admitted_without_the_margin(self):
        full = await self.go(domain_filter="switch")
        self.assertEqual(len(full["entities"]), 1)
        budget = reply._size(full) + reply.FIT_MARGIN_BYTES // 2
        with patch.object(engine, "build_reply", functools.partial(reply.build_reply, budget=budget)):
            result = await self.go(domain_filter="switch")
        self.assertEqual(result, full)

    async def test_long_lists_are_capped_and_disclosed(self):
        members = [f"light.member_{index:04}" for index in range(1_200)]
        self.values["states"].append(st("group.big", "on", "Big group", entity_id=members))
        result = await self.go(query="group.big", result_fields=["entity_id", "member_entity_ids"])
        record = result["entities"][0]
        kept = record["member_entity_ids"]
        self.assertLess(len(kept), len(members))
        self.assertEqual(kept, sorted(members)[:len(kept)])
        self.assertLessEqual(reply._size(record), reply.RECORD_BUDGET_BYTES)
        self.assertEqual(reasons_of(result)[("truncated", "entity", "record_lists")], len(members) - len(kept))

    async def test_long_strings_are_truncated_and_disclosed(self):
        self.values["states"][0]["attributes"]["friendly_name"] = "Kitchen " + "y" * 300
        result = await self.go(query="light.kitchen", search_types=None)
        self.assertLess(len(result["entities"][0]["friendly_name"]), 300)
        self.assertEqual(reasons_of(result)[("truncated", "entity", "record_strings")], 1)
        long_query = await self.go(query="z" * 1_100, search_types=["automation"])
        self.assertLess(len(long_query["query"]), 1_100)
        self.assertEqual(reasons_of(long_query), {("truncated", None, "query_echo"): 1})

    async def test_known_secrets_are_redacted(self):
        self.values["states"][0]["attributes"]["friendly_name"] = f"Kitchen {SECRET}"
        self.secrets = (SECRET,)
        result = await self.go(query="light.kitchen", search_types=None)
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertEqual(reasons_of(result), {("filtered", None, "sanitizer_redaction"): 1})

    async def test_a_sanitizer_failure_withholds_the_reply(self):
        def failed(value, **kwargs):
            # The value passes through: only the failed flag can withhold it.
            return SimpleNamespace(failed_closed=True, value=value, redacted_field_count=0,
                                   truncated_field_count=0)

        nothing = SimpleNamespace(failed_closed=True, value=None, redacted_field_count=0,
                                  truncated_field_count=0)
        for patched in ({"side_effect": failed}, {"return_value": nothing}):
            with self.subTest(patched=list(patched)), patch.object(reply, "sanitize_untrusted_data", **patched):
                error = await self.refused("sanitization_failed", {"query": "light.kitchen"})
            self.assertEqual(error.details, {"reason": "sanitization_failed"})

    async def test_the_final_pass_withholds_a_reply_it_would_change(self):
        # The final pass, over the assembled reply, is the only one with no
        # string limit. It must change nothing; a change withholds the reply.
        real = reply.sanitize_untrusted_data
        final: list = []

        def final_pass(change):
            def sanitize(value, *, max_string, **kwargs):
                out = real(value, max_string=max_string, **kwargs)
                if max_string is not None:
                    return out
                final.append(value)
                return dataclasses.replace(out, **change)
            return sanitize

        with patch.object(reply, "sanitize_untrusted_data", side_effect=final_pass({})):
            result = await self.go(query="light.kitchen")
        self.assertEqual(final, [result])
        for change in ({"failed_closed": True}, {"redacted_field_count": 1}, {"truncated_field_count": 1},
                       {"value": {**result, "query": MARKER}}):
            final.clear()
            with self.subTest(change=list(change)), \
                    patch.object(reply, "sanitize_untrusted_data", side_effect=final_pass(change)):
                error = await self.refused("sanitization_failed", {"query": "light.kitchen"})
            self.assertEqual(error.details, {"reason": "sanitization_failed"})
            self.assertEqual(len(final), 1)

    async def test_group_by_domain_is_withheld(self):
        result = await self.go(query="light.kitchen", group_by_domain=True)
        self.assertEqual(result["fields_withheld"], 1)
        self.assertNotIn("by_domain", result)


class SearchErrorTests(unittest.TestCase):
    """The refusal details carry closed values only (design section 5.3)."""

    def test_details_are_closed(self):
        self.assertEqual(SearchError("invalid_argument", parameter="limit").details,
                         {"reason": "invalid_argument", "parameter": "limit"})
        self.assertEqual(SearchError("source_unavailable", source="states", observed=3).details,
                         {"reason": "source_unavailable", "source": "states", "observed": 3})
        for kwargs in ({"parameter": MARKER}, {"source": f"{MARKER} x"}, {"source": 7},
                       {"observed": -1}, {"observed": True}, {"observed": 1.0}, {"observed": "3"}):
            with self.subTest(kwargs=kwargs):
                error = SearchError("invalid_argument", **kwargs)
                self.assertEqual(error.details, {"reason": "invalid_argument"})
                self.assertNotIn(MARKER, repr(error.details) + error.safe_message)

    def test_an_unknown_reason_is_sanitization_failed(self):
        error = SearchError(MARKER)
        self.assertEqual((error.reason, error.details), ("sanitization_failed", {"reason": "sanitization_failed"}))
        self.assertEqual(error.safe_message, SearchError.MESSAGES["sanitization_failed"])


if __name__ == "__main__":
    unittest.main()
