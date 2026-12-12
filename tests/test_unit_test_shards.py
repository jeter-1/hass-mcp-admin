"""Sharded unit-suite completeness proof; synthetic disposable repositories only."""

import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/unit_test_shards.py"
spec = importlib.util.spec_from_file_location("unit_test_shards", SCRIPT)
shards = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shards)

MODULES = {
    "test_alpha.py": """
import os
import unittest

class Alpha(unittest.TestCase):
    def test_one(self):
        self.assertEqual(1, 1)

    def test_two(self):
        self.assertFalse(os.environ.get("SYNTHETIC_FAIL"), "synthetic failure")
""",
    "test_beta.py": """
import unittest

class Beta(unittest.TestCase):
    def test_runs(self):
        self.assertTrue(True)

    @unittest.skip("synthetic skip")
    def test_skipped(self):
        raise AssertionError("not reached")
""",
    "test_delta.py": """
import unittest

class Delta(unittest.TestCase):
    def test_runs(self):
        with self.subTest(case=1):
            self.assertTrue(True)
""",
    "test_gamma.py": """
import unittest
from support.real_time import real_time_measurement

class Gamma(unittest.TestCase):
    @real_time_measurement("synthetic latency bound")
    def test_measured(self):
        self.assertTrue(True)

    def test_unmarked_neighbor(self):
        self.assertTrue(True)
""",
}


SPLIT_MODULES = {
    "test_heavy.py": """
import unittest
from support.real_time import real_time_measurement

class Heavy(unittest.TestCase):
    def test_a_slow(self):
        self.assertTrue(True)

    def test_b_medium(self):
        self.assertTrue(True)

    def test_c_medium(self):
        self.assertTrue(True)

    @real_time_measurement("synthetic latency bound")
    def test_d_measured(self):
        self.assertTrue(True)
""",
    "test_light.py": """
import unittest

class Light(unittest.TestCase):
    def test_runs(self):
        self.assertTrue(True)
""",
}
SPLIT_PLAN = {
    "schema_version": 1, "general_shards": 2, "default_module_seconds": 1,
    "module_seconds": {"test_heavy": 12, "test_light": 1},
    "split_modules": ["test_heavy"],
    "test_seconds": {"test_heavy.Heavy.test_a_slow": 8, "test_heavy.Heavy.test_b_medium": 3},
}


class ShardFixture(unittest.TestCase):
    MODULES = MODULES
    PLAN = {
        "schema_version": 1, "general_shards": 2, "default_module_seconds": 1,
        "module_seconds": {"test_alpha": 5, "test_beta": 3, "test_delta": 1},
    }

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name) / "source"
        tests = cls.root / "tests"
        (tests / "support").mkdir(parents=True)
        (tests / "support" / "__init__.py").write_text("")
        shutil.copyfile(ROOT / "tests/support/real_time.py", tests / "support" / "real_time.py")
        for name, body in cls.MODULES.items():
            (tests / name).write_text(body.lstrip())
        (cls.root / "ci").mkdir()
        (cls.root / shards.PLAN_FILE).write_text(json.dumps(cls.PLAN))
        cls.git("init", "-q")
        cls.git("config", "user.name", "Synthetic test")
        cls.git("config", "user.email", "synthetic@example.invalid")
        cls.git("add", ".")
        cls.git("commit", "-qm", "Synthetic source")
        cls.head = cls.git("rev-parse", "HEAD")
        cls.env = {**os.environ, "GITHUB_RUN_ID": "1001", "GITHUB_RUN_ATTEMPT": "1"}
        cls.env.pop("SYNTHETIC_FAIL", None)
        cls.manifests = {}
        for shard in range(3):
            result = cls.cli("run", "--shard", str(shard), "--output", str(cls.out(f"m{shard}.json")))
            assert result.returncode == 0, result.stderr
            cls.manifests[shard] = json.loads(cls.out(f"m{shard}.json").read_text())

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def git(cls, *args):
        return subprocess.check_output(["git", "-C", str(cls.root), *args],
                                       stderr=subprocess.DEVNULL, text=True).strip()

    @classmethod
    def out(cls, name):
        return Path(cls.temp.name) / "out" / name

    @classmethod
    def cli(cls, *args, env=None, root=None):
        return subprocess.run([sys.executable, str(SCRIPT), *args, "--repo-root", str(root or cls.root)],
                              env=env or cls.env, cwd=str(root or cls.root), capture_output=True,
                              text=True, timeout=120)

    def aggregate(self, manifests, env=None, root=None, binding=None):
        directory = Path(tempfile.mkdtemp(dir=self.temp.name))
        for index, manifest in enumerate(manifests):
            (directory / f"shard-{index}").mkdir()
            (directory / f"shard-{index}" / "manifest.json").write_text(json.dumps(manifest))
        binding_args = ("--binding", binding) if binding else ()
        return self.cli("aggregate", "--manifests", str(directory), *binding_args, env=env, root=root)

    def assertRefused(self, result, category):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("refused: " + category, result.stderr)

    def copies(self):
        return [json.loads(json.dumps(self.manifests[i])) for i in range(3)]

    def with_plan(self, name, **changes):
        clone = Path(self.temp.name) / name
        shutil.copytree(self.root, clone)
        (clone / shards.PLAN_FILE).write_text(json.dumps({**self.PLAN, **changes}))
        return clone


