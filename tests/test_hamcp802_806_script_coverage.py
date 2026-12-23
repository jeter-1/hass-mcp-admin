"""HAMCP-802 and HAMCP-806: the merged script coverage row tells one story.

* 802: the retired HAMCP-264 line ("only configuration.yaml and its inline
  packages ... not followed") is gone; the YAML row's own scope line, or its
  single unavailable line, is the only statement of what was read.
* 806(a) (C1-1): a partial script envelope maps to a closed set of
  source-level keys, never a package name, with one fixed warning that they
  are not attributed to any script. The template path is unchanged.
* 806(b) (C1-2): a dynamic reference is counted once per location. A script
  both the diagnostic and the YAML reader analysed is not counted again as a
  YAML gap, and one warning gives the references, locations and distinct
  templates (an upper bound) as counts. The per-script digests never enter a
  fingerprint or the build profile.
* 806(c) (C1-3): the integrity script row says what ``items_examined``
  counts: exact and dynamic references, from how many script documents.

Everything is synthetic; no live Home Assistant.
"""

from __future__ import annotations

from dataclasses import fields, replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

import test_hamcp482_integrity_scripts_templates as t482  # noqa: E402
from ha_mcp_engineering.dependency import global_sources as gs  # noqa: E402
from ha_mcp_engineering.dependency import yaml_sources as ys  # noqa: E402
from ha_mcp_engineering.dependency.models import SourceCoverageItem  # noqa: E402
from ha_mcp_engineering.dependency.script_sources import _GAPS as SCRIPT_GAPS  # noqa: E402
from ha_mcp_engineering.dependency.service import EntityDependencyAnalysisService, yaml_script_row  # noqa: E402
from tests.hamcp212_fixtures import script  # noqa: E402
from tests.test_hamcp227_global_sources import SECRET  # noqa: E402
from tests.test_hamcp264_yaml_dependency_sources import YamlGatewayCase  # noqa: E402

TPL = "{{ states('input_text.synthetic_target') }}"
TPL_OTHER = "{{ states('input_text.synthetic_other_target') }}"
PACKAGE = "pkg_synthetic_one"
SOURCE_LEVEL = "script_yaml_* gaps are source-level, not attributed to any script."
STALE = ("inline packages", "HAMCP-264", "not followed")


def dyn_script(alias, template=TPL):
    """Two locations, one template."""
    return {"alias": alias, "sequence": [{"choose": [
        {"conditions": [{"condition": "state", "entity_id": "input_boolean.synthetic_a", "state": "on"}],
         "sequence": [{"action": "light.turn_on", "target": {"entity_id": template}}]},
        {"conditions": [{"condition": "state", "entity_id": "input_boolean.synthetic_b", "state": "on"}],
         "sequence": [{"action": "light.turn_on", "target": {"entity_id": template}}]}]}]}


def summary(n, k, locations=None):
    return (f"{n} dynamic reference(s) at {n if locations is None else locations} location(s), "
            f"{k} distinct template(s)")


def examined(exact, dynamic, documents):
    return (f"items_examined counts references (exact {exact}, dynamic {dynamic}) "
            f"from {documents} script document(s)")


def untimed(value):
    """A profile without its wall-clock values (``*_ms``)."""
    if isinstance(value, dict):
        return {key: untimed(item) for key, item in value.items() if not str(key).endswith("_ms")}
    return value


class Rows(t482.Harness):
    maxDiff = None

    async def dependency_row(self):
        data = (await EntityDependencyAnalysisService(self.index).analyze(
            entity_id="light.synthetic_hall", detail_level="evidence")).data
        return next(item for item in data["source_coverage"] if item["source_type"] == "script")

    async def integrity_row(self):
        return t482.rows((await self.integrity()).data)["script"]

    async def both(self, *, loaded=("synthetic_both",), yaml=None, **kwargs):
        ha = t482.home(scripts=[script(key, dyn_script(key)) for key in loaded])
        documents = {"script": yaml if yaml is not None else {"synthetic_both": dyn_script("synthetic_both")}}
        await self.setup_home(ha, documents=documents, **kwargs)
        return await self.dependency_row(), await self.integrity_row()


