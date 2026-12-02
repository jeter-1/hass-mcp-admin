"""HAMCP-537 (design 9.3): native automation, script and scene search against
the ha-mcp 9.2.0 sub-call, over synthetic trees loaded by Core 2026.11.3.

``docs/evidence/hamcp537/generate_differential_fixtures.py`` loaded each tree
with the pinned Core and ran the pinned component's ``_search_config_surface``
over the loaded entities, for every placed token and a near miss of each,
exact and fuzzy. This test writes each tree to a temporary mount and runs
native search over it, with the states and registry rows Core produced and the
production configuration files reader. The difference from the component's
records must be exactly the declared list, and every row both return must
carry the same score and flags, except a row of a declared name-only entity
(design 7.3): native search does not flag its body and its score is no higher
than the component's. No upstream code runs here.

Every value is synthetic.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests import test_hamcp481_native_search_engine as w3  # noqa: E402
from tests.test_hamcp481_core_reads import entity_row  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence" / "hamcp537"
GOLDEN = EVIDENCE / "differential-golden.json"
PROVENANCE = EVIDENCE / "provenance.json"
BUCKETS = {"automation": "automations", "script": "scripts", "scene": "scenes"}
SIDES = ("native_only", "upstream_only")


def load_golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


class ProvenanceTests(unittest.TestCase):
    """The golden is the one the generator wrote, from the pinned sources."""

    def test_the_golden_matches_its_provenance(self):
        provenance = json.loads(PROVENANCE.read_text(encoding="utf-8"))
        self.assertEqual(hashlib.sha256(GOLDEN.read_bytes()).hexdigest(),
                         provenance["golden"]["sha256"])
        generator = ROOT / provenance["generator"]["path"]
        self.assertEqual(hashlib.sha256(generator.read_bytes()).hexdigest(),
                         provenance["generator"]["sha256"])
        self.assertEqual(provenance["rule"], "generated, never hand-edited")
        self.assertEqual(provenance["runtime"]["homeassistant"], "2026.11.3")
        self.assertEqual(provenance["runtime"]["annotatedyaml"], "1.0.2")
        self.assertEqual(provenance["source"]["commit"],
                         "51e3aac788482a081807591cd5d58d07dc4e540b")

    def test_every_declared_kind_and_variant_is_exercised(self):
        golden = load_golden()
        kinds = {query["kind"] for tree in golden["trees"] for query in tree["queries"]}
        self.assertEqual(kinds, set(golden["kind_rows"]))
        for flag in ("inline_scripts", "packages_dir_named", "odd_include"):
            self.assertEqual({tree["variant"][flag] for tree in golden["trees"]}, {True, False},
                             flag)
        sides = {difference["side"] for tree in golden["trees"]
                 for difference in tree["differences"]}
        self.assertEqual(sides, set(SIDES))

    def test_the_declared_differences_follow_the_kind_rows(self):
        # A difference is declared for a native_only or upstream_only kind,
        # or a fuzzy near miss of a name-only alias, never for a near miss in
        # exact mode.
        golden = load_golden()
        rows = {kind: tuple(value) for kind, value in golden["kind_rows"].items()}
        for tree in golden["trees"]:
            kinds = {(query["query"], query["exact"]): query for query in tree["queries"]}
            for difference in tree["differences"]:
                query = kinds[(difference["query"], difference["exact"])]
                side, row = rows[query["kind"]]
                if side == "name_only_alias":
                    self.assertTrue(query["near"])
                    side = "upstream_only"
                    self.assertIn(difference["entity_id"], tree["name_only"])
                self.assertEqual((difference["side"], difference["row"]), (side, row))
                self.assertIn(difference["entity_id"], query["targets"])
                self.assertFalse(query["near"] and query["exact"])


class DifferentialTests(w3.World):
    """Native search over each golden tree; the difference is the declared one."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mount = tempfile.mkdtemp(prefix="hamcp537-differential-")
        self.addCleanup(shutil.rmtree, self.mount, True)

    def load_tree(self, tree: dict) -> None:
        shutil.rmtree(self.mount)
        os.mkdir(self.mount)
        for relative, text in tree["files"].items():
            path = Path(self.mount, relative)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.values["states"] = [
            {**state, "last_changed": "2026-11-25T11:00:00+00:00",
             "context": {"id": "01JSYNTHETICCONTEXT"}} for state in tree["states"]]
        self.values["config/entity_registry/list"] = [
            entity_row(row["entity_id"], platform=row["platform"], unique_id=row["unique_id"],
                       original_name=row["original_name"], name=row["name"])
            for row in tree["registry"]]
        self.files = functools.partial(config_files.read_bodies, known_secrets=(),
                                       bases=((self.mount, "mount_config"),))

    async def native(self, query: str, exact: bool) -> dict:
        result = await self.go(query=query, search_types=list(BUCKETS), exact_match=exact,
                               limit=10_000)
        rows = {}
        for bucket in BUCKETS.values():
            for row in result[bucket]:
                if row["match_in_references"]:
                    continue
                self.assertNotIn(row["entity_id"], rows)
                rows[row["entity_id"]] = (row["score"], row["match_in_name"],
                                          row["match_in_config"])
        return rows

    async def check_tree(self, tree: dict) -> int:
        self.load_tree(tree)
        declared: dict = {}
        for difference in tree["differences"]:
            key = (difference["query"], difference["exact"])
            declared.setdefault(key, set()).add((difference["side"], difference["entity_id"]))
        compared = 0
        name_only = set(tree["name_only"])
        # The Core-side environment is set: native search never resolves it.
        with patch.dict(os.environ, tree["env"]):
            for query in tree["queries"]:
                upstream = {record["entity_id"]: (record["score"], record["match_in_name"],
                                                  record["match_in_config"])
                            for record in query["records"]}
                native = await self.native(query["query"], query["exact"])
                found = ({("native_only", entity_id) for entity_id in native.keys() - upstream.keys()}
                         | {("upstream_only", entity_id)
                            for entity_id in upstream.keys() - native.keys()})
                where = f"seed {tree['seed']} {query['kind']} {query['query']!r} exact={query['exact']}"
                self.assertEqual(found, declared.get((query["query"], query["exact"]), set()), where)
                for entity_id in native.keys() & upstream.keys():
                    if entity_id in name_only:
                        score, in_name, in_config = native[entity_id]
                        self.assertEqual(in_name, upstream[entity_id][1], f"{where} {entity_id}")
                        self.assertFalse(in_config, f"{where} {entity_id}")
                        self.assertLessEqual(score, upstream[entity_id][0], f"{where} {entity_id}")
                    else:
                        self.assertEqual(native[entity_id], upstream[entity_id],
                                         f"{where} {entity_id}")
                    compared += 1
        return compared

    async def test_each_tree_differs_from_the_component_by_the_declared_list_only(self):
        golden = load_golden()
        compared = 0
        for tree in golden["trees"]:
            with self.subTest(seed=tree["seed"]):
                compared += await self.check_tree(tree)
        # The comparison is not vacuous: rows both return are compared.
        self.assertGreater(compared, 0)

    async def test_a_resolved_value_in_the_files_would_be_caught(self):
        # Negative control: write a root string secret's value in place of
        # its reference; the declared list no longer holds.
        tree = load_golden()["trees"][0]
        query = next(item for item in tree["queries"]
                     if item["kind"] == "root_secret_string" and not item["near"] and item["exact"])
        text = tree["files"]["automations.yaml"]
        reference = next(line for line in text.splitlines() if "message: !secret " in line)
        changed = {**tree, "files": {**tree["files"], "automations.yaml": text.replace(
            reference, reference.split("!secret")[0] + query["query"])}}
        with self.assertRaises(AssertionError):
            await self.check_tree(changed)


if __name__ == "__main__":
    unittest.main()