class UnitTestShardTests(ShardFixture):

    def test_complete_successful_shards_prove_full_discovery(self):
        result = self.aggregate(self.copies())
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertEqual(summary["result"], "success")
        self.assertEqual(summary["source_sha"], self.head)
        self.assertEqual(summary["discovered_count"], 7)
        self.assertEqual(summary["shard_count"], 3)
        executed = sorted(row[0] for m in self.manifests.values() for row in m["executed"])
        self.assertEqual(len(executed), 7)
        self.assertEqual(len(set(executed)), 7)

    def test_union_equals_unsharded_discovery(self):
        unsharded = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"], cwd=self.root,
            env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(unsharded.returncode, 0, unsharded.stderr)
        listed = sorted(line.split(" ... ")[0].split(" (", 1)[1].rstrip(")")
                        for line in unsharded.stderr.splitlines() if " ... " in line)
        executed = sorted(test_id for m in self.manifests.values() for test_id, _ in m["executed"])
        self.assertEqual(len(listed), 7)
        self.assertEqual(executed, listed)

    def test_real_time_module_is_isolated_in_last_shard(self):
        self.assertEqual(sorted(t for t, _ in self.manifests[2]["executed"]),
                         ["test_gamma.Gamma.test_measured", "test_gamma.Gamma.test_unmarked_neighbor"])
        for shard in (0, 1):
            self.assertFalse(any(t.startswith("test_gamma.") for t, _ in self.manifests[shard]["executed"]))

    def test_plan_is_deterministic_and_balanced_by_weight(self):
        first = json.loads(self.cli("describe").stdout)
        second = json.loads(self.cli("describe").stdout)
        self.assertEqual(first, second)
        self.assertEqual(first["units"], {"test_alpha": 0, "test_beta": 1, "test_delta": 1, "test_gamma": 2})
        self.assertEqual(json.loads(self.cli("count").stdout), [0, 1, 2])

    def test_missing_shard_is_refused(self):
        self.assertRefused(self.aggregate(self.copies()[:2]), "shard_manifest_count_mismatch")

    def test_duplicate_shard_is_refused(self):
        manifests = self.copies()
        manifests[2] = manifests[1]
        self.assertRefused(self.aggregate(manifests), "shard_index_invalid_or_duplicate")

    def test_wrong_run_attempt_or_commit_is_refused(self):
        self.assertRefused(self.aggregate(self.copies(), env={**self.env, "GITHUB_RUN_ATTEMPT": "2"}),
                           "shard_run_mismatch")
        self.assertRefused(self.aggregate(self.copies(), env={**self.env, "GITHUB_RUN_ID": "1002"}),
                           "shard_run_mismatch")
        manifests = self.copies()
        manifests[0]["source_sha"] = "0" * 40
        self.assertRefused(self.aggregate(manifests), "shard_source_mismatch")

    def test_dropped_extra_or_repeated_execution_is_refused(self):
        manifests = self.copies()
        manifests[0]["executed"].pop()
        self.assertRefused(self.aggregate(manifests), "shard_execution_incomplete_or_extra")
        manifests = self.copies()
        manifests[0]["executed"].append(manifests[1]["executed"][0])
        self.assertRefused(self.aggregate(manifests), "shard_execution_incomplete_or_extra")
        manifests = self.copies()
        manifests[0]["executed"].append(manifests[0]["executed"][0])
        self.assertRefused(self.aggregate(manifests), "test_executed_more_than_once")

    def test_reassigned_plan_is_refused(self):
        manifests = self.copies()
        moved = manifests[1]["assigned"].pop()
        manifests[0]["assigned"] = sorted(manifests[0]["assigned"] + [moved])
        self.assertRefused(self.aggregate(manifests), "shard_assignment_mismatch")
        manifests = self.copies()
        manifests[0]["plan_sha256"] = "0" * 64
        self.assertRefused(self.aggregate(manifests), "shard_discovery_or_plan_mismatch")

    def test_failed_outcome_or_unsuccessful_shard_is_refused(self):
        for outcome in ("failure", "error", "unexpected_success"):
            manifests = self.copies()
            manifests[1]["executed"][0][1] = outcome
            self.assertRefused(self.aggregate(manifests), "test_did_not_succeed")
        manifests = self.copies()
        manifests[1]["was_successful"] = False
        self.assertRefused(self.aggregate(manifests), "shard_did_not_succeed")
        manifests = self.copies()
        manifests[1]["unattributed_errors"] = 1
        self.assertRefused(self.aggregate(manifests), "shard_fixture_error")

    def test_real_failing_test_fails_shard_and_aggregate(self):
        env = {**self.env, "SYNTHETIC_FAIL": "1"}
        shard = self.manifests[0]["assigned"]
        self.assertIn("test_alpha.Alpha.test_two", shard)
        output = self.out("failing.json")
        result = self.cli("run", "--shard", "0", "--output", str(output), env=env)
        self.assertEqual(result.returncode, 1)
        failing = json.loads(output.read_text())
        self.assertIn(["test_alpha.Alpha.test_two", "failure"], failing["executed"])
        self.assertFalse(failing["was_successful"])
        manifests = self.copies()
        manifests[0] = failing
        self.assertRefused(self.aggregate(manifests), "test_did_not_succeed")

    def test_suite_changed_after_shards_ran_is_refused(self):
        clone = Path(self.temp.name) / "changed"
        shutil.copytree(self.root, clone)
        (clone / "tests" / "test_epsilon.py").write_text(
            "import unittest\n\nclass Epsilon(unittest.TestCase):\n    def test_new(self):\n        pass\n")
        self.assertRefused(self.aggregate(self.copies(), root=clone), "shard_discovery_or_plan_mismatch")

    def test_import_failure_is_a_failing_test_not_a_silent_omission(self):
        clone = Path(self.temp.name) / "broken"
        shutil.copytree(self.root, clone)
        (clone / "tests" / "test_broken.py").write_text("import module_that_does_not_exist\n")
        subprocess.check_call(["git", "-C", str(clone), "add", "."], stdout=subprocess.DEVNULL)
        subprocess.check_call(["git", "-C", str(clone), "commit", "-qm", "broken"], stdout=subprocess.DEVNULL)
        plan = json.loads(self.cli("describe", root=clone).stdout)
        self.assertIn("test_broken", plan["units"])
        shard = plan["units"]["test_broken"]
        output = self.out("broken.json")
        result = self.cli("run", "--shard", str(shard), "--output", str(output), root=clone)
        self.assertEqual(result.returncode, 1)
        self.assertIn(["unittest.loader._FailedTest.test_broken", "error"],
                      json.loads(output.read_text())["executed"])

    def test_malformed_manifest_and_plan_are_refused(self):
        directory = Path(tempfile.mkdtemp(dir=self.temp.name))
        (directory / "bad.json").write_text("{not json")
        self.assertRefused(self.cli("aggregate", "--manifests", str(directory)), "shard_manifest_malformed")
        clone = Path(self.temp.name) / "noplan"
        shutil.copytree(self.root, clone)
        (clone / shards.PLAN_FILE).unlink()
        self.assertRefused(self.cli("count", root=clone), "plan_file_unavailable")

    def test_missing_run_identity_is_refused(self):
        env = {k: v for k, v in self.env.items() if k != "GITHUB_RUN_ID"}
        self.assertRefused(self.aggregate(self.copies(), env=env), "invalid_run_identity")

    def clone_with_commit(self, name, *paths):
        clone = Path(self.temp.name) / name
        shutil.copytree(self.root, clone)
        for path in paths:
            (clone / path).write_text("synthetic non-test file\n")
            subprocess.check_call(["git", "-C", str(clone), "add", path], stdout=subprocess.DEVNULL)
        subprocess.check_call(["git", "-C", str(clone), "commit", "--allow-empty", "-qm", name],
                              stdout=subprocess.DEVNULL)
        return clone

    def test_manifests_name_the_tested_tree(self):
        tree = self.git("rev-parse", "HEAD^{tree}")
        self.assertEqual({manifest["source_tree"] for manifest in self.manifests.values()}, {tree})

    def test_tree_binding_accepts_the_same_tree_under_another_commit(self):
        # HAMCP-365: a pull-request run tests GitHub's merge commit, whose tree equals the head's.
        tree = self.git("rev-parse", "HEAD^{tree}")
        clone = self.clone_with_commit("same-tree")
        self.assertNotEqual(subprocess.check_output(["git", "-C", str(clone), "rev-parse", "HEAD"], text=True).strip(),
                            self.head)
        for root in (self.root, clone):
            with self.subTest(root=root.name):
                result = self.aggregate(self.copies(), root=root, binding="tree")
                self.assertEqual(result.returncode, 0, result.stderr)
                summary = json.loads(result.stdout)
                self.assertEqual(summary["binding"], "tree")
                self.assertEqual(summary["ci_source_sha"], self.head)
                self.assertEqual(summary["source_tree"], tree)
                self.assertNotIn("source_sha", summary)
                self.assertEqual(summary["outcomes"], {"expected_failure": 0, "skipped": 1, "success": 6})
                self.assertEqual((summary["run_id"], summary["run_attempt"]), ("1001", "1"))
        # The default commit binding, which CI uses, still refuses the other commit.
        self.assertRefused(self.aggregate(self.copies(), root=clone), "shard_source_mismatch")

    def test_tree_binding_refuses_another_tree_or_a_manifest_without_one(self):
        # notes.txt changes neither discovery nor the plan, only the tree.
        clone = self.clone_with_commit("other-tree", "notes.txt")
        self.assertRefused(self.aggregate(self.copies(), root=clone, binding="tree"), "shard_source_tree_mismatch")
        manifests = self.copies()
        del manifests[1]["source_tree"]
        self.assertRefused(self.aggregate(manifests, binding="tree"), "shard_source_tree_missing")
        manifests = self.copies()
        manifests[1]["source_tree"] = None
        self.assertRefused(self.aggregate(manifests, binding="tree"), "shard_source_tree_mismatch")

    def test_tree_binding_refuses_an_invalid_or_mixed_ci_commit(self):
        for value in ("x", None, 40, "0" * 39, "A" * 40, self.head + "\n"):
            with self.subTest(source_sha=value):
                manifests = self.copies()
                manifests[2]["source_sha"] = value
                self.assertRefused(self.aggregate(manifests, binding="tree"), "shard_source_invalid")
        manifests = self.copies()
        manifests[2]["source_sha"] = "0" * 40
        self.assertRefused(self.aggregate(manifests, binding="tree"), "shard_source_mixed")

    def test_tree_binding_keeps_every_completeness_check(self):
        self.assertRefused(self.aggregate(self.copies()[:2], binding="tree"), "shard_manifest_count_mismatch")
        self.assertRefused(self.aggregate(self.copies(), env={**self.env, "GITHUB_RUN_ATTEMPT": "2"}, binding="tree"),
                           "shard_run_mismatch")
        manifests = self.copies()
        manifests[0]["executed"].pop()
        self.assertRefused(self.aggregate(manifests, binding="tree"), "shard_execution_incomplete_or_extra")
        manifests = self.copies()
        manifests[0]["plan_sha256"] = "0" * 64
        self.assertRefused(self.aggregate(manifests, binding="tree"), "shard_discovery_or_plan_mismatch")
        manifests = self.copies()
        manifests[1]["executed"][0][1] = "failure"
        self.assertRefused(self.aggregate(manifests, binding="tree"), "test_did_not_succeed")
        manifests = self.copies()
        manifests[1]["was_successful"] = False
        self.assertRefused(self.aggregate(manifests, binding="tree"), "shard_did_not_succeed")

    def test_unknown_binding_is_refused(self):
        # Rejected before any discovery, so this stays in-process.
        with self.assertRaisesRegex(shards.Refusal, "^invalid_binding$"):
            shards.verify(self.root, [], self.env, binding="merge")
        result = self.cli("aggregate", "--manifests", str(self.out("absent")), "--binding", "merge")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("invalid choice", result.stderr)


