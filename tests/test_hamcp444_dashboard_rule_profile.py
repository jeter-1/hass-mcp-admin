"""Frontend 20261028.4/.8 rule profile and its exact Core map (HAMCP-444).

Synthetic cases only. Each class covers every carrier of one rule, so a rule
changed at one site cannot silently differ at a sibling site. Source and line
provenance is in docs/evidence/dashboard-analysis-source-review.json.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))
from ha_mcp_engineering.dashboard_analysis import contracts as c
from ha_mcp_engineering.dashboard_analysis import rules
from ha_mcp_engineering.dashboard_analysis import models
from ha_mcp_engineering.dashboard_analysis.models import validate_projection
from ha_mcp_engineering.dashboard_analysis.provider import _freeze, project_inventory

PROFILE = "a67b691a451e0b3fc469679b07158f963a61842c"  # frontend 20261028.4, pinned by Core 2026.11.0
LATER = "1ea5f1ab4f487eee3e4042099d3bc8806e0c68fa"    # frontend 20261028.8, pinned by Core 2026.11.3
MAPPED = {"2026.11.0": PROFILE, "2026.11.3": LATER}


class _VersionText(str):
    pass


# Releases older than every listed Core, near-miss spellings and non-strings: no
# reviewed profile applies, so the defaults stay off (source_gate_pending).
UNMAPPED = ("2026.9.4", "2026.10.1", "2026.10.3", "2025.12.9", "2026.11", "2026.11.3.0", "2026.11.03",
            "2026.011.3", " 2026.11.3", "2026.11.3 ", "2026.11.3\n", "v2026.11.3", "2026.11.3b0",
            "2026.11.0rc1", "", None, 2026.11, ["2026.11.3"], ("2026.11.3",), b"2026.11.3",
            _VersionText("2026.11.3"))
# The unmapped releases a report header can carry (the header's own version check is stricter).
HEADER_SAFE_UNMAPPED = ("2026.9.4", "2026.10.1", "2026.10.3", "2025.12.9")
# Newer than a listed Core and not listed itself: the newest listed release at or
# below it supplies the frontend, and the basis says so (HAMCP-603, O9).
FALLBACK = {"2026.11.1": ("2026.11.0", PROFILE), "2026.11.2": ("2026.11.0", PROFILE),
            "2026.11.4": ("2026.11.3", LATER), "2026.11.10": ("2026.11.3", LATER),
            "2026.12.0": ("2026.11.3", LATER), "2027.1.0": ("2026.11.3", LATER)}
# Every rule whose control exists only through a reviewed built-in default.
DEFAULT_RULES = {"button_default", "tile_default", "tile_icon_default", "row_default",
                 "entities_helper", "entities_service", "entities_header"}
MISSING = object()


def scan(config, version="2026.11.3", **kwargs):
    result = rules.scan(config, "sha256:" + "a" * 64, project_inventory("states", []),
                        project_inventory("registry", []), core_version=version, **kwargs)
    validate_projection({"model": c.MODEL, "requested_path": "home", "canonical_path": "home"}, result["items"])
    for item in result["items"]:
        node = config
        for key in item["pointer"].split("/")[1:]:
            node = node[int(key)] if type(node) is list else node[key]
    return result


def view(*cards):
    return {"views": [{"cards": list(cards)}]}


def of(result, kind, **fields):
    return [x for x in result["items"] if x["kind"] == kind and all(x.get(k) == v for k, v in fields.items())]


HOST = {"type": "button", "entity": "light.synthetic_host"}
# Every carrier of a visibility condition, with the pointer of the condition.
CARRIERS = {
    "card_visibility": (lambda cond: view({**HOST, "visibility": [cond]}), "/views/0/cards/0/visibility/0"),
    "conditional_card": (lambda cond: view({"type": "conditional", "conditions": [cond], "card": HOST}),
                         "/views/0/cards/0/conditions/0"),
    "section_visibility": (lambda cond: {"views": [{"type": "sections", "sections": [
        {"type": "grid", "visibility": [cond], "cards": [HOST]}]}]}, "/views/0/sections/0/visibility/0"),
    "logical_child": (lambda cond: view({"type": "conditional", "card": HOST,
        "conditions": [{"condition": "and", "conditions": [cond]}]}), "/views/0/cards/0/conditions/0/conditions/0"),
}


class FrontendMapTests(unittest.TestCase):
    def test_map_names_exactly_the_two_reviewed_core_releases(self):
        self.assertEqual(dict(rules.FRONTEND_BY_CORE), MAPPED)
        self.assertEqual(rules.PROFILE_COMMIT, PROFILE)
        with self.assertRaises(TypeError):
            rules.FRONTEND_BY_CORE["2026.11.1"] = PROFILE
        # The retired single-release gate leaves no name to import.
        for name in ("CORE_VERSION", "FRONTEND_COMMIT"):
            self.assertFalse(hasattr(rules, name), name)

    def test_mapped_core_selects_its_own_frontend_and_default_rules(self):
        for version, commit in MAPPED.items():
            with self.subTest(version=version):
                self.assertEqual(rules.frontend_profile(version), (commit, True))

    def test_a_core_older_than_every_listed_release_reports_the_profile_commit_with_default_rules_off(self):
        for version in UNMAPPED:
            with self.subTest(version=version):
                self.assertEqual(rules.frontend_profile(version), (PROFILE, False))
                self.assertEqual(rules.frontend_profile_basis(version), (PROFILE, False, "none_reviewed", None))

    def test_a_newer_core_uses_the_newest_listed_release_at_or_below_it_and_says_so(self):
        for version, (listed, commit) in FALLBACK.items():
            with self.subTest(version=version):
                self.assertEqual(rules.frontend_profile(version), (commit, True))
                self.assertEqual(rules.frontend_profile_basis(version),
                                 (commit, True, "newest_reviewed_at_or_below", listed))

    def test_a_listed_core_reports_the_exact_basis(self):
        for version, commit in MAPPED.items():
            with self.subTest(version=version):
                self.assertEqual(rules.frontend_profile_basis(version), (commit, True, "exact", version))

    def test_the_fallback_never_reaches_a_release_below_the_oldest_listed(self):
        oldest = min(rules.FRONTEND_BY_CORE, key=rules._release)
        self.assertEqual(oldest, "2026.11.0")
        for version in ("2026.10.99", "2026.9.9", "2025.12.0", "2026.1.0"):
            with self.subTest(version=version):
                self.assertEqual(rules.frontend_profile_basis(version)[1:], (False, "none_reviewed", None))

    def test_every_default_site_follows_the_map(self):
        config = view(
            {"type": "button", "entity": "light.synthetic_button"},
            {"type": "tile", "entity": "light.synthetic_tile"},
            {"type": "entities", "title": "synthetic", "entities": [
                "sensor.synthetic_row", "light.synthetic_member_a", "light.synthetic_member_b",
                {"entity": "input_number.synthetic_helper"},
                {"type": "call-service", "name": "synthetic", "action": "light.turn_on",
                 "data": {"entity_id": "light.synthetic_member_a"}}]},
            {"type": "button", "entity": "light.synthetic_explicit", "tap_action": {"action": "toggle"}})
        explicit = "/views/0/cards/3/tap_action"
        sites = set()
        for version in MAPPED:
            with self.subTest(version=version):
                result = scan(config, version)
                defaults = [x for x in result["items"] if x["kind"] == "control" and x["rule_id"] in DEFAULT_RULES]
                self.assertEqual({x["rule_id"] for x in defaults}, DEFAULT_RULES)
                self.assertEqual(of(result, "coverage_gap", reason="source_gate_pending"), [])
                self.assertEqual(len(of(result, "control", pointer=explicit, rule_id="explicit_action")), 1)
                sites = {x["pointer"] for x in defaults}
        self.assertEqual(len(sites), 9)
        for version in UNMAPPED:
            with self.subTest(version=version):
                result = scan(config, version)
                self.assertEqual([x for x in result["items"] if x.get("rule_id") in DEFAULT_RULES], [])
                gated = of(result, "coverage_gap", reason="source_gate_pending")
                self.assertEqual({x["pointer"] for x in gated}, sites)
                self.assertEqual(len(gated), len(sites))
                self.assertEqual(len(of(result, "control", pointer=explicit, rule_id="explicit_action")), 1)
                self.assertEqual(result["coverage"]["controls"], "partial")
        for version in FALLBACK:
            with self.subTest(version=version, basis="newest_reviewed_at_or_below"):
                result = scan(config, version)
                defaults = [x for x in result["items"] if x["kind"] == "control" and x["rule_id"] in DEFAULT_RULES]
                self.assertEqual({x["rule_id"] for x in defaults}, DEFAULT_RULES)
                self.assertEqual({x["pointer"] for x in defaults}, sites)
                self.assertEqual(of(result, "coverage_gap", reason="source_gate_pending"), [])


class ReportHeaderTests(unittest.TestCase):
    UPSTREAM = {"upstream_authority_hash": "sha256:" + "2" * 64, "upstream_contract": "sha256:" + "3" * 64,
                "upstream_image_digest": "sha256:" + "4" * 64, "upstream_source_commit": "5" * 40,
                "upstream_version": "9.9.9", "upstream_protocol": "2099-01-01"}
    TRANSPORT = {"requests": 1, "bytes": 1, "logical_reads": 3, "retries": 0,
                 "native_auth_requests": 1, "native_auth_frames": 2}

    def header(self, version):
        dashboard = {"configuration": view({"type": "button", "entity": "light.synthetic"}),
                     "config_hash": "0" * 16, "engineering_config_hash": "sha256:" + "a" * 64}
        inventories = {"states": project_inventory("states", []), "registry": project_inventory("registry", [])}
        report = _freeze("home", dashboard, inventories, [], (1, version, "sha256:" + "1" * 64, "synthetic"),
                         self.UPSTREAM, "2099-01-01T00:00:00Z", "2099-01-01T00:00:01Z", self.TRANSPORT, ())
        header = json.loads(report.header)
        validate_projection(header, [json.loads(item) for item in report.items])
        return header

    def test_mapped_core_reports_its_own_frontend_commit(self):
        for version, commit in MAPPED.items():
            with self.subTest(version=version):
                header = self.header(version)
                self.assertEqual((header["core_version"], header["frontend_commit"]), (version, commit))
                self.assertTrue(header["default_rules_applicable"])
                self.assertEqual(header["coverage"]["controls"], "complete")

    def test_unmapped_core_reports_the_profile_commit_and_no_defaults(self):
        for version in ("2026.9.4", "2026.10.1"):
            with self.subTest(version=version):
                header = self.header(version)
                self.assertEqual((header["core_version"], header["frontend_commit"]), (version, PROFILE))
                self.assertFalse(header["default_rules_applicable"])
                self.assertEqual(header["coverage"]["controls"], "partial")

    def test_a_newer_unlisted_core_reports_the_frontend_of_the_newest_listed_release_below_it(self):
        for version, (_, commit) in FALLBACK.items():
            with self.subTest(version=version):
                header = self.header(version)
                self.assertEqual((header["core_version"], header["frontend_commit"]), (version, commit))
                self.assertTrue(header["default_rules_applicable"])
                self.assertEqual(header["coverage"]["controls"], "complete")

    def test_the_header_states_the_frontend_profile_basis_and_the_listed_core_used(self):
        cases = [(version, "exact", version) for version in MAPPED]
        cases += [(version, "newest_reviewed_at_or_below", listed) for version, (listed, _) in FALLBACK.items()]
        cases += [(version, "none_reviewed", None) for version in HEADER_SAFE_UNMAPPED]
        for version, basis, listed in cases:
            with self.subTest(version=version):
                header = self.header(version)
                self.assertEqual((header["frontend_profile_basis"], header["frontend_profile_core"]), (basis, listed))

    def test_the_basis_matches_the_frontend_profile_function(self):
        for version in (*MAPPED, *FALLBACK, *HEADER_SAFE_UNMAPPED):
            with self.subTest(version=version):
                _, _, basis, listed = rules.frontend_profile_basis(version)
                header = self.header(version)
                self.assertEqual((header["frontend_profile_basis"], header["frontend_profile_core"]), (basis, listed))


class ReportHeaderValidationTests(unittest.TestCase):
    def valid(self, **extra):
        return {"model": c.MODEL, "requested_path": "home", "canonical_path": "home", **extra}

    def check(self, header):
        validate_projection(header, [])

    def test_the_two_keys_are_optional_and_valid_values_pass(self):
        self.check(self.valid())
        for basis, core in (("exact", "2026.11.3"), ("newest_reviewed_at_or_below", "2026.11.0"),
                            ("none_reviewed", None)):
            with self.subTest(basis=basis):
                self.check(self.valid(frontend_profile_basis=basis, frontend_profile_core=core))

    def test_an_unknown_basis_or_a_malformed_core_is_refused(self):
        bad = [("newest", "2026.11.3"), ("", "2026.11.3"), (None, "2026.11.3"), (1, "2026.11.3"),
               ("EXACT", "2026.11.3"), ("exact", "2026.11"), ("exact", "2026.11.3.1"), ("exact", "latest"),
               ("exact", "2026.11.3\n"), ("exact", 20261103), ("exact", ["2026.11.3"]), ("exact", "")]
        for basis, core in bad:
            with self.subTest(basis=basis, core=core):
                with self.assertRaises(c.AnalysisError):
                    self.check(self.valid(frontend_profile_basis=basis, frontend_profile_core=core))

    def test_the_core_is_null_exactly_when_nothing_was_reviewed(self):
        for basis, core in (("none_reviewed", "2026.11.3"), ("exact", None),
                            ("newest_reviewed_at_or_below", None)):
            with self.subTest(basis=basis, core=core):
                with self.assertRaises(c.AnalysisError):
                    self.check(self.valid(frontend_profile_basis=basis, frontend_profile_core=core))

    def test_one_key_without_the_other_is_refused(self):
        for extra in ({"frontend_profile_basis": "exact"}, {"frontend_profile_core": "2026.11.3"},
                      {"frontend_profile_core": None}):
            with self.subTest(extra=extra):
                with self.assertRaises(c.AnalysisError):
                    self.check(self.valid(**extra))

    def test_the_closed_sets_hold_exactly_the_documented_values(self):
        self.assertEqual(models._ENUMS["frontend_profile_basis"],
                         {"exact", "newest_reviewed_at_or_below", "none_reviewed"})
        self.assertEqual(models._HEADER_KEYS & {"frontend_profile_basis", "frontend_profile_core"},
                         {"frontend_profile_basis", "frontend_profile_core"})
        self.assertEqual(len(models._HEADER_KEYS), 19)

    def test_the_header_stays_closed_against_unknown_keys(self):
        for key in ("frontend_profile", "frontend_profile_commit", "frontend_profile_version", "profile_basis"):
            with self.subTest(key=key):
                with self.assertRaises(c.AnalysisError):
                    self.check(self.valid(frontend_profile_basis="exact", frontend_profile_core="2026.11.3",
                                          **{key: "x"}))


class ConditionRuleTests(unittest.TestCase):
    def assert_host_kept(self, result):
        self.assertEqual(len(of(result, "entity_reference", entity_id="light.synthetic_host")), 1)

    def test_entity_id_condition_is_a_gap_and_entity_is_never_read(self):
        for name, (build, pointer) in CARRIERS.items():
            for kind in (MISSING, "state", "numeric_state"):
                for selector in ({"entity_id": "sensor.synthetic_override"},
                                 {"entity_id": "sensor.synthetic_override", "entity": "sensor.synthetic_shadow"},
                                 {"entity_id": None, "entity": "sensor.synthetic_shadow"},
                                 {"entity_id": ["sensor.synthetic_override"]}):
                    cond = {"state": "on", **selector} if kind != "numeric_state" else {"above": 1, **selector}
                    if kind is not MISSING:
                        cond["condition"] = kind
                    with self.subTest(carrier=name, kind=kind, selector=selector):
                        result = scan(build(cond))
                        encoded = json.dumps(result)
                        self.assertNotIn("synthetic_override", encoded)
                        self.assertNotIn("synthetic_shadow", encoded)
                        gaps = of(result, "coverage_gap", pointer=pointer)
                        self.assertEqual([(x["reason"], x["conditional"]) for x in gaps],
                                         [("unsupported_component", True)])
                        self.assertEqual(result["coverage"]["references"], "partial")
                        self.assert_host_kept(result)

    def test_disabled_or_unresolved_condition_is_a_gap_and_not_walked(self):
        leaf = {"condition": "state", "entity": "sensor.synthetic_gate", "state": "on"}
        for name, (build, pointer) in CARRIERS.items():
            for enabled in (False, "{{ synthetic }}", "[[ synthetic ]]", "true", "false", 1, 0, None, "", [], {}):
                for cond in ({**leaf, "enabled": enabled},
                             {"condition": "or", "enabled": enabled, "conditions": [leaf]},
                             {"condition": "not", "enabled": enabled, "conditions": leaf}):
                    with self.subTest(carrier=name, enabled=enabled, kind=cond["condition"]):
                        result = scan(build(cond))
                        encoded = json.dumps(result)
                        self.assertNotIn("synthetic_gate", encoded)
                        self.assertNotIn("synthetic }}", encoded)
                        gaps = [x for x in result["items"] if x["kind"] == "coverage_gap"]
                        self.assertEqual([(x["pointer"], x["reason"], x["conditional"]) for x in gaps],
                                         [(pointer, "dynamic_value", True)])
                        self.assert_host_kept(result)

    def test_enabled_condition_is_walked_unchanged(self):
        for name, (build, pointer) in CARRIERS.items():
            for cond in ({"condition": "state", "entity": "sensor.synthetic_gate", "state": "on", "enabled": True},
                         {"condition": "state", "entity": "sensor.synthetic_gate", "state": "on"}):
                with self.subTest(carrier=name, cond=cond):
                    result = scan(build(cond))
                    refs = of(result, "entity_reference", entity_id="sensor.synthetic_gate")
                    self.assertEqual([(x["pointer"], x["rule_id"], x["conditional"]) for x in refs],
                                     [(pointer + "/entity", "condition_entity", True)])
                    self.assertEqual(of(result, "coverage_gap"), [])
                    self.assertEqual(result["coverage"]["references"], "complete")

    def test_single_object_logical_child_is_walked_as_one_child(self):
        for name, (build, pointer) in CARRIERS.items():
            for kind in ("and", "or", "not"):
                cond = {"condition": kind, "conditions": {"condition": "state", "entity": "sensor.synthetic_gate", "state": "on"}}
                with self.subTest(carrier=name, kind=kind):
                    result = scan(build(cond))
                    refs = of(result, "entity_reference", entity_id="sensor.synthetic_gate")
                    self.assertEqual([(x["pointer"], x["rule_id"], x["conditional"]) for x in refs],
                                     [(pointer + "/conditions/entity", "condition_entity", True)])
                    self.assertEqual(of(result, "coverage_gap"), [])

    def test_single_object_child_keeps_every_child_rule(self):
        build, pointer = CARRIERS["card_visibility"]
        cases = [
            ({"condition": "and", "conditions": {"condition": "not", "conditions": {
                "entity_id": "sensor.synthetic_override", "state": "on"}}},
             pointer + "/conditions/conditions", "unsupported_component"),
            ({"condition": "or", "conditions": {"entity": "sensor.synthetic_gate", "state": "on", "enabled": False}},
             pointer + "/conditions", "dynamic_value"),
            ({"condition": "or", "conditions": {}}, pointer + "/conditions", "dynamic_value"),
            ({"condition": "or", "conditions": {"condition": "screen", "media_query": "synthetic"}},
             pointer + "/conditions", "unsupported_component"),
        ]
        for cond, gap_pointer, reason in cases:
            with self.subTest(cond=cond):
                result = scan(build(cond))
                encoded = json.dumps(result)
                self.assertNotIn("synthetic_override", encoded)
                self.assertNotIn("synthetic_gate", encoded)
                gaps = of(result, "coverage_gap")
                self.assertEqual([(x["pointer"], x["reason"]) for x in gaps], [(gap_pointer, reason)])

    def test_absent_null_or_scalar_logical_children_stay_malformed(self):
        for name, (build, pointer) in CARRIERS.items():
            for value in (MISSING, None, "sensor.synthetic_gate", 7, True):
                cond = {"condition": "or"}
                if value is not MISSING:
                    cond["conditions"] = value
                with self.subTest(carrier=name, value=value):
                    result = scan(build(cond))
                    self.assertNotIn("synthetic_gate", json.dumps(result))
                    gaps = of(result, "coverage_gap")
                    expected = pointer if value is MISSING else pointer + "/conditions"
                    self.assertEqual([(x["pointer"], x["reason"]) for x in gaps], [(expected, "malformed_selector")])
                    self.assert_host_kept(result)

    def test_card_and_visibility_lists_are_not_normalized(self):
        leaf = {"condition": "state", "entity": "sensor.synthetic_gate", "state": "on"}
        cases = [
            (view({"type": "conditional", "conditions": leaf, "card": HOST}), "/views/0/cards/0/conditions"),
            (view({**HOST, "visibility": leaf}), "/views/0/cards/0/visibility"),
            ({"views": [{"type": "sections", "sections": [{"type": "grid", "visibility": leaf, "cards": [HOST]}]}]},
             "/views/0/sections/0/visibility"),
        ]
        for config, pointer in cases:
            with self.subTest(pointer=pointer):
                result = scan(config)
                self.assertNotIn("synthetic_gate", json.dumps(result))
                self.assertEqual([(x["pointer"], x["reason"]) for x in of(result, "coverage_gap")],
                                 [(pointer, "malformed_selector")])
                self.assert_host_kept(result)


class TileIconTests(unittest.TestCase):
    def test_icon_hold_and_double_stay_reachable_whatever_the_icon_tap(self):
        for entity, default in (("sensor.synthetic_reading", "none"), ("light.synthetic_lamp", "toggle"),
                                ("scene.synthetic_scene", "toggle")):
            for icon_tap in (MISSING, {"action": "none"}, {"action": "more-info"}):
                for extra in ({"icon_hold_action": {"action": "toggle"}},
                              {"icon_double_tap_action": {"action": "more-info"}},
                              {"icon_hold_action": {"action": "none"}, "icon_double_tap_action": {"action": "toggle"}}):
                    card = {"type": "tile", "entity": entity, **extra}
                    if icon_tap is not MISSING:
                        card["icon_tap_action"] = icon_tap
                    with self.subTest(entity=entity, icon_tap=icon_tap, extra=extra):
                        result = scan(view(card))
                        icons = {x["slot"]: x["interaction"] for x in of(result, "control")
                                 if x["slot"].startswith("icon_")}
                        expected = {"icon_tap_action": default if icon_tap is MISSING else icon_tap["action"],
                                    **{key: value["action"] for key, value in extra.items()}}
                        self.assertEqual(icons, expected)
                        self.assertEqual(of(result, "coverage_gap"), [])
                        self.assertEqual(result["coverage"]["controls"], "complete")

    def test_icon_defaults_still_follow_the_map(self):
        card = {"type": "tile", "entity": "sensor.synthetic_reading", "icon_tap_action": {"action": "none"},
                "icon_hold_action": {"action": "toggle"}}
        result = scan(view(card), "2026.10.3")
        self.assertEqual([(x["slot"], x["rule_id"]) for x in of(result, "control")],
                         [("icon_tap_action", "explicit_action"), ("icon_hold_action", "explicit_action")])
        self.assertEqual([(x["pointer"], x["reason"]) for x in of(result, "coverage_gap")],
                         [("/views/0/cards/0", "source_gate_pending")])
        # A newer, unlisted Core uses the newest listed release at or below it.
        result = scan(view(card), "2026.11.2")
        self.assertEqual([(x["slot"], x["rule_id"]) for x in of(result, "control")],
                         [("tap_action", "tile_default"), ("icon_tap_action", "explicit_action"),
                          ("icon_hold_action", "explicit_action")])
        self.assertEqual(of(result, "coverage_gap"), [])


class SectionTests(unittest.TestCase):
    @staticmethod
    def config(**extra):
        return {"views": [{"type": "sections", "sections": [
            {"type": "grid", "cards": [{"type": "tile", "entity": "light.synthetic_kept"}], **extra}]}]}

    def test_nested_sections_are_a_gap_and_not_walked(self):
        nested = {"type": "grid", "cards": [{"type": "tile", "entity": "light.synthetic_nested"}]}
        for value in ([nested], [], nested, None, "synthetic"):
            with self.subTest(value=value):
                result = scan(self.config(sections=value))
                self.assertNotIn("synthetic_nested", json.dumps(result))
                self.assertEqual([(x["pointer"], x["reason"], x["conditional"]) for x in of(result, "coverage_gap")],
                                 [("/views/0/sections/0", "unsupported_component", False)])
                self.assertEqual([x["pointer"] for x in of(result, "entity_reference", entity_id="light.synthetic_kept")],
                                 ["/views/0/sections/0/cards/0/entity"])
                self.assertEqual(result["coverage"]["references"], "partial")

    def test_every_unsupported_section_key_keeps_its_cards(self):
        for key in ("sections", "badges", "features", "header", "footer", "sidebar"):
            with self.subTest(key=key):
                result = scan(self.config(**{key: []}))
                self.assertEqual([(x["pointer"], x["reason"]) for x in of(result, "coverage_gap")],
                                 [("/views/0/sections/0", "unsupported_component")])
                self.assertEqual(len(of(result, "entity_reference", entity_id="light.synthetic_kept")), 1)

    def test_nested_sections_gap_inherits_section_visibility(self):
        result = scan(self.config(sections=[], visibility=[{"condition": "state", "entity": "sensor.synthetic_gate", "state": "on"}]))
        self.assertEqual([(x["pointer"], x["conditional"]) for x in of(result, "coverage_gap")],
                         [("/views/0/sections/0", True)])

    def test_view_sections_are_still_the_child_list(self):
        result = scan(self.config())
        self.assertEqual(of(result, "coverage_gap"), [])
        self.assertEqual(result["coverage"]["references"], "complete")


EARLIER = "380e9b5a81ada29a1d187b4123c54fb3d6fbcc89"  # frontend 20260826.7, the first traced profile
EVIDENCE = Path(__file__).resolve().parents[1] / "docs" / "evidence" / "dashboard-analysis-source-review.json"
OLD_ROWS = ("semantic_review", "source_binding_results", "upstream_tests_reviewed")


class SourceEvidenceTests(unittest.TestCase):
    """Every path the profile cites is bound at both mapped frontends, and old rows it retires are named."""

    @classmethod
    def setUpClass(cls):
        cls.evidence = json.loads(EVIDENCE.read_text(encoding="utf-8"))
        cls.profile = cls.evidence["hamcp444_frontend_profile"]
        cls.bindings = {}
        for row in cls.profile["cited_file_bindings"]:
            cls.bindings.setdefault(row["path"], []).append(row)

    def test_every_cited_path_has_exactly_one_binding(self):
        cited = {row["path"] for key in OLD_ROWS for row in self.evidence[key]}
        cited |= {row["path"] for row in self.profile["changed_rules"]}
        cited |= set(self.profile["review_20261028_8"]["changed_cited_files"])
        self.assertEqual(set(self.bindings), cited)
        for path, rows in self.bindings.items():
            with self.subTest(path=path):
                self.assertEqual(len(rows), 1)
                row = rows[0]
                self.assertRegex(row["git_blob_20261028_4"], "^[0-9a-f]{40}$")
                self.assertRegex(row["sha256_20261028_4"], "^[0-9a-f]{64}$")
                self.assertIs(type(row["changed_from_20260826_7"]), bool)
                self.assertIs(type(row["changed_in_20261028_8"]), bool)
                later = {k for k in row if k.endswith("_20261028_8") and k != "changed_in_20261028_8"}
                if row["changed_in_20261028_8"]:
                    self.assertEqual(later, {"git_blob_20261028_8", "sha256_20261028_8"})
                    self.assertNotEqual(row["git_blob_20261028_8"], row["git_blob_20261028_4"])
                else:
                    self.assertEqual(later, set())

    def test_changed_rule_rows_cite_the_bound_profile_bytes(self):
        for row in self.profile["changed_rules"]:
            with self.subTest(rule=row["rule"], path=row["path"]):
                binding = self.bindings[row["path"]][0]
                self.assertEqual(row["git_blob"], binding["git_blob_20261028_4"])
                self.assertEqual(row["sha256"], binding["sha256_20261028_4"])

    def test_every_path_changed_in_the_later_frontend_was_re_judged(self):
        review = self.profile["review_20261028_8"]
        changed = {path for path, rows in self.bindings.items() if rows[0]["changed_in_20261028_8"]}
        self.assertEqual(changed, set(review["changed_cited_files"]))
        for path in changed:
            self.assertEqual(review["git_blob"], self.bindings[path][0]["git_blob_20261028_8"])
            self.assertEqual(review["sha256"], self.bindings[path][0]["sha256_20261028_8"])

    def test_blob_identity_names_one_complete_listing_per_profile_commit(self):
        listings = self.profile["blob_identity"]["tree_listings"]
        self.assertEqual(sorted(x["commit"] for x in listings), sorted((EARLIER, PROFILE, LATER)))
        for listing in listings:
            with self.subTest(commit=listing["commit"]):
                self.assertIs(listing["truncated"], False)
                self.assertIn(listing["commit"], listing["request"])
                self.assertRegex(listing["retrieved"], r"^\d{4}-\d{2}-\d{2}$")

    def test_old_rows_on_a_changed_rule_path_are_named_with_their_retired_clause(self):
        changed = {row["rule"] for row in self.profile["changed_rules"]}
        paths = {row["path"] for row in self.profile["changed_rules"]}
        old = {(row["rule"], row["path"]): row for row in self.evidence["semantic_review"] if row["path"] in paths}
        named = {(row["rule"], row["path"]): row for row in self.profile["superseded_rows"]}
        self.assertEqual(set(named), set(old))
        self.assertIn(("tile_defaults", "src/panels/lovelace/cards/hui-tile-card.ts"), named)
        for key, row in named.items():
            with self.subTest(row=key):
                self.assertEqual(row["section"], "semantic_review")
                self.assertIn(row["status"], {"superseded", "narrowed"})
                self.assertIn(row["clause"], old[key]["behavior"])
                self.assertTrue(row["by"])
                self.assertLessEqual(set(row["by"]), changed)


if __name__ == "__main__":
    unittest.main()