class StaleLineTests(Rows):
    """HAMCP-802."""

    def test_the_diagnostic_gaps_no_longer_describe_the_retired_reader(self):
        self.assertEqual(len(SCRIPT_GAPS), 2)
        for gap in SCRIPT_GAPS:
            for text in STALE:
                self.assertNotIn(text, gap)

    async def test_no_merged_row_says_both_followed_and_not_followed(self):
        dependency, integrity = await self.both()
        for name, row in (("dependency", dependency), ("integrity", integrity)):
            with self.subTest(name):
                text = json.dumps(row["warnings"])
                self.assertIn(ys.SCOPE_WARNINGS["script"], row["warnings"])
                for stale in STALE:
                    self.assertNotIn(stale, text)

    async def test_the_diagnostic_gaps_lead_the_dependency_row(self):
        dependency, integrity = await self.both()
        self.assertEqual(dependency["warnings"][:2], list(SCRIPT_GAPS))
        # The integrity row leads with its items_examined line (806(c)).
        self.assertEqual(integrity["warnings"][1:3], list(SCRIPT_GAPS))

    async def test_an_unread_yaml_row_has_exactly_one_unavailable_line(self):
        dependency, integrity = await self.both(yaml_reader=False)
        unavailable = ys.UNAVAILABLE_WARNINGS["yaml_reader_not_admitted"]
        for name, row in (("dependency", dependency), ("integrity", integrity)):
            with self.subTest(name):
                self.assertEqual(row["warnings"].count(unavailable), 1)
                self.assertNotIn(ys.SCOPE_WARNINGS["script"], row["warnings"])
                for stale in STALE:
                    self.assertNotIn(stale, json.dumps(row["warnings"]))


class StubReader:
    purpose = ys.READER_PURPOSE
    provenance = "synthetic stub reader"

    def __init__(self, documents, envelopes):
        self.documents, self.envelopes = documents, envelopes

    def current(self):
        return True

    async def read(self, path):
        data = {"yaml_path": path, "file": "configuration.yaml", "found": path in self.documents,
                "value": self.documents.get(path), "completeness": "complete", "limitations": []}
        data.update(self.envelopes.get(path, {}))
        return {"success": True, "metadata": {"provider": "mounted_configuration", "fallback_occurred": False},
                "data": data}


def partial(limitations=(), **extra):
    return {"completeness": "partial", "limitations": list(limitations), **extra}


SCRIPTS = {"synthetic_plain": {"sequence": [{"action": "light.turn_on",
                                             "target": {"entity_id": "light.synthetic_x"}}]}}
ENVELOPE_CASES = {
    "package_conflict": (partial([f"package_merge_not_mergeable:{PACKAGE}", "package_merge_shape_inferred"]),
                         {"script_yaml_package_merge_conflict": 1}),
    "two_package_conflicts": (partial([f"package_merge_duplicate_key:{PACKAGE}",
                                       "package_merge_not_mergeable:pkg_synthetic_two"]),
                              {"script_yaml_package_merge_conflict": 2}),
    "path_through_list": (partial(["path_through_list_unsupported"]), {"script_yaml_path_through_list": 1}),
    "section_not_mergeable": (partial(["script_section_not_mergeable"]),
                              {"script_yaml_section_not_mergeable": 1}),
    "redacted": (partial(redaction={"redacted_field_count": 1, "categories": ["synthetic"]}),
                 {"script_yaml_redacted_fields": 1}),
    "file_not_read": (partial(not_read=["outside_mount", "unreadable"]), {"script_yaml_file_not_read": 1}),
    "include_not_read": (partial(["include_not_read:1"], not_read=["unreadable"]),
                         {"script_include_not_followed": 1}),
    "labeled_keys": (partial(["labeled_keys_not_read"]), {"script_yaml_read_partial_other": 1}),
    "bare_partial": (partial(), {"script_yaml_read_partial_other": 1}),
    "unknown_limitation": (partial(["package_merge_future_kind", "synthetic_future_limitation"]),
                           {"script_yaml_package_merge_conflict": 1, "script_yaml_read_partial_other": 1}),
    "truncated": (partial(["value_truncated:script"]), {"script_value_truncated": 1}),
}


class EnvelopeMappingTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-806(a), C1-1."""

    async def collect(self, envelopes, documents=None):
        reader = StubReader({"script": SCRIPTS} if documents is None else documents, envelopes)
        return await ys.collect_yaml_sources(reader, [], registry_complete=True, secret=SECRET)

    @staticmethod
    def gaps(row):
        return {line.split(": ")[0]: int(line.split(": ")[1]) for line in row.warnings
                if ": " in line and line.split(": ")[1].isdigit()}

    async def test_each_cause_maps_to_one_closed_key(self):
        for name, (envelope, expected) in ENVELOPE_CASES.items():
            with self.subTest(name):
                row = (await self.collect({"script": envelope})).script_coverage
                self.assertEqual(row.completeness, "partial")
                self.assertEqual(self.gaps(row), expected)
                self.assertEqual(row.failed_item_count, sum(expected.values()))
                self.assertLessEqual(set(expected), set(ys.SCRIPT_ENVELOPE_GAPS))
                self.assertNotIn("script_read_partial", self.gaps(row))
                text = json.dumps(row.warnings)
                self.assertNotIn(PACKAGE, text)
                self.assertNotIn("pkg_synthetic_two", text)
                if any(key.startswith("script_yaml_") for key in expected):
                    self.assertEqual(row.warnings.count(SOURCE_LEVEL), 1)
                else:
                    self.assertNotIn(SOURCE_LEVEL, row.warnings)

    async def test_a_complete_merge_has_no_gap(self):
        envelope = {"limitations": ["package_merge_shape_inferred", "script_duplicate_object_id_skipped"]}
        row = (await self.collect({"script": envelope})).script_coverage
        self.assertEqual(row.completeness, "complete")
        self.assertEqual(row.failed_item_count, 0)
        self.assertNotIn(SOURCE_LEVEL, row.warnings)

    async def test_the_closed_keys_are_script_only(self):
        self.assertEqual(sorted(ys.SCRIPT_ENVELOPE_GAPS), sorted({
            "script_include_not_followed", "script_value_truncated", "script_yaml_package_merge_conflict",
            "script_yaml_path_through_list", "script_yaml_section_not_mergeable",
            "script_yaml_redacted_fields", "script_yaml_file_not_read", "script_yaml_read_partial_other",
        }))

    async def test_the_template_path_is_unchanged(self):
        result = await self.collect({"template": partial([f"package_merge_not_mergeable:{PACKAGE}"])},
                                    documents={"template": [], "script": SCRIPTS})
        self.assertEqual(self.gaps(result.template_coverage), {"template_read_partial": 1})
        self.assertNotIn(SOURCE_LEVEL, result.template_coverage.warnings)
        self.assertEqual(result.script_coverage.completeness, "complete")


class NativeEnvelopeTests(YamlGatewayCase):
    """The real fixed-path reader: a package Core cannot merge into ``script``."""

    async def test_a_package_scalar_is_a_package_merge_conflict(self):
        (self.mount / "configuration.yaml").write_text(
            "script:\n  synthetic_a:\n    sequence: []\nhomeassistant:\n  packages:\n"
            f"    {PACKAGE}:\n      script: 5\n")
        result = await ys.collect_yaml_sources(self.native_reader(), [], registry_complete=True, secret=SECRET)
        row = result.script_coverage
        self.assertEqual(row.completeness, "partial")
        self.assertIn("script_yaml_package_merge_conflict: 1", row.warnings)
        self.assertIn(SOURCE_LEVEL, row.warnings)
        self.assertNotIn(PACKAGE, json.dumps(row.warnings))
        self.assertEqual(result.script_ids, ("synthetic_a",))


class DynamicCountTests(Rows):
    """HAMCP-806(b), C1-2."""

    async def test_a_script_read_by_both_counts_each_location_once(self):
        dependency, integrity = await self.both()
        for name, row in (("dependency", dependency), ("integrity", integrity)):
            with self.subTest(name):
                failed = row["failed_item_count" if name == "dependency" else "failed_items"]
                self.assertEqual(failed, 0)
                self.assertFalse([line for line in row["warnings"]
                                  if line.startswith("script_dynamic_reference_unresolved")])
                self.assertEqual(row["warnings"].count(summary(2, 1)), 1)
        self.assertEqual(dependency["warnings"][2], summary(2, 1))

    async def test_a_yaml_only_script_keeps_its_own_count(self):
        yaml = {"synthetic_both": dyn_script("synthetic_both"),
                "synthetic_yaml_only": dyn_script("synthetic_yaml_only")}
        dependency, integrity = await self.both(yaml=yaml)
        for name, row in (("dependency", dependency), ("integrity", integrity)):
            with self.subTest(name):
                failed = row["failed_item_count" if name == "dependency" else "failed_items"]
                self.assertEqual(failed, 2)
                self.assertIn("script_dynamic_reference_unresolved: 2", row["warnings"])
                self.assertEqual(row["warnings"].count(summary(4, 1)), 1)

    async def test_distinct_templates_are_counted(self):
        yaml = {"synthetic_both": dyn_script("synthetic_both"),
                "synthetic_yaml_only": dyn_script("synthetic_yaml_only", TPL_OTHER)}
        dependency, _ = await self.both(yaml=yaml)
        self.assertIn(summary(4, 2), dependency["warnings"])

    async def test_a_loaded_only_location_is_an_upper_bound(self):
        # Not in YAML: no digest, so each location counts as its own template.
        dependency, integrity = await self.both(yaml={})
        self.assertIn(summary(2, 2), dependency["warnings"])
        self.assertIn(summary(2, 2), integrity["warnings"])
        self.assertEqual(dependency["failed_item_count"], 0)

    async def test_no_summary_without_a_yaml_read_or_a_dynamic_reference(self):
        dependency, integrity = await self.both(yaml_reader=False)
        for row in (dependency, integrity):
            self.assertFalse([line for line in row["warnings"] if "distinct template(s)" in line])
        ha = t482.home(scripts=[script("synthetic_plain", SCRIPTS["synthetic_plain"])])
        await self.setup_home(ha, documents={"script": SCRIPTS})
        self.assertFalse([line for line in (await self.dependency_row())["warnings"]
                          if "distinct template(s)" in line])

    async def test_the_field_holds_counts_and_digests_only(self):
        await self.both(yaml={"synthetic_both": dyn_script("synthetic_both"),
                              "synthetic_plain": SCRIPTS["synthetic_plain"]})
        dynamic = dict((key, (count, digests))
                       for key, count, digests, _ in self.index.snapshot.global_sources.script_dynamic)
        self.assertEqual(sorted(dynamic), ["synthetic_both", "synthetic_plain"])
        self.assertEqual(dynamic["synthetic_plain"], (0, ()))
        count, digests = dynamic["synthetic_both"]
        self.assertEqual(count, 2)
        self.assertEqual(len(digests), 2)
        self.assertEqual(len(set(digests)), 1)
        self.assertRegex(digests[0], r"\A[0-9a-f]{64}\Z")
        text = json.dumps(self.index.snapshot.global_sources.script_dynamic)
        self.assertNotIn("input_text", text)
        self.assertNotIn("$.", text)

    async def test_withheld_yaml_drops_the_field(self):
        await self.both()
        diagnostics = self.index.snapshot.global_sources
        self.assertTrue(diagnostics.script_dynamic)
        withheld = replace(diagnostics, yaml_authority_current=lambda: False).visible()
        self.assertEqual(withheld.script_dynamic, ())
        dashboard_only = replace(diagnostics, authority_current=lambda: False).visible()
        self.assertEqual(dashboard_only.script_dynamic, diagnostics.script_dynamic)

    async def test_withheld_yaml_rows_carry_one_unavailable_line(self):
        # agy r2 R2-M10: visible() is what cuts a withheld YAML row to its one
        # unavailable line; yaml_script_row's own [:1] is a second, defensive cut.
        await self.both()
        diagnostics = self.index.snapshot.global_sources
        self.assertTrue(diagnostics.coverage_for("script").warnings)
        withheld = replace(diagnostics, yaml_authority_current=lambda: False).visible()
        line = ys.UNAVAILABLE_WARNINGS["provider_authority_changed"]
        for source_type in gs.YAML_SOURCE_TYPES:
            with self.subTest(source_type):
                self.assertEqual(withheld.coverage_for(source_type).warnings, [line])
        self.assertEqual(yaml_script_row(None, withheld).warnings, [line])

    async def test_the_field_changes_no_fingerprint_or_profile(self):
        await self.both()
        before = self.index.snapshot
        health = json.dumps(self.index.health()["last_build_profile"], default=str)
        digests = [digest for _, _, items, _ in before.global_sources.script_dynamic for digest in items]
        self.assertTrue(digests)
        for digest in digests:
            self.assertNotIn(digest, health)
        self.assertNotIn("script_dynamic", health)
        with patch.object(ys, "_dynamic_entry", lambda source_id, *_args, **_kw: (source_id, 0, (), 0)):
            await self.both()
        after = self.index.snapshot
        self.assertEqual(after.global_sources.script_dynamic, (("synthetic_both", 0, (), 0),))
        self.assertEqual(after.global_sources.fingerprint, before.global_sources.fingerprint)
        self.assertEqual(untimed(after.global_sources.profile), untimed(before.global_sources.profile))
        self.assertEqual(after.fingerprint, before.fingerprint)
        for cls in (ys.YamlSources, gs.GlobalSourceDiagnostics):
            field_ = next(item for item in fields(cls) if item.name == "script_dynamic")
            self.assertFalse(field_.compare)
            self.assertFalse(field_.repr)


class Item:
    """An extraction dynamic reference, reduced to the one field read."""

    def __init__(self, config_path):
        self.config_path = config_path


class DynamicDigestGuardTests(Rows):
    """agy r1 PR787-R1-02/03/04: the digest screen, withheld authority, drift."""

    # Over the 240-character excerpt bound, so never shown whole.
    LONG = "{{ states('input_text.synthetic_target')" + " ~ ''" * 60 + " }}"
    SCREENED = {
        "known_secret": "{{ states('input_text.synthetic_target') ~ '" + SECRET + "' }}",
        "bearer": "{{ 'Bearer synthetic-token-value' ~ states('input_text.synthetic_target') }}",
    }

    async def assert_per_location(self, template):
        yaml = {"synthetic_both": dyn_script("synthetic_both", template)}
        ha = t482.home(scripts=[script("synthetic_both", dyn_script("synthetic_both", template))])
        await self.setup_home(ha, documents={"script": yaml})
        entry = dict((key, digests) for key, _, digests, _ in self.index.snapshot.global_sources.script_dynamic)
        digests = entry["synthetic_both"]
        self.assertEqual(len(digests), 2)
        self.assertEqual(len(set(digests)), 2)
        self.assertNotIn(ys._digest(["template", template]), digests)
        dependency = await self.dependency_row()
        self.assertIn(summary(2, 2), dependency["warnings"])
        self.assertIn(summary(2, 2), (await self.integrity_row())["warnings"])

    async def test_a_template_over_the_bound_is_digested_per_location(self):
        self.assertGreater(len(self.LONG), ys.DYNAMIC_EXCERPT_LIMIT)
        await self.assert_per_location(self.LONG)

    def test_a_screened_template_is_digested_per_location(self):
        # The YAML reader already withholds these before extraction; the
        # excerpt screen is the second line, so it is exercised directly.
        paths = ("$.sequence[0].target.entity_id", "$.sequence[1].target.entity_id")
        for name, template in self.SCREENED.items():
            with self.subTest(name):
                config = {"sequence": [{"target": {"entity_id": template}}] * 2}
                _, count, digests, _ = ys._dynamic_entry("synthetic_both", config, [Item(p) for p in paths], SECRET)
                self.assertEqual(count, 2)
                self.assertEqual(sorted(digests),
                                 sorted(ys._digest(["location", "synthetic_both", p]) for p in paths))
                self.assertNotIn(ys._digest(["template", template]), digests)

    def test_a_path_without_a_string_is_digested_per_location(self):
        config = {"sequence": [{"target": {"entity_id": ["x"]}}, {"target": {}}]}
        paths = ("$.sequence[0].target.entity_id", "$.sequence[1].target.entity_id",
                 "$.sequence[5].target", "sequence[0]")
        key, count, digests, _ = ys._dynamic_entry("synthetic_both", config, [Item(p) for p in paths], SECRET)
        self.assertEqual((key, count), ("synthetic_both", 4))
        self.assertEqual(sorted(digests), sorted(ys._digest(["location", "synthetic_both", p]) for p in paths))
        self.assertNotIn(ys._digest(["template", None]), digests)

    async def test_withheld_yaml_authority_lends_no_count_provider_or_summary(self):
        await self.both()
        snapshot = self.index.snapshot
        self.index.snapshot = replace(snapshot, global_sources=replace(
            snapshot.global_sources, yaml_authority_current=lambda: False))
        withheld = ys.UNAVAILABLE_WARNINGS["provider_authority_changed"]
        dependency, integrity = await self.dependency_row(), await self.integrity_row()
        for name, row in (("dependency", dependency), ("integrity", integrity)):
            with self.subTest(name):
                failed = row["failed_item_count" if name == "dependency" else "failed_items"]
                self.assertEqual(failed, 0)
                self.assertFalse([line for line in row["warnings"] if "distinct template(s)" in line])
                self.assertEqual(row["warnings"].count(withheld), 1)
                self.assertNotIn("mounted_configuration", row["provider"])
                self.assertFalse([line for line in row["warnings"]
                                  if line.startswith("script_dynamic_reference_unresolved")])

    async def test_a_loaded_and_yaml_count_drift_is_an_upper_bound(self):
        # Loaded has two dynamic locations; the YAML copy of the same script
        # has none, or one: no YAML digest is borrowed for a different count.
        one = {"alias": "synthetic_both", "sequence": [
            {"action": "light.turn_on", "target": {"entity_id": TPL}}]}
        for name, yaml in (("none", SCRIPTS["synthetic_plain"]), ("one", one)):
            with self.subTest(name):
                dependency, integrity = await self.both(yaml={"synthetic_both": yaml})
                self.assertIn(summary(2, 2), dependency["warnings"])
                self.assertIn(summary(2, 2), integrity["warnings"])


class Loaded:
    """A loaded script's dynamic reference: its script and configuration path."""

    def __init__(self, source_id, config_path):
        self.source_id, self.config_path = source_id, config_path