class SplitModuleShardTests(ShardFixture):
    MODULES = SPLIT_MODULES
    PLAN = SPLIT_PLAN

    def executed(self, shard):
        return sorted(t for t, _ in self.manifests[shard]["executed"])

    def test_split_module_tests_are_balanced_individually(self):
        plan = json.loads(self.cli("describe").stdout)["units"]
        # Weights: a_slow 8, b_medium 3, c_medium 12/4 = 3 (module weight per test), light 1.
        self.assertEqual(plan, {
            "test_heavy.Heavy.test_a_slow": 0,
            "test_heavy.Heavy.test_b_medium": 1,
            "test_heavy.Heavy.test_c_medium": 1,
            "test_heavy.Heavy.test_d_measured": 2,
            "test_light": 1,
        })
        self.assertEqual(self.executed(0), ["test_heavy.Heavy.test_a_slow"])
        self.assertEqual(self.executed(1), ["test_heavy.Heavy.test_b_medium",
                                            "test_heavy.Heavy.test_c_medium", "test_light.Light.test_runs"])

    def test_real_time_test_in_split_module_isolates_only_that_test(self):
        self.assertEqual(self.executed(2), ["test_heavy.Heavy.test_d_measured"])

    def test_split_union_is_complete_and_aggregates(self):
        result = self.aggregate(self.copies())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["discovered_count"], 5)
        executed = [t for m in self.manifests.values() for t, _ in m["executed"]]
        self.assertEqual(len(executed), 5)
        self.assertEqual(len(set(executed)), 5)

    def test_reassigned_split_test_is_refused(self):
        manifests = self.copies()
        manifests[1]["assigned"].remove("test_heavy.Heavy.test_b_medium")
        manifests[0]["assigned"] = sorted(manifests[0]["assigned"] + ["test_heavy.Heavy.test_b_medium"])
        self.assertRefused(self.aggregate(manifests), "shard_assignment_mismatch")

    def test_changed_split_plan_changes_identity_and_is_refused(self):
        clone = self.with_plan("unsplit", split_modules=[], test_seconds={})
        self.assertRefused(self.aggregate(self.copies(), root=clone), "shard_discovery_or_plan_mismatch")

    def test_invalid_split_configuration_is_refused(self):
        cases = (
            ({"split_modules": "test_heavy"}, "plan_file_split_modules"),
            ({"split_modules": ["test_heavy", "test_heavy"]}, "plan_file_split_modules"),
            ({"split_modules": [1]}, "plan_file_split_modules"),
            ({"test_seconds": {"test_light.Light.test_runs": 1}}, "plan_file_test_weights"),
            ({"test_seconds": {"test_heavy.Heavy.test_a_slow": -1}}, "plan_file_test_weights"),
            ({"test_seconds": {"test_heavy.Heavy.test_a_slow": "8"}}, "plan_file_test_weights"),
            ({"test_seconds": []}, "plan_file_test_weights"),
        )
        for index, (changes, category) in enumerate(cases):
            with self.subTest(changes=changes):
                self.assertRefused(self.cli("describe", root=self.with_plan(f"bad{index}", **changes)), category)


