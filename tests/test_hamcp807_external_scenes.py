"""HAMCP-807: scenes with no Home Assistant configuration are external.

A scene that an integration provides (a cloud scene, for example) has no
Home Assistant scene configuration and exposes no ``entity_id`` member list.
These tests prove:

* such a scene, identified by a registry platform other than
  ``homeassistant``, is counted as ``scene_external_configuration`` and is
  not a failed item, so the row is complete when nothing else is wrong;
* its members are never invented: no finding, member document or terminal;
* a ``homeassistant``-platform scene, a scene absent from the registry, a
  scene whose registry platform is not a domain slug or conflicts with another
  row (including a row with no usable platform), and a scene with a malformed
  member value all stay partial (``scene_members_not_exposed``);
* a scene that exposes its members (a runtime ``scene.create`` scene or an
  integration scene) keeps its loaded membership;
* an external scene with no state, or an incomplete registry, stays partial;
* the platform name never appears in the output, the external count moves
  the global sources fingerprint, a dependency cursor taken before that
  change is refused rather than accepted, and the build makes no extra
  request.

Every value is synthetic. No live dependency is used.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.dependency import global_sources as g  # noqa: E402
from ha_mcp_engineering.dependency.service import EntityDependencyAnalysisService  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from tests.test_hamcp227_global_sources import (  # noqa: E402
    BLUEPRINT_READER,
    SCENE,
    SECRET,
    Home,
    build,
    read_blueprint,
    registry_row,
    state,
)


CLOUD = "synthetic_cloud"
EXTERNAL_NOTE = ("1 scene(s) have no Home Assistant scene configuration (an integration provides "
                 "them); their members are not exposed, and none are reported.")


def cloud_scene(entity_id="scene.synthetic_cloud_evening"):
    # The loaded state of an integration scene: no entity_id member list.
    return state(entity_id, value="2026-01-01T00:00:00+00:00")


class PlatformHome(Home):
    """The HAMCP-227 home with chosen registry platforms; None drops the row."""

    def __init__(self, platforms, **kwargs):
        super().__init__(**kwargs)
        self.platforms = platforms

    def registry(self):
        rows = []
        for row in super().registry():
            entity = row.get("entity_id")
            if entity not in self.platforms:
                rows.append(row)
            elif self.platforms[entity] is not None:
                rows.append({**row, "platform": self.platforms[entity]})
        return rows


def collect(states, registry=(), *, registry_complete=True):
    results, _ = g.collect_membership_sources(
        list(states), list(registry), registry_complete=registry_complete, secret=SECRET,
    )
    return {item.coverage.source_type: item for item in results}


class ExternalSceneTests(unittest.TestCase):
    def assert_external_only(self, scene):
        self.assertEqual(scene.coverage.completeness, "complete")
        self.assertEqual(scene.coverage.failed_item_count, 0)
        self.assertIn("scene_external_configuration: 1", scene.coverage.warnings)
        self.assertIn(EXTERNAL_NOTE, scene.coverage.warnings)
        self.assertNotIn("scene_members_not_exposed: 1", scene.coverage.warnings)

    def test_an_integration_scene_is_external_and_the_row_is_complete(self):
        scene = collect([cloud_scene()], [registry_row("scene.synthetic_cloud_evening", CLOUD)])["scene"]
        self.assert_external_only(scene)
        # Members are never invented.
        self.assertEqual((scene.findings, scene.terminals, scene.documents), ([], [], []))
        self.assertEqual(scene.coverage.evidence_count, 0)

    def test_external_scenes_sit_beside_scenes_with_members(self):
        scene = collect([SCENE, cloud_scene()], [
            registry_row("scene.synthetic_cloud_evening", CLOUD),
            registry_row(SCENE["entity_id"], "homeassistant"),
        ])["scene"]
        self.assert_external_only(scene)
        self.assertEqual({item.source_id for item in scene.findings}, {SCENE["entity_id"]})
        self.assertEqual([entity for entity, _ in scene.documents], [SCENE["entity_id"]])

    def test_the_external_count_names_every_external_scene(self):
        entities = [f"scene.synthetic_cloud_{i}" for i in range(3)]
        scene = collect([cloud_scene(e) for e in entities], [registry_row(e, CLOUD) for e in entities])["scene"]
        self.assertEqual(scene.coverage.completeness, "complete")
        self.assertIn("scene_external_configuration: 3", scene.coverage.warnings)
        self.assertTrue(any(line.startswith("3 scene(s) have no Home Assistant") for line in scene.coverage.warnings))

    def test_the_platform_name_is_not_reported(self):
        scene = collect([cloud_scene()], [registry_row("scene.synthetic_cloud_evening", CLOUD)])["scene"]
        self.assertFalse([line for line in scene.coverage.warnings if CLOUD in line])
        self.assertNotIn(CLOUD, scene.coverage.policy)

    def test_a_home_assistant_scene_with_no_members_stays_partial(self):
        scene = collect([cloud_scene("scene.synthetic_ui"), cloud_scene()], [
            registry_row("scene.synthetic_ui", "homeassistant"),
            registry_row("scene.synthetic_cloud_evening", CLOUD),
        ])["scene"]
        self.assertEqual(scene.coverage.completeness, "partial")
        self.assertEqual(scene.coverage.failed_item_count, 1)
        self.assertIn("scene_members_not_exposed: 1", scene.coverage.warnings)
        self.assertIn("scene_external_configuration: 1", scene.coverage.warnings)

    def test_a_scene_absent_from_the_registry_with_no_members_stays_partial(self):
        # C3-2 cautious: it cannot be told apart from a scene whose members were not read.
        scene = collect([cloud_scene()])["scene"]
        self.assertEqual(scene.coverage.completeness, "partial")
        self.assertIn("scene_members_not_exposed: 1", scene.coverage.warnings)
        self.assertFalse([line for line in scene.coverage.warnings if "external" in line])

    def test_an_unusable_registry_platform_stays_partial(self):
        for platform in ("", None, 7, ["synthetic_cloud"], " ", "   ", "\t\n", "HomeAssistant",
                         " homeassistant ", "homeassistant\n", "synthetic_cloud\n", "bad platform!",
                         "synthetic-cloud", "x" * 65):
            with self.subTest(platform=platform):
                scene = collect([cloud_scene()], [registry_row("scene.synthetic_cloud_evening", platform)])["scene"]
                self.assertEqual(scene.coverage.completeness, "partial")
                self.assertIn("scene_members_not_exposed: 1", scene.coverage.warnings)

    def test_a_domain_slug_platform_is_external(self):
        for platform in ("7synthetic_cloud", "x" * 64):
            with self.subTest(platform=platform):
                scene = collect([cloud_scene()], [registry_row("scene.synthetic_cloud_evening", platform)])["scene"]
                self.assert_external_only(scene)

    def test_conflicting_registry_platforms_stay_partial(self):
        omitted = {"entity_id": "scene.synthetic_cloud_evening"}
        for second in (registry_row("scene.synthetic_cloud_evening", "homeassistant"),
                       registry_row("scene.synthetic_cloud_evening", "synthetic_other_cloud"),
                       registry_row("scene.synthetic_cloud_evening", None),
                       registry_row("scene.synthetic_cloud_evening", 7),
                       registry_row("scene.synthetic_cloud_evening", ""),
                       registry_row("scene.synthetic_cloud_evening", "bad platform!"),
                       omitted):
            for rows in ([registry_row("scene.synthetic_cloud_evening", CLOUD), second],
                         [second, registry_row("scene.synthetic_cloud_evening", CLOUD)]):
                with self.subTest(rows=rows):
                    scene = collect([cloud_scene()], rows)["scene"]
                    self.assertEqual(scene.coverage.completeness, "partial")
                    self.assertIn("scene_members_not_exposed: 1", scene.coverage.warnings)

    def test_a_malformed_member_value_is_not_external(self):
        # A member value that is present but not a list is malformed, not absent.
        for value in ("light.synthetic_lamp", None, {"light.synthetic_lamp": True}):
            with self.subTest(value=value):
                row = cloud_scene()
                row["attributes"]["entity_id"] = value
                scene = collect([row],
                                [registry_row("scene.synthetic_cloud_evening", CLOUD)])["scene"]
                self.assertEqual(scene.coverage.completeness, "partial")
                self.assertIn("scene_members_not_exposed: 1", scene.coverage.warnings)
                self.assertEqual(scene.findings, [])

    def test_scenes_that_expose_members_keep_their_loaded_membership(self):
        runtime = state("scene.synthetic_runtime", ["light.synthetic_a"])  # scene.create: no registry entry
        integration = state("scene.synthetic_cloud_lit", ["light.synthetic_b"])
        scene = collect([runtime, integration], [registry_row("scene.synthetic_cloud_lit", CLOUD)])["scene"]
        self.assertEqual(scene.coverage.completeness, "complete")
        self.assertFalse([line for line in scene.coverage.warnings if "external" in line])
        self.assertEqual(sorted((item.source_id, item.target_entity_id, item.match_type) for item in scene.findings), [
            ("scene.synthetic_cloud_lit", "light.synthetic_b", "loaded_membership"),
            ("scene.synthetic_runtime", "light.synthetic_a", "loaded_membership"),
        ])

    def test_an_external_scene_with_no_state_stays_partial(self):
        scene = collect([], [registry_row("scene.synthetic_cloud_evening", CLOUD)])["scene"]
        self.assertEqual(scene.coverage.completeness, "partial")
        self.assertIn("scene_state_unavailable: 1", scene.coverage.warnings)
        self.assertFalse([line for line in scene.coverage.warnings if "external" in line])

    def test_an_incomplete_registry_stays_partial(self):
        scene = collect([cloud_scene()], [registry_row("scene.synthetic_cloud_evening", CLOUD)],
                        registry_complete=False)["scene"]
        self.assertEqual(scene.coverage.completeness, "partial")
        self.assertIn("entity_registry_incomplete: 1", scene.coverage.warnings)
        self.assertIn("scene_external_configuration: 1", scene.coverage.warnings)
        self.assertEqual(scene.coverage.failed_item_count, 1)

    def test_groups_are_never_external(self):
        result = collect([state("group.synthetic_bare")], [registry_row("group.synthetic_bare", CLOUD)])
        group = result["group"]
        self.assertEqual(group.coverage.completeness, "partial")
        self.assertIn("group_members_not_exposed: 1", group.coverage.warnings)
        self.assertFalse([line for line in group.coverage.warnings if "external" in line])


class ExternalSceneBuildTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_build_reports_an_external_scene_with_no_extra_request(self):
        baseline = Home()
        _, plain, _, _ = await build(baseline)
        home = PlatformHome({"scene.synthetic_cloud_evening": CLOUD}, extra_states=[cloud_scene()])
        _, snapshot, _, _ = await build(home)
        row = snapshot.global_sources.coverage_for("scene")
        self.assertEqual((row.completeness, row.failed_item_count), ("complete", 0))
        self.assertIn("scene_external_configuration: 1", row.warnings)
        self.assertEqual(
            sorted(item.evidence_id for item in snapshot.global_sources.findings if item.source_type == "scene"),
            sorted(item.evidence_id for item in plain.global_sources.findings if item.source_type == "scene"))
        self.assertEqual(snapshot.global_sources.profile["scene_sources"],
                         plain.global_sources.profile["scene_sources"])
        self.assertEqual(home.rest_counts, baseline.rest_counts)
        self.assertEqual(home.ws_counts, baseline.ws_counts)

    async def test_the_external_count_moves_the_global_sources_fingerprint(self):
        prints, snapshot_prints = [], []
        for count in range(3):
            entities = [f"scene.synthetic_cloud_{i}" for i in range(count)]
            home = PlatformHome({e: CLOUD for e in entities}, extra_states=[cloud_scene(e) for e in entities])
            _, snapshot, _, _ = await build(home)
            row = snapshot.global_sources.coverage_for("scene")
            self.assertEqual(row.completeness, "complete")
            self.assertEqual(bool(count), f"scene_external_configuration: {count}" in row.warnings)
            prints.append(snapshot.global_sources.fingerprint)
            snapshot_prints.append(snapshot.fingerprint)
        self.assertEqual(len(set(prints)), 3)
        self.assertEqual(len(set(snapshot_prints)), 1)

    async def test_a_cursor_from_before_the_external_count_is_refused(self):
        # The global sources digest as it was before HAMCP-807 counted external
        # scenes: the same parts without the trailing external_count list.
        current = g._digest

        def earlier_digest(value):
            return current(value[:7] if isinstance(value, list) and len(value) == 8 else value)

        target = "light.synthetic_shared"

        def home():
            extra = [cloud_scene(), *(state(f"scene.synthetic_more_{i}", [target]) for i in range(3))]
            return PlatformHome({"scene.synthetic_cloud_evening": CLOUD}, extra_states=extra)

        async def page(index, cursor=""):
            output = await EntityDependencyAnalysisService(index).analyze(
                entity_id=target, detail_level="evidence", limit=1, cursor=cursor)
            return output.data

        with patch(BLUEPRINT_READER, side_effect=read_blueprint):
            with patch.object(g, "_digest", earlier_digest):
                earlier, *_ = await build(home())
                old = (await page(earlier))["pagination"]["next_cursor"]
            index, *_ = await build(home())
            first = await page(index)
            with self.assertRaises(GovernanceError) as raised:
                await page(index, old)
            self.assertEqual(raised.exception.code, ErrorCode.INVALID_CURSOR)
            self.assertNotEqual(index.snapshot.global_sources.fingerprint,
                                earlier.snapshot.global_sources.fingerprint)
            # A cursor from the current digest on another index of the same home is accepted.
            other, *_ = await build(home())
            fresh = (await page(other))["pagination"]["next_cursor"]
            self.assertTrue(old and fresh)
            self.assertEqual(len((await page(index, fresh))["findings"]), 1)
            self.assertNotEqual((await page(index, fresh))["findings"], first["findings"])

    async def test_the_build_keeps_an_absent_or_home_assistant_bare_scene_partial(self):
        for platform in (None, "homeassistant"):
            with self.subTest(platform=platform):
                _, snapshot, _, _ = await build(
                    PlatformHome({"scene.synthetic_cloud_evening": platform}, extra_states=[cloud_scene()]))
                row = snapshot.global_sources.coverage_for("scene")
                self.assertEqual(row.completeness, "partial")
                self.assertIn("scene_members_not_exposed: 1", row.warnings)


if __name__ == "__main__":
    unittest.main()