class DynamicLocationTests(unittest.TestCase):
    """HAMCP-854: two references at one configuration path are one location."""

    PATH = "$.sequence[0].target.entity_id"
    OTHER = "$.sequence[1].target.entity_id"

    def line(self, yaml_paths, loaded_paths=()):
        config = {"sequence": [{"target": {"entity_id": TPL}}] * 2}
        entries = tuple(ys._dynamic_entry(key, config, [Item(p) for p in paths], SECRET)
                        for key, paths in yaml_paths.items())
        row = SourceCoverageItem(
            "script", ys.YAML_PROVIDER, "script_yaml_configuration", "complete", 0, 0, [], 0.0)
        sources = SimpleNamespace(coverage_for=lambda _: row, script_dynamic=entries)
        scripts = SimpleNamespace(
            source_providers=(("synthetic_loaded", "x"),),
            dynamic_references=tuple(Loaded("synthetic_loaded", p) for p in loaded_paths),
        ) if loaded_paths else None
        return yaml_script_row(scripts, sources).warnings[0]

    def test_yaml_only_references_at_one_path_count_one_location(self):
        line = self.line({"synthetic_yaml": (self.PATH, self.PATH, self.OTHER)})
        self.assertEqual(line, summary(3, 1, locations=2))

    def test_the_same_path_in_two_scripts_is_two_locations(self):
        line = self.line({"synthetic_a": (self.PATH,), "synthetic_b": (self.PATH,)})
        self.assertEqual(line, summary(2, 1, locations=2))

    def test_the_same_path_in_two_loaded_scripts_is_two_locations(self):
        entries = (Loaded("synthetic_a", self.PATH), Loaded("synthetic_b", self.PATH))
        row = SourceCoverageItem(
            "script", ys.YAML_PROVIDER, "script_yaml_configuration", "complete", 0, 0, [], 0.0)
        sources = SimpleNamespace(coverage_for=lambda _: row, script_dynamic=())
        scripts = SimpleNamespace(source_providers=(), dynamic_references=entries)
        self.assertEqual(yaml_script_row(scripts, sources).warnings[0], summary(2, 2, locations=2))

    def test_loaded_references_at_one_path_count_one_location(self):
        line = self.line({"synthetic_loaded": (self.PATH, self.PATH)},
                         loaded_paths=(self.PATH, self.PATH))
        self.assertEqual(line, summary(2, 1, locations=1))


class ExaminedLineTests(Rows):
    """HAMCP-806(c), C1-3."""

    def assert_line(self, row, dynamic, documents):
        line = row["warnings"][0]
        exact = row["items_examined"] - dynamic
        self.assertGreater(exact, 0)
        self.assertEqual(line, examined(exact, dynamic, documents))

    async def test_one_script_read_by_both_is_one_document(self):
        _, integrity = await self.both()
        self.assert_line(integrity, 2, 1)

    async def test_a_yaml_only_script_is_another_document(self):
        _, integrity = await self.both(yaml={"synthetic_both": dyn_script("synthetic_both"),
                                             "synthetic_yaml_only": dyn_script("synthetic_yaml_only")})
        self.assert_line(integrity, 2, 2)

    async def test_without_yaml_only_loaded_documents_count(self):
        _, integrity = await self.both(loaded=("synthetic_both", "synthetic_second"), yaml_reader=False)
        self.assert_line(integrity, 4, 2)


if __name__ == "__main__":
    unittest.main()