SKIP_PLAN = {"schema_version": 1, "general_shards": 1, "default_module_seconds": 1, "module_seconds": {}}

CLASS_SKIP = {
    "test_cls.py": """
import unittest

class Sample(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise unittest.SkipTest("synthetic optional prerequisite absent")

    def test_one(self):
        self.fail("must not run")

    def test_two(self):
        self.fail("must not run")

class SampleExtra(unittest.TestCase):
    def test_runs(self):
        self.assertTrue(True)
""",
}

MODULE_SKIP = {
    "test_mod.py": """
import unittest

def setUpModule():
    raise unittest.SkipTest("synthetic optional prerequisite absent")

class First(unittest.TestCase):
    def test_a(self):
        self.fail("must not run")

    def test_b(self):
        self.fail("must not run")

class Second(unittest.TestCase):
    def test_c(self):
        self.fail("must not run")
""",
    "test_mod_extra.py": """
import unittest

class Extra(unittest.TestCase):
    def test_runs(self):
        self.assertTrue(True)
""",
}

SUBTEST_SKIP = {
    "test_sub.py": """
import unittest

class Sample(unittest.TestCase):
    def test_example(self):
        with self.subTest(case="optional"):
            self.skipTest("synthetic optional prerequisite absent")
        with self.subTest(case="available"):
            self.assertTrue(True)

    def test_plain(self):
        self.assertTrue(True)
""",
}

