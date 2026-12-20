"""HAMCP-809 (2.19.0 A2 g, h): add-on options classifier, bounds and plan checks.

Design: A1 section 7 (D102b). A value is shown, or may be written, only with
positive evidence (E1 boolean, E2 published non-device select, E3 reviewed
entry at an exact version) and no veto (password format, credential name,
secret reference, screened value). These tests drive
``providers/addon_options.py`` directly with synthetic fixtures; the gateway
and service paths are in ``test_hamcp809_addon_options_service.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.providers import addon_options as o  # noqa: E402
from ha_mcp_engineering.providers.addon_options import (  # noqa: E402
    INDEX,
    FieldEntry,
    OptionsRefusal,
)


SLUG = "core_vlc"
VERSION = "1.2.0"
# Synthetic sentinels: never real secrets and never added to secret_set,
# so only the classifier keeps them out of every output.
SENTINEL = "synthetic-hamcp809-withheld-sentinel"


def node(name, kind, **extra):
    item = {"name": name, "type": kind}
    item.update(extra)
    return item


def entry(path, kind, *, fmt=None, multiple=False, versions=(VERSION,),
          mode="read_write", slug=SLUG):
    return FieldEntry(
        slug=slug, path=tuple(path), type=kind, format=fmt, multiple=multiple,
        versions=tuple(versions), mode=mode, reason="synthetic reviewed field",
    )


def classify(options, schema, *, entries=(), version=VERSION):
    o.check_bounds(options, schema)
    return o.classify(SLUG, version, options, schema, entries=entries)


def shown_paths(result):
    return [item["path"] for item in result.shown_entries()]


def withheld(result):
    return {
        json.dumps(item["path"]): (item["state"], item["reason"])
        for item in result.withheld
    }


class ClassifierTests(unittest.TestCase):
    """T1."""

    def test_controls_stay_shown(self):
        schema = [
            node("verbose", "boolean"),
            node("log_level", "select", options=["debug", "info"]),
            node("host", "string"),
            node("port", "integer"),
        ]
        entries = (entry(["host"], "string"), entry(["port"], "integer"))
        result = classify(
            {"verbose": True, "log_level": "info", "host": "vlc.local", "port": 4212},
            schema, entries=entries,
        )
        self.assertEqual(
            shown_paths(result), [["host"], ["log_level"], ["port"], ["verbose"]]
        )
        self.assertTrue(all(item["writable"] for item in result.shown))
        self.assertEqual(result.withheld, [])

    def test_a_string_or_integer_without_an_entry_needs_review(self):
        # str and match, int and port are one UI type: no type is evidence.
        schema = [
            node("channel", "string"), node("volume", "integer"),
            node("count", "float"),
        ]
        result = classify(
            {"channel": SENTINEL, "volume": 1234, "count": 1.5}, schema
        )
        self.assertEqual(result.shown, [])
        self.assertEqual(
            set(withheld(result).values()), {("set", "needs_review")}
        )

    def test_password_format_with_an_innocent_name(self):
        schema = [node("display", "string", format="password")]
        result = classify(
            {"display": SENTINEL}, schema, entries=(entry(["display"], "string", fmt="password"),)
        )
        self.assertEqual(withheld(result), {'["display"]': ("set", "password_type")})

    def test_credential_names_are_vetoed_even_with_evidence(self):
        names = [
            ["mqtt_password"], ["mqttPassword"], ["mqttpassword"], ["MQTTPass"],
            ["SSLKey"], ["ApiKey"], ["ssl_key"], ["userPin2"],
        ]
        for path in names:
            with self.subTest(path=path):
                schema = [node(path[0], "boolean")]
                result = classify({path[0]: True}, schema)
                self.assertEqual(
                    withheld(result), {json.dumps(path): ("set", "credential_name")}
                )

    def test_nested_credential_names_are_vetoed(self):
        schema = [
            node("auth", "schema", schema=[node("token", "boolean")]),
            node("items", "schema", multiple=True, schema=[
                node("networkKey", "boolean"),
                node("matter", "schema", schema=[node("code", "boolean")]),
            ]),
        ]
        options = {
            "auth": {"token": True},
            "items": [{"networkKey": False, "matter": {"code": True}}],
        }
        result = classify(options, schema)
        self.assertEqual(
            withheld(result),
            {
                '["auth", "token"]': ("set", "credential_name"),
                '["items", 0, "networkKey"]': ("set", "credential_name"),
                '["items", 0, "matter", "code"]': ("set", "credential_name"),
            },
        )

    def test_a_numeric_credential_is_withheld(self):
        schema = [node("pin", "integer"), node("level", "integer")]
        result = classify({"pin": 1234, "level": 5}, schema)
        self.assertEqual(
            withheld(result),
            {'["level"]': ("set", "needs_review"), '["pin"]': ("set", "credential_name")},
        )

    def test_screened_strings_are_withheld_with_an_entry(self):
        values = [
            "mqtt://u:p@broker", "https://tok@host", "https://host/x?a=1",
            "https://host/x#frag", "http://[::1", "-----BEGIN " + "PRIVATE KEY-----",
        ]
        for value in values:
            with self.subTest(value=value):
                schema = [node("server", "string")]
                result = classify(
                    {"server": value}, schema, entries=(entry(["server"], "string"),)
                )
                self.assertEqual(
                    withheld(result), {'["server"]': ("set", "value_screened")}
                )

    def test_a_plain_url_with_an_entry_is_shown(self):
        schema = [node("server", "string", format="url")]
        result = classify(
            {"server": "https://media.example/stream"}, schema,
            entries=(entry(["server"], "string", fmt="url"),),
        )
        self.assertEqual(shown_paths(result), [["server"]])

    def test_device_selects_need_an_entry(self):
        schema = [node("device", "select", options=["/dev/ttyUSB0", "/dev/ttyACM0"])]
        for value in ("/dev/ttyUSB0", "/dev/ttyS9"):
            with self.subTest(value=value):
                result = classify({"device": value}, schema)
                self.assertEqual(
                    withheld(result), {'["device"]': ("set", "needs_review")}
                )

    def test_a_select_value_outside_its_choices_is_withheld(self):
        schema = [node("log_level", "select", options=["debug", "info"])]
        result = classify({"log_level": "trace"}, schema)
        self.assertEqual(
            withheld(result), {'["log_level"]': ("set", "needs_review")}
        )

    def test_secret_references_and_states(self):
        schema = [
            node("flag", "boolean"), node("label", "string"),
            node("note", "string"), node("empty", "string"),
        ]
        entries = (
            entry(["label"], "string"), entry(["note"], "string"),
            entry(["empty"], "string"),
        )
        options = {
            "flag": "!secret synthetic_flag",
            "label": "!SECRET synthetic_label",
            "note": "  !secret synthetic_note",
            "empty": "",
        }
        result = classify(options, schema, entries=entries)
        self.assertEqual(
            withheld(result),
            {
                '["flag"]': ("reference", "secret_reference"),
                '["label"]': ("reference", "secret_reference"),
                '["note"]': ("reference", "secret_reference"),
            },
        )
        self.assertEqual(shown_paths(result), [["empty"]])

    def test_unset_values_are_withheld_as_unset(self):
        schema = [node("label", "string")]
        result = classify({"label": None}, schema)
        self.assertEqual(withheld(result), {'["label"]': ("unset", "needs_review")})

    def test_a_known_secret_value_is_screened(self):
        from ha_mcp_engineering import secret_set

        known = "synthetic-hamcp809-known-secret-value"
        secret_set.configure([known])
        self.addCleanup(secret_set.reset)
        self.assertTrue(secret_set.contains(known))
        schema = [node("label", "string")]
        result = classify(
            {"label": known}, schema, entries=(entry(["label"], "string"),)
        )
        self.assertEqual(withheld(result), {'["label"]': ("set", "value_screened")})

    def test_unknown_types_and_schema_unavailable(self):
        result = classify({"thing": 1}, [node("thing", "bogus")])
        self.assertEqual(withheld(result), {'["thing"]': ("set", "unknown_type")})
        self.assertTrue(result.unknown_type)
        absent = classify({"a": SENTINEL, "b": {"c": 1}}, None)
        self.assertEqual(absent.withheld, [])
        self.assertEqual(absent.unnamed, {"schema_unavailable": 2})
        self.assertFalse(absent.schema_available)

    def test_e3_matching_is_exact(self):
        schema = [
            node("items", "schema", multiple=True, schema=[node("label", "string")]),
            node("map", "schema", schema=[node("*", "string")]),
            node("tags", "string", multiple=True),
        ]
        options = {"items": [{"label": "a"}], "map": {"*": "b"}, "tags": ["c"]}
        entries = (
            entry(["items", INDEX, "label"], "string"),
            entry(["map", INDEX], "string"),
            entry(["tags", INDEX], "string", multiple=False),
        )
        result = classify(options, schema, entries=entries)
        self.assertEqual(shown_paths(result), [["items", 0, "label"]])
        self.assertEqual(
            withheld(result),
            {
                '["map", "*"]': ("set", "needs_review"),
                '["tags", 0]': ("set", "entry_type_changed"),
            },
        )

    def test_an_unreviewed_version_is_withheld_and_unwritable(self):
        # A1-R2-01: the same field and value at a version not listed.
        schema = [node("host", "string")]
        entries = (entry(["host"], "string", versions=("1.1.0",)),)
        result = classify({"host": "vlc.local"}, schema, entries=entries, version=VERSION)
        self.assertEqual(
            withheld(result), {'["host"]': ("set", "entry_version_unreviewed")}
        )
        with self.assertRaises(OptionsRefusal) as caught:
            o.plan_changes(
                SLUG, VERSION, {"host": "vlc.local"}, schema, result,
                [{"path": ["host"], "value": "vlc2.local"}], entries=entries,
            )
        self.assertEqual(caught.exception.code, "path_withheld")
        listed = classify({"host": "vlc.local"}, schema, entries=entries, version="1.1.0")
        self.assertEqual(shown_paths(listed), [["host"]])

    def test_value_type_mismatch(self):
        cases = [
            (node("flag", "boolean"), "true", ()),
            (node("count", "integer"), True, (entry(["count"], "integer"),)),
            (node("count", "integer"), "1", (entry(["count"], "integer"),)),
            (node("label", "string"), 5, (entry(["label"], "string"),)),
        ]
        for schema_node, value, entries in cases:
            with self.subTest(node=schema_node, value=value):
                result = classify(
                    {schema_node["name"]: value}, [schema_node], entries=entries
                )
                self.assertEqual(
                    list(withheld(result).values()), [("set", "value_type_mismatch")]
                )

    def test_an_entry_never_overrides_a_veto(self):
        schema = [node("api_key", "string")]
        result = classify(
            {"api_key": "plain"}, schema, entries=(entry(["api_key"], "string"),)
        )
        self.assertEqual(
            withheld(result), {'["api_key"]': ("set", "credential_name")}
        )

    def test_reason_precedence(self):
        self.assertEqual(o.REASONS[0], "shape_mismatch")
        self.assertEqual(o.REASONS[-1], "needs_review")
        # A password-format field with a credential name reports the format.
        schema = [node("password", "string", format="password")]
        result = classify({"password": "!secret x"}, schema)
        self.assertEqual(
            withheld(result), {'["password"]': ("reference", "password_type")}
        )


class WithheldValueTests(unittest.TestCase):
    """T2 and T4 at the module boundary."""

    def test_no_withheld_value_or_name_reaches_the_read_output(self):
        schema = [
            node("password", "string"), node("verbose", "boolean"),
            node("nested", "schema", schema=[node("label", "string")]),
        ]
        options = {
            "password": SENTINEL, "verbose": True, "nested": {"label": SENTINEL},
            "stored_only_" + SENTINEL: SENTINEL,
        }
        result = classify(options, schema)
        rendered = json.dumps(result.output())
        self.assertNotIn(SENTINEL, rendered)
        self.assertIn('"password"', rendered)  # the name is a path entry
        self.assertEqual(result.output()["options_withheld_unnamed"], {"not_in_schema": 1})
        self.assertEqual(
            result.output()["options_shown"], [{"path": ["verbose"], "value": True}]
        )
        self.assertNotIn(SENTINEL, json.dumps(result.withheld_state_map()))

    def test_digests_never_carry_values_and_track_withheld_changes(self):
        schema = [node("password", "string"), node("verbose", "boolean")]
        before = classify({"password": SENTINEL, "verbose": True}, schema)
        same = classify({"password": SENTINEL, "verbose": False}, schema)
        moved = classify({"password": SENTINEL + "x", "verbose": True}, schema)
        self.assertEqual(before.withheld_digest(), same.withheld_digest())
        self.assertNotEqual(before.withheld_digest(), moved.withheld_digest())
        self.assertEqual(
            before.withheld_state_map(), moved.withheld_state_map()
        )
        self.assertNotIn(SENTINEL, before.withheld_digest())
        self.assertNotEqual(
            o.full_digest({"a": {}}), o.full_digest({"a": []})
        )

    def test_names_are_never_json_keys_in_a_plan(self):
        schema = [node("password", "string"), node("verbose", "boolean")]
        options = {"password": SENTINEL, "verbose": True}
        result = classify(options, schema)
        planned = o.plan_changes(
            SLUG, VERSION, options, schema, result,
            [{"path": ["verbose"], "value": False}],
        )
        record = {
            "changes": [change.as_dict() for change in planned.changes],
            "withheld": result.withheld_state_map(),
        }
        text = json.dumps(record)
        self.assertNotIn(SENTINEL, text)
        self.assertNotIn('"password":', text)


class BoundsTests(unittest.TestCase):
    """T12 (module checks before any walk)."""

    def assert_bounded(self, options, schema=None):
        with self.assertRaises(OptionsRefusal) as caught:
            o.check_bounds(options, schema if schema is not None else [])
        self.assertEqual(caught.exception.code, "options_bounds_exceeded")

    def test_each_bound(self):
        self.assert_bounded({f"k{i}": True for i in range(201)})
        deep: dict = {"leaf": True}
        for _ in range(8):
            deep = {"d": deep}
        self.assert_bounded(deep)
        self.assert_bounded({"k": "x" * 1025})
        self.assert_bounded({"k" * 129: True})
        self.assert_bounded({f"k{i}": "x" * 1000 for i in range(70)})
        self.assert_bounded({}, [node(f"n{i}", "boolean") for i in range(401)])
        self.assert_bounded({}, [node("n" * 129, "boolean")])
        nested = [node("leaf", "boolean")]
        for _ in range(8):
            nested = [node("d", "schema", schema=nested)]
        self.assert_bounded({}, nested)

    def test_within_bounds(self):
        o.check_bounds({f"k{i}": True for i in range(200)}, [])
        deep: dict = {"leaf": True}
        for _ in range(7):
            deep = {"d": deep}
        o.check_bounds(deep, [])
        o.check_bounds({"k": "x" * 1024, "k" * 128: True}, None)
        nested = [node("leaf", "boolean")]
        for _ in range(7):
            nested = [node("d", "schema", schema=nested)]
        o.check_bounds({}, nested)

    def test_invalid_shapes(self):
        for options in ([], "x", {"k": float("nan")}):
            with self.subTest(options=options):
                with self.assertRaises(OptionsRefusal) as caught:
                    o.check_bounds(options, [])
                self.assertEqual(caught.exception.code, "supervisor_response_invalid")
        with self.assertRaises(OptionsRefusal) as caught:
            o.check_bounds({}, [{"type": "boolean"}])
        self.assertEqual(caught.exception.code, "supervisor_response_invalid")

    def test_many_withheld_paths_are_named_then_counted(self):
        schema = [node(f"secret{i:03d}", "boolean") for i in range(101)]
        result = classify({f"secret{i:03d}": True for i in range(101)}, schema)
        output = result.output()
        self.assertEqual(len(output["options_withheld"]), 100)
        self.assertEqual(output["options_withheld_overflow"], {"credential_name": 1})

    def test_withheld_names_share_the_output_byte_bound(self):
        # A1-05: 100 deeply nested withheld names would pass the count bound
        # but not the bytes; past the bytes a name becomes a count.
        prefix = [f"{level}" + "p" * 127 for level in range(6)]
        leaves = [f"secret{i:03d}" + "s" * 119 for i in range(100)]
        schema = [node(name, "boolean") for name in leaves]
        options: dict = {name: True for name in leaves}
        for name in reversed(prefix):
            schema = [node(name, "schema", schema=schema)]
            options = {name: options}
        result = classify(options, schema)
        self.assertEqual(len(result.withheld), 100)
        output = result.output()
        self.assertLessEqual(len(o.canonical(output)), o.OPTIONS_OUTPUT_BYTES)
        named = len(output["options_withheld"])
        self.assertGreater(named, 0)
        self.assertLess(named, 100)
        self.assertEqual(
            sum(output["options_withheld_overflow"].values()), 100 - named
        )
        self.assertIs(output["truncated"], True)
        self.assertNotIn(SENTINEL, json.dumps(output))

    def test_withheld_within_the_bound_is_not_truncated(self):
        schema = [node(f"secret{i:03d}", "boolean") for i in range(101)]
        output = classify({f"secret{i:03d}": True for i in range(101)}, schema).output()
        self.assertIs(output["truncated"], False)

    def test_repeated_names_at_two_depths_are_distinct_paths(self):
        schema = [
            node("verbose", "boolean"),
            node("inner", "schema", schema=[node("verbose", "boolean")]),
        ]
        result = classify({"verbose": True, "inner": {"verbose": False}}, schema)
        self.assertEqual(shown_paths(result), [["inner", "verbose"], ["verbose"]])

    def test_a_shape_mismatch_is_withheld_and_refuses_every_write(self):
        schema = [
            node("verbose", "boolean"),
            node("inner", "schema", schema=[node("flag", "boolean")]),
        ]
        options = {"verbose": True, "inner": [SENTINEL]}
        result = classify(options, schema)
        self.assertTrue(result.shape_mismatch)
        self.assertEqual(withheld(result), {'["inner"]': ("set", "shape_mismatch")})
        with self.assertRaises(OptionsRefusal) as caught:
            o.plan_changes(
                SLUG, VERSION, options, schema, result,
                [{"path": ["verbose"], "value": False}],
            )
        self.assertEqual(caught.exception.code, "shape_mismatch")

    def test_mismatch_paths_name_only_schema_paths(self):
        nodes = o.parse_schema([node("verbose", "boolean")])
        named, unnamed = o.mismatch_paths(
            {"verbose": True}, {"verbose": False, "stored_" + SENTINEL: 1}, nodes
        )
        self.assertEqual(named, [["verbose"]])
        self.assertEqual(unnamed, 1)


class PlanRefusalTests(unittest.TestCase):
    """T3 (local refusals), T5 (preservation), T20 shape."""

    SCHEMA = [
        node("verbose", "boolean"),
        node("log_level", "select", options=["debug", "info", "warning"]),
        node("count", "integer", lengthMin=1, lengthMax=10),
        node("ratio", "float"),
        node("label", "string", lengthMin=2, lengthMax=8),
        node("password", "string"),
        node("tags", "string", multiple=True),
        node("inner", "schema", schema=[node("flag", "boolean")]),
    ]
    ENTRIES = (
        entry(["count"], "integer"), entry(["ratio"], "float"),
        entry(["label"], "string"), entry(["tags", INDEX], "string", multiple=True),
    )

    def options(self, **changes):
        base = {
            "verbose": True, "log_level": "info", "count": 3, "ratio": 0.5,
            "label": "abc", "password": SENTINEL, "tags": ["a", "b"],
            "inner": {"flag": False},
        }
        base.update(changes)
        return base

    def plan(self, changes, options=None, schema=None, entries=None):
        options = self.options() if options is None else options
        schema = self.SCHEMA if schema is None else schema
        entries = self.ENTRIES if entries is None else entries
        result = classify(options, schema, entries=entries)
        return o.plan_changes(
            SLUG, VERSION, options, schema, result, changes, entries=entries
        )

    def assert_refused(self, code, changes, **kwargs):
        with self.assertRaises(OptionsRefusal) as caught:
            self.plan(changes, **kwargs)
        self.assertEqual(caught.exception.code, code, changes)
        return caught.exception

    def test_positive_plan(self):
        planned = self.plan([
            {"path": ["verbose"], "value": False},
            {"path": ["log_level"], "value": "debug"},
            {"path": ["count"], "value": 5},
            {"path": ["tags", 1], "value": "c"},
            {"path": ["inner", "flag"], "value": True},
        ])
        self.assertEqual(
            [change.as_dict() for change in planned.changes],
            [
                {"path": ["count"], "before": 3, "after": 5},
                {"path": ["inner", "flag"], "before": False, "after": True},
                {"path": ["log_level"], "before": "info", "after": "debug"},
                {"path": ["tags", 1], "before": "b", "after": "c"},
                {"path": ["verbose"], "before": True, "after": False},
            ],
        )
        self.assertEqual(planned.candidate["password"], SENTINEL)
        self.assertEqual(planned.candidate["tags"], ["a", "c"])

    def test_structural_refusals(self):
        cases = [
            ("changes_invalid", "verbose"),
            ("changes_empty", []),
            ("too_many_changes", [{"path": ["verbose"], "value": False}] * 33),
            ("duplicate_path", [{"path": ["verbose"], "value": False}] * 2),
            ("overlapping_paths", [
                {"path": ["inner"], "value": True},
                {"path": ["inner", "flag"], "value": True},
            ]),
            ("changes_invalid", [{"path": ["verbose"], "value": False, "x": 1}]),
            ("changes_invalid", [{"path": [], "value": False}]),
            ("changes_invalid", [{"path": [0], "value": False}]),
            ("index_invalid", [{"path": ["tags", True], "value": "a"}]),
            ("index_invalid", [{"path": ["tags", 1.0], "value": "a"}]),
            ("unset_key", [{"path": ["verbose"], "value": None}]),
            ("value_invalid", [{"path": ["verbose"], "value": [True]}]),
            ("value_invalid", [{"path": ["ratio"], "value": float("nan")}]),
            ("options_bounds_exceeded", [{"path": ["label"], "value": "x" * 1025}]),
        ]
        for code, changes in cases:
            with self.subTest(code=code, changes=changes):
                self.assert_refused(code, changes)

    def test_path_refusals(self):
        cases = [
            ("not_in_schema", [{"path": ["unknown"], "value": True}]),
            ("path_not_leaf", [{"path": ["inner"], "value": True}]),
            ("path_not_leaf", [{"path": ["tags"], "value": "a"}]),
            ("index_invalid", [{"path": ["tags", -1], "value": "a"}]),
            ("index_invalid", [{"path": ["tags", 2], "value": "a"}]),
            ("index_invalid", [{"path": ["verbose", 0], "value": True}]),
            ("path_withheld", [{"path": ["password"], "value": "x"}]),
        ]
        for code, changes in cases:
            with self.subTest(code=code, changes=changes):
                self.assert_refused(code, changes)

    def test_an_unset_key_is_refused(self):
        options = self.options()
        del options["label"]
        self.assert_refused("unset_key", [{"path": ["label"], "value": "abc"}], options=options)
        self.assert_refused(
            "unset_key", [{"path": ["label"], "value": "abc"}],
            options=self.options(label=None),
        )

    def test_a_read_only_entry_refuses(self):
        entries = (entry(["label"], "string", mode="read"),)
        self.assert_refused(
            "path_read_only", [{"path": ["label"], "value": "abcd"}], entries=entries
        )

    def test_a_proposed_value_failing_o1_is_refused(self):
        # ``tags`` has no length bounds, so only the O1 check can refuse.
        self.assert_refused(
            "value_withheld", [{"path": ["tags", 0], "value": "!secret pw"}]
        )
        self.assert_refused(
            "value_withheld", [{"path": ["tags", 0], "value": "https://u@h"}]
        )
        self.assert_refused(
            "not_in_choices", [{"path": ["log_level"], "value": "trace"}]
        )

    def test_local_value_diagnostics(self):
        cases = [
            ("type_mismatch", ["count"], True),
            ("type_mismatch", ["count"], 1.0),
            ("type_mismatch", ["verbose"], 1),
            ("type_mismatch", ["ratio"], 1),
            ("type_mismatch", ["label"], 5),
            ("value_out_of_range", ["count"], 11),
            ("value_out_of_range", ["count"], 0),
            ("length_out_of_range", ["label"], "a"),
            ("length_out_of_range", ["label"], "abcdefghi"),
            ("no_change", ["count"], 3),
            ("no_change", ["verbose"], True),
        ]
        for code, path, value in cases:
            with self.subTest(code=code, path=path, value=value):
                self.assert_refused(code, [{"path": path, "value": value}])

    def test_schema_less_and_mismatched_apps_refuse(self):
        self.assert_refused(
            "schema_unavailable", [{"path": ["verbose"], "value": False}],
            schema=None,
        ) if False else None
        options = {"verbose": True}
        result = o.classify(SLUG, VERSION, options, None)
        with self.assertRaises(OptionsRefusal) as caught:
            o.plan_changes(
                SLUG, VERSION, options, None, result,
                [{"path": ["verbose"], "value": False}],
            )
        self.assertEqual(caught.exception.code, "schema_unavailable")
        unknown = [node("verbose", "boolean"), node("odd", "bogus")]
        options = {"verbose": True, "odd": 1}
        result = classify(options, unknown)
        with self.assertRaises(OptionsRefusal) as caught:
            o.plan_changes(
                SLUG, VERSION, options, unknown, result,
                [{"path": ["verbose"], "value": False}],
            )
        self.assertEqual(caught.exception.code, "unknown_type")

    def test_preservation_refuses_any_key_supervisor_would_drop(self):
        cases = {
            "root": ({"stray": 1}, self.SCHEMA),
            "nested": ({"inner": {"flag": False, "stray": 1}}, self.SCHEMA),
            "list_element": (
                {"items": [{"flag": True}, {"flag": False, "stray": 1}]},
                [*self.SCHEMA, node("items", "schema", multiple=True,
                                    schema=[node("flag", "boolean")])],
            ),
        }
        for name, (extra, schema) in cases.items():
            with self.subTest(case=name):
                options = self.options(**extra)
                before = json.dumps(options, sort_keys=True)
                refusal = self.assert_refused(
                    "would_drop_keys", [{"path": ["verbose"], "value": False}],
                    options=options, schema=schema,
                )
                self.assertEqual(refusal.count, 1)
                self.assertEqual(json.dumps(options, sort_keys=True), before)

    def test_preservation_counts_a_node_with_an_unparseable_type(self):
        self.assertEqual(
            o.drops_keys({"verbose": True, "odd": 1},
                         [node("verbose", "boolean"), node("odd", "bogus")]),
            1,
        )
        self.assertEqual(o.drops_keys({"verbose": True}, [node("verbose", "boolean")]), 0)

    def test_apply_changes_substitutes_only_the_planned_values(self):
        planned = self.plan([{"path": ["tags", 0], "value": "z"}])
        current = self.options(label="xyz")
        body = o.apply_changes(current, [change.as_dict() for change in planned.changes])
        self.assertEqual(body["tags"], ["z", "b"])
        self.assertEqual(body["label"], "xyz")
        self.assertEqual(body["password"], SENTINEL)
        self.assertEqual(current["tags"], ["a", "b"])


class ReviewBoundTests(unittest.TestCase):
    """A2-R1-03: a change the approval page would cut is refused, not cut.

    The page shows a field name in 160 characters and a value in 500. Two
    long paths sharing a 160-character prefix would look the same there.
    """

    LONG = "k" * 70
    EDGE = ("a" * 73, "b" * 72)  # options["a…"]["b…"] is exactly 160
    SCHEMA = [
        *PlanRefusalTests.SCHEMA,
        node("note", "string"),
        node(LONG, "schema", schema=[
            node(LONG, "schema", schema=[
                node("first_leaf", "boolean"), node("second_leaf", "boolean"),
            ]),
        ]),
        node(EDGE[0], "schema", schema=[node(EDGE[1], "boolean")]),
    ]
    ENTRIES = (*PlanRefusalTests.ENTRIES, entry(["note"], "string"))
    assert_refused = PlanRefusalTests.assert_refused

    def options(self, **changes):
        base = PlanRefusalTests.options(self)
        base.update({
            "note": "short",
            self.LONG: {self.LONG: {"first_leaf": False, "second_leaf": False}},
            self.EDGE[0]: {self.EDGE[1]: False},
        })
        base.update(changes)
        return base

    def plan(self, changes, options=None, schema=None, entries=None):
        return PlanRefusalTests.plan(
            self, changes, options=options,
            schema=self.SCHEMA if schema is None else schema,
            entries=self.ENTRIES if entries is None else entries,
        )

    def test_paths_past_the_field_bound_are_refused_and_named(self):
        for leaf in ("first_leaf", "second_leaf"):
            path = [self.LONG, self.LONG, leaf]
            with self.subTest(leaf=leaf):
                self.assertGreater(len(o.review_field_name(path)), 160)
                refusal = self.assert_refused(
                    "review_too_long", [{"path": path, "value": True}]
                )
                self.assertEqual(refusal.as_dict(), {"code": "review_too_long", "path": path})

    def test_values_past_the_value_bound_are_refused(self):
        cases = {
            "after": ({}, "x" * 499),
            "before": ({"note": "y" * 499}, "short again"),
        }
        for name, (extra, value) in cases.items():
            with self.subTest(case=name):
                self.assert_refused(
                    "review_too_long", [{"path": ["note"], "value": value}],
                    options=self.options(**extra),
                )

    def test_a_change_that_fits_exactly_is_planned(self):
        path = list(self.EDGE)
        self.assertEqual(len(o.review_field_name(path)), 160)
        planned = self.plan([
            {"path": path, "value": True},
            {"path": ["note"], "value": "z" * 498},
        ])
        self.assertEqual(len(o.review_value_text(planned.changes[1].after)), 500)
        self.assertEqual(
            [change.path for change in planned.changes], [path, ["note"]]
        )


# Texts the approval page would show like another text (A2-R1-03).
UNREPRESENTABLE = {
    "zero_width_space": "zone\u200ba",
    "zero_width_non_joiner": "zone\u200ca",
    "bidi_override": "zone\u202ea",
    "c1_control": "zone\x85a",
    "private_use": "zone\ue000a",
    "unassigned": "zone\u0378a",
    "lone_surrogate": "zone\ud800a",
    "line_separator": "zone\u2028a",
    "no_break_space": "zone\u00a0a",
    "ideographic_space": "zone\u3000a",
    "space_run": "zone  a",
    "variation_selector": "zone\ufe0fa",
    "hangul_filler": "zone\u3164a",
    "braille_blank": "zone\u2800a",
    "decomposed_accent": "zone\u0301a",
}
# Texts JSON shows distinctly: escapes, quotes and single spaces survive.
REPRESENTABLE = (
    "zone a", " zone", "zone ", "zone\na", "zone\\na", "zone\ta",
    'zone"a', "zon\u00e9", "zone",
)


class ReviewRepresentationTests(unittest.TestCase):
    """A2-R1-03: a change the approval page would show like another is refused.

    The page turns every category C character into one replacement mark and
    HTML collapses space runs, so ``zone\u200ba`` and ``zone\u200ca`` look
    the same. Planning refuses such a path, before value or after value; the
    service tests prove distinctness through the real renderer.
    """

    SCHEMA = [
        *PlanRefusalTests.SCHEMA,
        node("note", "string"),
        *(node(text, "boolean") for text in UNREPRESENTABLE.values()),
        *(node(text, "boolean") for text in REPRESENTABLE),
    ]
    ENTRIES = (*PlanRefusalTests.ENTRIES, entry(["note"], "string"))
    assert_refused = PlanRefusalTests.assert_refused

    def options(self, **changes):
        base = PlanRefusalTests.options(self)
        base["note"] = "short"
        for text in (*UNREPRESENTABLE.values(), *REPRESENTABLE):
            base[text] = False
        base.update(changes)
        return base

    def plan(self, changes, options=None, schema=None, entries=None):
        return PlanRefusalTests.plan(
            self, changes, options=options,
            schema=self.SCHEMA if schema is None else schema,
            entries=self.ENTRIES if entries is None else entries,
        )

    def test_each_unrepresentable_text_is_refused_as_path_before_and_after(self):
        for name, text in UNREPRESENTABLE.items():
            with self.subTest(case=name, at="path"):
                refusal = self.assert_refused(
                    "review_unrepresentable", [{"path": [text], "value": True}]
                )
                self.assertEqual(refusal.path, [text])
            with self.subTest(case=name, at="after"):
                self.assert_refused(
                    "review_unrepresentable", [{"path": ["note"], "value": text}]
                )
            with self.subTest(case=name, at="before"):
                self.assert_refused(
                    "review_unrepresentable", [{"path": ["note"], "value": "plain"}],
                    options=self.options(note=text),
                )

    def test_representable_texts_plan_and_stay_distinct(self):
        planned = self.plan([
            *({"path": [text], "value": True} for text in REPRESENTABLE),
        ])
        fields = [o.review_field_name(change.path) for change in planned.changes]
        self.assertEqual(len(set(fields)), len(REPRESENTABLE))
        for text in REPRESENTABLE:
            with self.subTest(value=text):
                planned = self.plan([{"path": ["note"], "value": text}])
                self.assertTrue(o.review_representable(o.review_value_text(text)))
                self.assertEqual(planned.changes[0].after, text)
        shown = {o.review_value_text(text) for text in REPRESENTABLE}
        self.assertEqual(len(shown), len(REPRESENTABLE))

    def test_a_too_long_text_is_refused_for_length_first(self):
        self.assert_refused(
            "review_too_long",
            [{"path": ["note"], "value": "\u200b" * 499}],
        )

    def test_one_refused_change_refuses_the_whole_plan(self):
        self.assert_refused("review_unrepresentable", [
            {"path": ["verbose"], "value": False},
            {"path": ["note"], "value": UNREPRESENTABLE["zero_width_space"]},
        ])


class UnchangedValuePreservationTests(unittest.TestCase):
    """A2-R1-06: Supervisor validates and stores the whole options dict.

    ``vol.Coerce(int)`` turns a stored ``"03"`` into ``3`` and
    ``vol.Boolean()`` turns ``"true"`` into ``True``, so a replacement that
    changes one value could rewrite another one. A plan refuses, before any
    request, when an unchanged value is not already in the form Supervisor
    stores. A secret reference is kept as written (``resolve_secrets=False``)
    and passes.
    """

    SCHEMA = [
        *PlanRefusalTests.SCHEMA,
        node("ports", "integer", multiple=True),
        node("servers", "schema", multiple=True, schema=[node("port", "integer")]),
        node("nested", "schema", schema=[node("level", "integer")]),
        node("token", "string"),
    ]

    def options(self, **changes):
        base = PlanRefusalTests.options(self)
        base.update({
            "ports": [80, 443], "servers": [{"port": 8080}], "nested": {"level": 2},
            "token": "!secret synthetic_token",
        })
        base.update(changes)
        return base

    ENTRIES = PlanRefusalTests.ENTRIES
    plan = PlanRefusalTests.plan
    assert_refused = PlanRefusalTests.assert_refused
    CHANGE = [{"path": ["verbose"], "value": False}]

    def test_a_coercible_unchanged_value_refuses_the_plan(self):
        cases = {
            "root_integer": ({"count": "03"}, ["count"]),
            "root_boolean": ({"inner": {"flag": "true"}}, ["inner", "flag"]),
            "root_float_from_int": ({"ratio": 1}, ["ratio"]),
            "string_from_int": ({"label": 5}, ["label"]),
            "nested": ({"nested": {"level": "2"}}, ["nested", "level"]),
            "list": ({"ports": [80, "443"]}, ["ports", 1]),
            "list_of_dicts": ({"servers": [{"port": 8080}, {"port": "81"}]}, ["servers", 1, "port"]),
            "bool_in_integer": ({"count": True}, ["count"]),
        }
        for name, (extra, path) in cases.items():
            with self.subTest(case=name):
                options = self.options(**extra)
                before = json.dumps(options, sort_keys=True)
                refusal = self.assert_refused("coercion_change", self.CHANGE, options=options)
                self.assertEqual(refusal.path, path)
                self.assertEqual(json.dumps(options, sort_keys=True), before)

    def test_a_withheld_coercible_value_is_refused_without_its_value(self):
        options = self.options(password=12345)
        refusal = self.assert_refused("coercion_change", self.CHANGE, options=options)
        self.assertEqual(refusal.as_dict(), {"code": "coercion_change", "path": ["password"]})

    def test_stored_forms_and_secret_references_pass(self):
        planned = self.plan(self.CHANGE)
        self.assertEqual(planned.candidate["token"], "!secret synthetic_token")
        self.assertEqual(planned.candidate["ports"], [80, 443])
        self.assertEqual([c.as_dict() for c in planned.changes],
                         [{"path": ["verbose"], "before": True, "after": False}])

    def test_the_check_is_on_the_whole_candidate(self):
        self.assertIsNone(o.coerced_path(self.options(), self.SCHEMA))
        self.assertEqual(o.coerced_path(self.options(count="3"), self.SCHEMA), ["count"])


class LocalValueCheckTests(unittest.TestCase):
    """O5: the coercion rule, behind the shape check's finite-float rule."""

    def test_a_value_the_supervisor_would_coerce_differently_is_refused(self):
        # plan_changes refuses a non-finite float first (value_invalid), so
        # only a direct call reaches this rule: NaN passes the type and range
        # checks (it compares false to both bounds) and float(NaN) != NaN.
        nodes = o.parse_schema([node("ratio", "float", lengthMin=0, lengthMax=1)])
        with self.assertRaises(OptionsRefusal) as caught:
            o._local_value_check(nodes["ratio"], float("nan"))
        self.assertEqual(caught.exception.code, "coercion_change")
        o._local_value_check(nodes["ratio"], 0.5)


class PasswordCheckTests(unittest.TestCase):
    """T13 mapping (the gateway tests send the validate POST)."""

    def test_closed_values(self):
        self.assertEqual(o.password_check_result(True), "match_found")
        self.assertEqual(o.password_check_result(None), "failed_enforced")
        self.assertEqual(o.password_check_result(False), "no_match_or_not_checked")


class RegistryTests(unittest.TestCase):
    """T16."""

    def test_the_shipped_registry_is_valid(self):
        self.assertEqual(o.registry_problems(o.REVIEWED_FIELDS), [])

    def test_bad_entries_are_refused(self):
        cases = {
            "vetoed": entry(["SSLKey"], "string"),
            "vetoed_format": entry(["display"], "string", fmt="password"),
            "versions": entry(["host"], "string", versions=()),
            "versions_range": entry(["host"], "string", versions=(">=1.0",)),
            "mode": entry(["host"], "string", mode="write"),
            "type": entry(["host"], "schema"),
            "path": entry([], "string"),
        }
        for name, item in cases.items():
            with self.subTest(case=name):
                self.assertIn(name.split("_")[0], o.registry_problems([item]))
        self.assertEqual(o.registry_problems([entry(["host"], "string")]), [])


if __name__ == "__main__":
    unittest.main()