SUBTEST_SKIP_AND_FAILURE = {
    "test_sub.py": """
import unittest

class Sample(unittest.TestCase):
    def test_example(self):
        with self.subTest(case="optional"):
            self.skipTest("synthetic optional prerequisite absent")
        with self.subTest(case="broken"):
            self.fail("synthetic failure")
        with self.subTest(case="available"):
            self.assertTrue(True)
""",
}

CLASS_SETUP_ERROR = {
    "test_cls.py": """
import unittest

class Sample(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise RuntimeError("synthetic fixture error")

    def test_one(self):
        self.assertTrue(True)

class SampleExtra(unittest.TestCase):
    def test_runs(self):
        self.assertTrue(True)
""",
}

MODULE_SETUP_ERROR = {
    "test_mod.py": """
import unittest

def setUpModule():
    raise RuntimeError("synthetic fixture error")

class First(unittest.TestCase):
    def test_a(self):
        self.assertTrue(True)
""",
    "test_mod_extra.py": MODULE_SKIP["test_mod_extra.py"],
}

SKIP_BESIDE_NEVER_RUN = {
    "test_cls.py": CLASS_SKIP["test_cls.py"] + """
class Unready(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise RuntimeError("synthetic fixture error")

    def test_never_runs(self):
        self.assertTrue(True)
""",
}


class SkipAccountingTests(unittest.TestCase):
    """Synthetic suites through the real runner and aggregator, against plain unittest."""

    def suite(self, modules):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.root = self.temp / "source"
        (self.root / "tests").mkdir(parents=True)
        for name, body in modules.items():
            (self.root / "tests" / name).write_text(body.lstrip())
        (self.root / "ci").mkdir()
        (self.root / shards.PLAN_FILE).write_text(json.dumps(SKIP_PLAN))
        for args in (("init", "-q"), ("config", "user.name", "Synthetic test"),
                     ("config", "user.email", "synthetic@example.invalid"), ("add", "."),
                     ("commit", "-qm", "Synthetic source")):
            subprocess.check_call(["git", "-C", str(self.root), *args], stdout=subprocess.DEVNULL)
        self.env = {**os.environ, "GITHUB_RUN_ID": "2001", "GITHUB_RUN_ATTEMPT": "1"}
        self.manifests, self.shard_codes = [], []
        for shard in json.loads(self.cli("count").stdout):
            output = self.temp / "out" / f"m{shard}.json"
            self.shard_codes.append(self.cli("run", "--shard", str(shard), "--output", str(output)).returncode)
            self.manifests.append(json.loads(output.read_text()))
        self.plain = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=self.root,
                                    env=self.env, capture_output=True, text=True, timeout=120)
        result = self.aggregate(self.manifests)
        self.assertEqual(result.returncode == 0, self.plain.returncode == 0,
                         "sharded verdict differs from plain unittest:\n" + result.stderr + self.plain.stderr)
        return result

    def cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args, "--repo-root", str(self.root)], env=self.env,
                              cwd=str(self.root), capture_output=True, text=True, timeout=120)

    def aggregate(self, manifests):
        directory = Path(tempfile.mkdtemp(dir=self.temp))
        for index, manifest in enumerate(manifests):
            (directory / f"shard-{index}.json").write_text(json.dumps(manifest))
        return self.cli("aggregate", "--manifests", str(directory))

    def rows(self):
        return sorted(row for manifest in self.manifests for row in manifest["executed"])

    def assertAccepted(self, result, rows):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.plain.returncode, 0, self.plain.stderr)
        self.assertEqual(self.shard_codes, [0, 0])
        self.assertEqual(self.rows(), sorted(rows))
        self.assertEqual([m["unattributed_errors"] for m in self.manifests], [0, 0])

    def assertRefused(self, result, category):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("refused: " + category, result.stderr)
        self.assertNotEqual(self.plain.returncode, 0)

    def test_class_setup_skip_records_only_that_class_as_skipped(self):
        result = self.suite(CLASS_SKIP)
        self.assertAccepted(result, [["test_cls.Sample.test_one", "skipped"],
                                     ["test_cls.Sample.test_two", "skipped"],
                                     ["test_cls.SampleExtra.test_runs", "success"]])
        self.assertIn("OK (skipped=1)", self.plain.stderr)

    def test_module_setup_skip_records_only_that_module_as_skipped(self):
        result = self.suite(MODULE_SKIP)
        self.assertAccepted(result, [["test_mod.First.test_a", "skipped"], ["test_mod.First.test_b", "skipped"],
                                     ["test_mod.Second.test_c", "skipped"],
                                     ["test_mod_extra.Extra.test_runs", "success"]])

    def test_skipped_subtest_leaves_parent_successful_without_extra_rows(self):
        result = self.suite(SUBTEST_SKIP)
        self.assertAccepted(result, [["test_sub.Sample.test_example", "success"],
                                     ["test_sub.Sample.test_plain", "success"]])
        self.assertIn("OK (skipped=1)", self.plain.stderr)

    def test_failing_subtest_beside_skipped_subtest_fails_parent(self):
        result = self.suite(SUBTEST_SKIP_AND_FAILURE)
        self.assertRefused(result, "test_did_not_succeed")
        self.assertEqual(self.rows(), [["test_sub.Sample.test_example", "failure"]])
        self.assertEqual(self.shard_codes[0], 1)
        self.assertFalse(self.manifests[0]["was_successful"])

    def test_class_setup_error_is_refused(self):
        result = self.suite(CLASS_SETUP_ERROR)
        self.assertRefused(result, "shard_execution_incomplete_or_extra")
        self.assertEqual(self.rows(), [["test_cls.SampleExtra.test_runs", "success"]])
        self.assertEqual(self.manifests[0]["unattributed_errors"], 1)
        self.assertFalse(self.manifests[0]["was_successful"])
        self.assertEqual(self.shard_codes[0], 1)

    def test_module_setup_error_is_refused(self):
        result = self.suite(MODULE_SETUP_ERROR)
        self.assertRefused(result, "shard_execution_incomplete_or_extra")
        self.assertEqual(self.rows(), [["test_mod_extra.Extra.test_runs", "success"]])
        self.assertEqual(self.manifests[0]["unattributed_errors"], 1)
        self.assertFalse(self.manifests[0]["was_successful"])

    def test_assigned_test_that_never_ran_is_refused_beside_a_recognized_skip(self):
        result = self.suite(SKIP_BESIDE_NEVER_RUN)
        self.assertRefused(result, "shard_execution_incomplete_or_extra")
        self.assertIn("test_cls.Unready.test_never_runs", self.manifests[0]["assigned"])
        self.assertNotIn("test_cls.Unready.test_never_runs", [t for t, _ in self.manifests[0]["executed"]])
        self.assertIn(["test_cls.Sample.test_one", "skipped"], self.manifests[0]["executed"])

    def test_forged_or_dropped_skip_rows_are_refused(self):
        self.suite(CLASS_SKIP)
        manifests = json.loads(json.dumps(self.manifests))
        manifests[0]["executed"] = [r for r in manifests[0]["executed"] if r[0] != "test_cls.Sample.test_two"]
        self.assertIn("refused: shard_execution_incomplete_or_extra", self.aggregate(manifests).stderr)
        manifests = json.loads(json.dumps(self.manifests))
        manifests[0]["executed"].append(["test_cls.Sample.test_two", "skipped"])
        self.assertIn("refused: test_executed_more_than_once", self.aggregate(manifests).stderr)

    def test_fixture_skip_attribution_uses_each_test_identity(self):
        class Skipped(unittest.TestCase):
            def test_x(self):
                pass

        class SkippedTwin(unittest.TestCase):
            def test_x(self):
                pass

        Skipped._classSetupFailed = True
        SkippedTwin._classSetupFailed = True
        result = shards.RecordingResult(io.StringIO(), True, 0)
        result.fixture_skips.add(f"setUpClass ({unittest.util.strclass(Skipped)})")
        cases = [Skipped("test_x"), SkippedTwin("test_x")]
        self.assertEqual(shards.fixture_skipped(cases, result), [[cases[0].id(), "skipped"]])
        result.started.add(cases[0].id())
        self.assertEqual(shards.fixture_skipped(cases, result), [])
        result.started.clear()
        result.fixture_errors.add(f"setUpClass ({unittest.util.strclass(Skipped)})")
        self.assertEqual(shards.fixture_skipped(cases, result), [])
        result.fixture_errors.clear()
        Skipped._classSetupFailed = False
        self.assertEqual(shards.fixture_skipped(cases, result), [])


WEIGH_PLAN = {
    "_comment": "synthetic", "schema_version": 1, "general_shards": 2, "default_module_seconds": 4,
    "split_modules": ["test_split"],
    "module_seconds": {"test_alpha": 9, "test_gone": 3, "test_split": 9},
    "test_seconds": {"test_split.S.test_a": 6},
}


def weigh_run(run_id, shards_durations, attempt="1", successful=True):
    """Synthetic manifests of one CI run: one {test id: seconds} mapping per shard."""

    return [{"schema_version": 1, "run_id": run_id, "run_attempt": attempt, "shard": shard,
             "shard_count": len(shards_durations), "assigned": sorted(durations),
             "durations": dict(durations), "was_successful": successful}
            for shard, durations in enumerate(shards_durations)]


RUN_A = weigh_run("3001", [{"test_alpha.A.test_one": 1.0, "test_alpha.A.test_two": 2.0},
                           {"test_beta.B.test_one": 0.5, "test_split.S.test_a": 4.0, "test_split.S.test_b": 1.0},
                           {"test_gamma.G.test_measured": 0.25}])
RUN_B = weigh_run("3002", [{"test_alpha.A.test_one": 2.0, "test_alpha.A.test_two": 3.0},
                           {"test_beta.B.test_one": 1.5, "test_split.S.test_a": 6.0, "test_split.S.test_b": 2.0},
                           {"test_gamma.G.test_measured": 0.75}])
RUN_C = weigh_run("3003", [{"test_alpha.A.test_one": 10.0, "test_alpha.A.test_two": 10.0},
                           {"test_split.S.test_a": 5.0, "test_split.S.test_b": 6.0},
                           {"test_gamma.G.test_measured": 0.5}])


class WeighTests(unittest.TestCase):
    """HAMCP-702: re-derive plan weights from successful CI shard manifests (synthetic only)."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "source"
        (self.root / "ci").mkdir(parents=True)
        self.plan_text = json.dumps(WEIGH_PLAN, indent=1) + "\n"
        (self.root / shards.PLAN_FILE).write_text(self.plan_text)
        self.manifests = Path(temp.name) / "manifests"

    def cli(self, runs, *args):
        for run, manifests in enumerate(runs):
            for index, manifest in enumerate(manifests):
                path = self.manifests / f"run-{run}" / f"manifest-{index}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(manifest))
        self.manifests.mkdir(exist_ok=True)
        return subprocess.run([sys.executable, str(SCRIPT), "weigh", "--manifests", str(self.manifests), *args,
                               "--repo-root", str(self.root)], capture_output=True, text=True, timeout=120)

    def assertRefused(self, result, category):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("refused: " + category, result.stderr)
        self.assertEqual((self.root / shards.PLAN_FILE).read_text(), self.plan_text)

    def weighed(self, *runs):
        return shards.weigh(self.root, [manifest for run in runs for manifest in run])

    def test_module_and_split_test_weights_are_medians_of_per_run_sums(self):
        value = self.weighed(RUN_A, RUN_B, RUN_C)
        self.assertEqual(value["module_seconds"], {
            "test_alpha": 5.0, "test_beta": 1.0, "test_gamma": 0.5, "test_split": 8.0})
        self.assertEqual(value["test_seconds"], {"test_split.S.test_a": 5.0, "test_split.S.test_b": 2.0})

    def test_even_run_count_takes_the_mean_of_the_middle_pair(self):
        value = self.weighed(RUN_A, RUN_B)
        self.assertEqual(value["module_seconds"]["test_alpha"], 4.0)
        self.assertEqual(value["test_seconds"]["test_split.S.test_b"], 1.5)

    def test_module_missing_from_a_run_is_weighed_over_the_runs_that_ran_it(self):
        self.assertEqual(self.weighed(RUN_A, RUN_B, RUN_C)["module_seconds"]["test_beta"], 1.0)

    def test_plan_settings_are_kept_and_measured_modules_replace_the_old_weights(self):
        value = self.weighed(RUN_A)
        for key in ("schema_version", "general_shards", "default_module_seconds", "split_modules"):
            self.assertEqual(value[key], WEIGH_PLAN[key])
        self.assertNotIn("test_gone", value["module_seconds"])
        self.assertIn("HAMCP-702", value["_comment"])
        self.assertIn("3001", value["_comment"])

    def test_weights_are_rounded_to_hundredths(self):
        run = weigh_run("3004", [{"test_alpha.A.test_one": 0.123, "test_alpha.A.test_two": 0.0049},
                                 {"test_split.S.test_a": 0.006}])
        value = self.weighed(run)
        self.assertEqual(value["module_seconds"]["test_alpha"], 0.13)
        self.assertEqual(value["test_seconds"]["test_split.S.test_a"], 0.01)

    def test_write_replaces_the_plan_with_a_loadable_one(self):
        result = self.cli([RUN_A, RUN_B, RUN_C], "--write")
        self.assertEqual(result.returncode, 0, result.stderr)
        written = (self.root / shards.PLAN_FILE).read_text()
        self.assertEqual(json.loads(written), self.weighed(RUN_A, RUN_B, RUN_C))
        self.assertTrue(written.endswith("}\n"))
        general, weights, default, split, tests = shards.load_plan_file(self.root)
        self.assertEqual((general, default, split), (2, 4, frozenset({"test_split"})))
        self.assertEqual(weights["test_alpha"], 5.0)
        self.assertIn("3 runs", result.stdout)

    def test_without_write_prints_the_plan_and_leaves_the_file(self):
        result = self.cli([RUN_A])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), self.weighed(RUN_A))
        self.assertEqual((self.root / shards.PLAN_FILE).read_text(), self.plan_text)

    def test_attempts_of_one_run_are_separate_runs(self):
        value = self.weighed(RUN_A, weigh_run("3001", [{"test_alpha.A.test_one": 7.0}], attempt="2"))
        self.assertEqual(value["module_seconds"]["test_alpha"], 5.0)

    def test_no_manifests_is_refused(self):
        self.assertRefused(self.cli([], "--write"), "weigh_no_runs")

    def test_incomplete_or_inconsistent_run_is_refused(self):
        cases = {
            "missing shard": RUN_A[:2],
            "duplicate shard": RUN_A + [dict(RUN_A[0])],
            "shard outside count": [dict(RUN_A[0], shard=3), *RUN_A[1:]],
            "mixed shard count": [dict(RUN_A[0], shard_count=4), *RUN_A[1:]],
            "mixed shard count last": [*RUN_A[:2], dict(RUN_A[2], shard_count=4)],
            "test in two shards": [RUN_A[0], dict(RUN_A[1], assigned=sorted(RUN_A[1]["assigned"] + ["test_alpha.A.test_one"])), RUN_A[2]],
        }
        for name, run in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.manifests, ignore_errors=True)
                self.assertRefused(self.cli([run], "--write"), "weigh_run_incomplete")

    def test_unsuccessful_run_is_refused_even_beside_good_runs(self):
        for bad in (dict(RUN_B[1], was_successful=False), dict(RUN_B[1], was_successful="true")):
            with self.subTest(bad["was_successful"]):
                shutil.rmtree(self.manifests, ignore_errors=True)
                run = [RUN_B[0], bad, RUN_B[2]]
                self.assertRefused(self.cli([RUN_A, run], "--write"), "weigh_run_unsuccessful")

    def test_malformed_manifest_is_refused(self):
        good = RUN_A[0]
        cases = {
            "not an object": [],
            "schema": dict(good, schema_version=2),
            "run id": dict(good, run_id=3001),
            "attempt": dict(good, run_attempt=None),
            "shard": dict(good, shard="0"),
            "shard bool": dict(good, shard=False),
            "shard count": dict(good, shard_count=0),
            "assigned": dict(good, assigned="test_alpha.A.test_one", durations={}),
            "assigned item": dict(good, assigned=[1, *good["assigned"]]),
            "durations": dict(good, durations=[]),
            "negative": dict(good, durations={"test_alpha.A.test_one": -1.0}),
            "nan": dict(good, durations={"test_alpha.A.test_one": float("nan")}),
            "infinite": dict(good, durations={"test_alpha.A.test_one": float("inf")}),
            "bool": dict(good, durations={"test_alpha.A.test_one": True}),
            "string": dict(good, durations={"test_alpha.A.test_one": "1"}),
            "unassigned": dict(good, durations={"test_alpha.A.test_other": 1.0}),
            "overflowing sum": dict(good, durations={"test_alpha.A.test_one": 1e308, "test_alpha.A.test_two": 1e308}),
        }
        for name, manifest in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.manifests, ignore_errors=True)
                path = self.manifests / "bad" / "m.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(manifest))
                self.assertRefused(self.cli([RUN_B], "--write"), "weigh_manifest_malformed")

    def test_unreadable_plan_is_refused_before_weighing(self):
        (self.root / shards.PLAN_FILE).write_text(json.dumps(dict(WEIGH_PLAN, general_shards=0)))
        self.plan_text = (self.root / shards.PLAN_FILE).read_text()
        self.assertRefused(self.cli([RUN_A], "--write"), "plan_file_shard_count")

    def test_committed_plan_is_a_weighed_plan(self):
        value = json.loads((ROOT / shards.PLAN_FILE).read_text())
        self.assertIn("HAMCP-702", value["_comment"])
        self.assertEqual(value["general_shards"], 10)
        shards.check_plan(value)


if __name__ == "__main__":
    unittest.main()
