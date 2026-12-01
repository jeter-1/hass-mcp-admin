"""Offline authority transfer and dispatch tests; no real GitHub/registry writes."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from contextlib import redirect_stderr
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import publication_handoff as handoff
    import publication_handoff_verify as handoff_verify
    import publication_claim as claim
    import github_retry as retry
finally:
    sys.path.pop(0)

BASE, HEAD, MERGE, TREE = (character * 40 for character in "bacd")
PREFIX = handoff.PREFIX
TIMELINE = f"{PREFIX}/issues/5/timeline?per_page=100"


def archive(value, name="publication-handoff.json"):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as target:
        target.writestr(name, json.dumps(value))
    return output.getvalue()


class HandoffFixture(unittest.TestCase):
    def setUp(self):
        self.receipt = {
            "schema": 1, "repository": handoff.REPOSITORY, "pr_number": 5,
            "base_sha": BASE, "head_sha": HEAD, "merge_sha": MERGE,
            "ready_event_id": 10, "source_run_id": 7, "source_run_attempt": 1,
            "source_event": "pull_request_target", "source_workflow_sha": BASE,
        }
        repo = {"full_name": handoff.REPOSITORY}
        self.run = {
            "id": 7, "run_attempt": 1, "workflow_id": 8, "path": handoff.PRODUCER,
            "event": "pull_request_target", "head_sha": HEAD,
            "status": "completed", "conclusion": "success",
            "repository": repo, "head_repository": repo,
            "actor": {"login": "jeter-1"}, "triggering_actor": {"login": "jeter-1"},
        }
        self.job = {"head_sha": HEAD, "name": "merge-authorized-head", "run_id": 7, "run_attempt": 1,
                    "status": "completed", "conclusion": "success"}
        self.pr = {"number": 5, "merged": True, "state": "closed", "draft": False,
                   "merge_commit_sha": MERGE, "base": {"ref": "main", "repo": repo},
                   "head": {"sha": HEAD, "repo": repo}}
        self.events = [
            {"id": 9, "event": "committed"},
            {"id": 10, "event": "ready_for_review", "actor": {"login": "jeter-1"}},
            {"id": 11, "event": "merged", "commit_id": MERGE},
            {"id": 12, "event": "closed"},
        ]
        self.data = {
            f"{PREFIX}/actions/workflows/enable-auto-merge.yml":
                {"id": 8, "path": handoff.PRODUCER, "state": "active"},
            f"{PREFIX}/actions/runs/7": self.run,
            f"{PREFIX}/actions/runs/7/attempts/1/jobs?per_page=100":
                {"total_count": 1, "jobs": [self.job]},
            f"{PREFIX}/pulls/5": self.pr,
        }
        # HAMCP-348: the timeline is served the way GitHub pages it: 100
        # events per numbered page (page 1 when no page is named), then empty
        # pages. ``timeline_pages`` overrides one page; an exception is raised.
        self.timeline_pages = {}
        self.git_data = {
            ("rev-parse", "HEAD"): BASE,
            ("show", "-s", "--format=%P", MERGE): f"{BASE} {HEAD}",
            ("merge-tree", "--write-tree", BASE, HEAD): TREE,
            ("rev-parse", MERGE + "^{tree}"): TREE,
            ("rev-parse", "refs/remotes/origin/main"): MERGE,
            ("rev-list", "--first-parent", MERGE): f"{MERGE}\n{BASE}",
            ("diff", "--name-only", MERGE, MERGE, "--", "hass_mcp_engineering_beta", ".release"): "",
            ("ls-tree", "--name-only", MERGE, "--", ".release/next-version"): "",
            ("ls-tree", "--name-only", BASE, "--", ".release/next-version"): "",
            ("show", f"{BASE}:hass_mcp_engineering_beta/config.yaml"): 'version: "2.3.0"',
            ("show", f"{MERGE}:hass_mcp_engineering_beta/config.yaml"): 'version: "2.3.1"',
        }
        for path in handoff.POLICY_PATHS:
            for commit in (BASE, MERGE):
                self.git_data[("rev-parse", f"{commit}:{path}")] = "reviewed policy " + path
        self.calls = []
        self.sleeps = []
        self.logs = []
        self.bind_artifact()

    def bind_artifact(self, raw=None):
        raw = archive(self.receipt) if raw is None else raw
        self.artifact = {"id": 13, "name": "publication-handoff-7-1", "expired": False,
                         "workflow_run": {"id": 7}, "size_in_bytes": len(raw),
                         "digest": "sha256:" + hashlib.sha256(raw).hexdigest()}
        self.data[f"{PREFIX}/actions/runs/7/artifacts?per_page=100"] = {
            "total_count": 1, "artifacts": [self.artifact]}
        self.data[f"{PREFIX}/actions/artifacts/13/zip"] = raw

    def api(self, route, binary=False):
        self.calls.append(route)
        if route.startswith(TIMELINE):
            return self.timeline_page(route[len(TIMELINE):])
        return deepcopy(self.data[route])

    def timeline_page(self, suffix):
        match = re.fullmatch(r"(?:&page=([1-9][0-9]{0,2}))?", suffix)
        page = int(match.group(1) or 1)
        value = self.timeline_pages.get(page, self.events[(page - 1) * 100:page * 100])
        if isinstance(value, Exception):
            raise value
        return deepcopy(value)

    def git(self, *args):
        return self.git_data[args]

    def binding(self):
        return {"release_sha": MERGE, "run_id": 7, "run_attempt": 1,
                "workflow_id": 8, "event": self.run["event"], "head_sha": self.run["head_sha"]}

    def verify(self):
        return handoff_verify.verify(7, 1, MERGE, self.api, self.git,
                                     sleep=self.sleeps.append, log=self.logs.append)


class HandoffTests(HandoffFixture):
    def test_owner_ready_merge_round_trip_identifies_actual_merge_commit(self):
        env = {"GITHUB_REPOSITORY": handoff.REPOSITORY, "GITHUB_ACTOR": "jeter-1",
               "GITHUB_TRIGGERING_ACTOR": "jeter-1", "AUTHORIZED_BASE_SHA": BASE,
               "AUTHORIZED_HEAD_SHA": HEAD, "PR_NUMBER": "5", "GITHUB_RUN_ID": "7",
               "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "pull_request_target",
               "GITHUB_WORKFLOW_SHA": BASE}
        with patch.dict(sys.modules, {"yaml": None}):
            result = handoff.produce(env, {"event_id": 10}, self.api, self.git)
            handoff.guard(MERGE, MERGE, self.git)
        self.assertEqual(result, self.receipt)
        # The PR head descends from the base but is not main: the moved-base
        # path still refuses because the merge's first parent does not descend from it.
        self.git_data[("merge-base", BASE, HEAD)] = BASE
        self.git_data[("merge-base", HEAD, BASE)] = BASE
        with self.assertRaises(ValueError):
            handoff.produce({**env, "GITHUB_WORKFLOW_SHA": HEAD}, {"event_id": 10}, self.api, self.git)
        self.assertEqual(self.verify(), {"release_action": "inspect", "release_sha": MERGE,
                                         "validation_base": BASE,
                                         "source_handoff": json.dumps(self.binding(), sort_keys=True, separators=(",", ":"))})
        self.assertEqual(self.calls.count(f"{PREFIX}/actions/runs/7"), 2)

    def test_owner_comment_retry_uses_base_run_identity(self):
        self.run.update(event="issue_comment", head_sha=BASE)
        self.job["head_sha"] = BASE
        self.receipt["source_event"] = "issue_comment"
        self.bind_artifact()
        self.assertEqual(self.verify()["release_sha"], MERGE)

    def test_authenticated_maintenance_emits_no_authority_even_after_policy_edits(self):
        self.git_data[("show", f"{MERGE}:hass_mcp_engineering_beta/config.yaml")] = 'version: "2.3.0"'
        for path in handoff.POLICY_PATHS:
            with self.subTest(path=path):
                self.git_data[("rev-parse", f"{MERGE}:{path}")] = "changed policy"
                self.assertEqual(self.verify(), {"release_action": "none"})

    def test_actual_release_refuses_each_changed_policy(self):
        for path in handoff.POLICY_PATHS:
            with self.subTest(path=path):
                key = ("rev-parse", f"{MERGE}:{path}")
                old = self.git_data[key]
                self.git_data[key] = "changed policy"
                with self.assertRaisesRegex(ValueError, "producer_policy_changed"):
                    self.verify()
                self.git_data[key] = old

    def test_maintenance_still_requires_authentic_current_handoff(self):
        self.git_data[("show", f"{MERGE}:hass_mcp_engineering_beta/config.yaml")] = 'version: "2.3.0"'
        # Repeat the authority and race probes with the no-publication candidate.
        # A same-version comparison cannot excuse forged or stale evidence.
        for probe in (
            self.test_forged_failed_or_replayed_run_is_refused,
            self.test_exact_job_and_complete_collections_required,
            self.test_receipt_identity_and_schema_are_not_authority,
            self.test_untrusted_archive_shapes_and_digest_are_refused,
            self.test_ready_replaced_or_wrong_owner_refuses,
            self.test_run_rerun_during_verification_is_refused,
        ):
            with self.subTest(probe=probe.__name__):
                self.setUp()
                self.git_data[("show", f"{MERGE}:hass_mcp_engineering_beta/config.yaml")] = 'version: "2.3.0"'
                probe()

    def test_base_staging_refuses_even_when_versions_match(self):
        self.git_data[("show", f"{MERGE}:hass_mcp_engineering_beta/config.yaml")] = 'version: "2.3.0"'
        self.git_data[("ls-tree", "--name-only", BASE, "--", ".release/next-version")] = ".release/next-version"
        with self.assertRaisesRegex(ValueError, "unmaterialized_release"):
            self.verify()

    def test_maintenance_still_requires_exact_merge_and_retained_current_state(self):
        self.git_data[("show", f"{MERGE}:hass_mcp_engineering_beta/config.yaml")] = 'version: "2.3.0"'
        for args, bad in (
            (("show", "-s", "--format=%P", MERGE), HEAD),
            (("merge-tree", "--write-tree", BASE, HEAD), "e" * 40),
            (("rev-parse", "refs/remotes/origin/main"), HEAD),
            (("rev-list", "--first-parent", MERGE), BASE),
            (("diff", "--name-only", MERGE, MERGE, "--", "hass_mcp_engineering_beta", ".release"), "changed.py"),
            (("ls-tree", "--name-only", MERGE, "--", ".release/next-version"), ".release/next-version"),
        ):
            with self.subTest(args=args):
                original = self.git_data[args]
                self.git_data[args] = bad
                with self.assertRaises(ValueError):
                    self.verify()
                self.git_data[args] = original

    def test_version_comparison_requires_one_bounded_unambiguous_scalar(self):
        for ref in (BASE, MERGE):
            key = ("show", f"{ref}:hass_mcp_engineering_beta/config.yaml")
            original = self.git_data[key]
            for text in ("name: missing", 'version: ""', "version: [2.3.0]",
                         'version: "2.3.0"\nversion: "2.3.1"',
                         'version: "2.3.0"\n"version": "2.3.1"',
                         'version: "2.3.0" # unsupported spelling',
                         "version: " + "1" * 65, "x" * 65_537):
                with self.subTest(ref=ref, text=text[:80]):
                    self.git_data[key] = text
                    with self.assertRaisesRegex(ValueError, "release_version_unavailable"):
                        self.verify()
            self.git_data[key] = original

    def test_version_quote_style_does_not_create_a_release(self):
        for value in ('"2.3.0"', "'2.3.0'", "2.3.0"):
            self.git_data[("show", f"{MERGE}:hass_mcp_engineering_beta/config.yaml")] = "version: " + value
            self.assertEqual(self.verify(), {"release_action": "none"})

    def test_semantic_duplicate_version_keys_refuse_at_both_refs(self):
        cases = (
            'version: "2.3.0"\n? version\n: "2.3.1"',
            'version: "2.3.0"\n"ver\\u0073ion": "2.3.1"',
            'version: "2.3.0"\n!!str version: "2.3.1"',
            'version: "2.3.0"\n&key version: "2.3.0"\n*key : "2.3.1"',
        )
        for text in cases:
            self.assertEqual(yaml.safe_load(text)["version"], "2.3.1")
            for ref in (BASE, MERGE):
                with self.subTest(text=text, ref=ref):
                    self.setUp()
                    self.git_data[("show", f"{ref}:hass_mcp_engineering_beta/config.yaml")] = text
                    with self.assertRaisesRegex(ValueError, "release_version_unavailable"):
                        self.verify()

    def test_multiline_yaml_cannot_masquerade_as_a_root_version(self):
        cases = (
            'description: "first\nversion: 2.3.0\n  last"',
            'options:\n  name: "first\nversion: 2.3.0\nname: end"',
            'options:\n  name: [\nversion: 2.3.0\n]',
        )
        for text in cases:
            self.assertNotIn("version", yaml.safe_load(text))
            for ref in (BASE, MERGE):
                with self.subTest(text=text, ref=ref):
                    self.setUp()
                    self.git_data[("show", f"{ref}:hass_mcp_engineering_beta/config.yaml")] = text
                    with self.assertRaisesRegex(ValueError, "release_version_unavailable"):
                        self.verify()

    def test_unsupported_documents_keys_and_version_continuation_refuse(self):
        cases = (
            'version: "2.3.0"\n---\nname: other-document',
            'version: "2.3.0"\n<<: {version: "2.3.1"}',
            'version: "2.3.0"\n? [complex, key]\n: other',
            'version: 2.3.0\n  continued',
            'version: "2.3.0"\noptions: [',
        )
        for ref in (BASE, MERGE):
            for text in cases:
                with self.subTest(text=text, ref=ref):
                    self.setUp()
                    self.git_data[("show", f"{ref}:hass_mcp_engineering_beta/config.yaml")] = text
                    with self.assertRaisesRegex(ValueError, "release_version_unavailable"):
                        self.verify()

    def test_complete_repository_config_is_read_without_constructing_objects(self):
        text = (ROOT / "hass_mcp_engineering_beta/config.yaml").read_text()
        expected = yaml.safe_load(text)["version"]
        for ref in (BASE, MERGE):
            self.git_data[("show", f"{ref}:hass_mcp_engineering_beta/config.yaml")] = text
        with patch.object(yaml.SafeLoader, "construct_object", side_effect=AssertionError("No constructors")):
            self.assertEqual(handoff_verify.config_version(BASE, self.git), expected)
            self.assertEqual(self.verify(), {"release_action": "none"})

    def test_missing_parser_or_parser_failure_refuses_without_no_op(self):
        with patch.dict(sys.modules, {"yaml": None}):
            with self.assertRaisesRegex(ValueError, "release_version_parser_unavailable"):
                self.verify()
        with patch.object(yaml, "compose", side_effect=RecursionError):
            with self.assertRaisesRegex(ValueError, "release_version_unavailable"):
                self.verify()

    def test_lifecycle_only_success_is_no_op_without_artifact_access(self):
        self.job["conclusion"] = "skipped"
        self.assertEqual(self.verify(), {"release_action": "none"})
        self.assertFalse(any("artifacts" in route for route in self.calls))

    def test_forged_failed_or_replayed_run_is_refused(self):
        for key, bad in (
            ("id", 6), ("run_attempt", 2), ("workflow_id", 42), ("path", "other.yml"),
            ("event", "pull_request"), ("head_sha", BASE), ("status", "in_progress"),
            ("conclusion", "failure"), ("repository", {"full_name": "foreign/repo"}),
            ("head_repository", {"full_name": "foreign/repo"}),
            ("actor", {"login": "other"}), ("triggering_actor", {"login": "other"}),
        ):
            with self.subTest(key=key):
                old = self.run[key]
                self.run[key] = bad
                with self.assertRaises(ValueError):
                    self.verify()
                self.run[key] = old

    def test_exact_job_and_complete_collections_required(self):
        route = f"{PREFIX}/actions/runs/7/attempts/1/jobs?per_page=100"
        for value in ({"total_count": 2, "jobs": [self.job]},
                      {"total_count": 2, "jobs": [self.job, self.job]},
                      {"total_count": 0, "jobs": []}):
            with self.subTest(value=value):
                self.data[route] = value
                with self.assertRaises(ValueError):
                    self.verify()

    def test_receipt_identity_and_schema_are_not_authority(self):
        for key, bad in (("schema", True), ("repository", "other/repo"), ("source_run_id", 3),
                         ("source_run_attempt", 2), ("source_workflow_sha", HEAD), ("base_sha", "f" * 40),
                         ("head_sha", BASE), ("merge_sha", HEAD), ("ready_event_id", 9),
                         ("source_event", "push")):
            with self.subTest(key=key):
                old = self.receipt[key]
                self.receipt[key] = bad
                self.bind_artifact()
                with self.assertRaises((ValueError, KeyError)):
                    self.verify()
                self.receipt[key] = old
        self.receipt["unexpected"] = "not executable"
        self.bind_artifact()
        with self.assertRaises(ValueError):
            self.verify()

    def test_untrusted_archive_shapes_and_digest_are_refused(self):
        for raw in (archive(self.receipt, "../publication-handoff.json"),
                    archive("x" * 9000), b"not zip"):
            with self.subTest(raw=raw[:20]):
                self.bind_artifact(raw)
                with self.assertRaises((ValueError, zipfile.BadZipFile)):
                    self.verify()
        self.bind_artifact()
        self.artifact["digest"] = "sha256:" + "0" * 64
        with self.assertRaises(ValueError):
            self.verify()

    def test_expired_foreign_and_missing_artifacts_refuse(self):
        for key, bad in (("expired", True), ("workflow_run", {"id": 8}),
                         ("name", "publication-handoff-7-2"), ("size_in_bytes", 4_000_001)):
            with self.subTest(key=key):
                self.bind_artifact()
                self.artifact[key] = bad
                with self.assertRaises(ValueError):
                    self.verify()

    def test_ready_replaced_or_wrong_owner_refuses(self):
        self.events[1]["actor"]["login"] = "model"
        with self.assertRaises(ValueError):
            self.verify()
        self.events[1]["actor"]["login"] = "jeter-1"
        self.events.insert(2, {"event": "committed"})
        with self.assertRaises(ValueError):
            self.verify()

    def test_head_ref_deleted_after_merge_preserves_publication_handoff(self):
        expected = self.verify()
        self.events.append({"id": 13, "event": "head_ref_deleted"})
        self.assertEqual(self.verify(), expected)
        self.assertEqual(expected["release_action"], "inspect")

    def test_ready_after_reopen_does_not_reauthorize_old_merge(self):
        self.events.append({"event": "reopened"})
        with self.assertRaises(ValueError):
            self.verify()

    def test_merge_parent_tree_policy_and_current_main_drift_refuse(self):
        for args, bad in (
            (("show", "-s", "--format=%P", MERGE), HEAD),
            (("merge-tree", "--write-tree", BASE, HEAD), "e" * 40),
            (("rev-parse", f"{BASE}:{handoff.PRODUCER}"), "forged policy"),
            (("rev-parse", "refs/remotes/origin/main"), HEAD),
            (("rev-list", "--first-parent", MERGE), BASE),
            (("diff", "--name-only", MERGE, MERGE, "--", "hass_mcp_engineering_beta", ".release"), "changed.py"),
            (("ls-tree", "--name-only", MERGE, "--", ".release/next-version"), ".release/next-version"),
        ):
            with self.subTest(args=args):
                old = self.git_data[args]
                self.git_data[args] = bad
                with self.assertRaises(ValueError):
                    self.verify()
                self.git_data[args] = old

    def test_run_rerun_during_verification_is_refused(self):
        count = 0

        def api(route, **kwargs):
            nonlocal count
            value = self.api(route, **kwargs)
            if route == f"{PREFIX}/actions/runs/7":
                count += 1
                if count == 2:
                    value["run_attempt"] = 2
            return value

        with self.assertRaises(ValueError):
            handoff_verify.verify(7, 1, MERGE, api, self.git)

    def test_cli_redacts_malformed_evidence_but_preserves_fixed_refusal_category(self):
        for error, expected in ((ValueError("synthetic-private-marker"), "evidence missing"),
                                (handoff.Refusal("artifact_digest_mismatch"), "artifact_digest_mismatch")):
            output = io.StringIO()
            with patch.object(sys, "argv", ["publication_handoff_verify.py"]), \
                    patch.object(handoff_verify, "verify", side_effect=error), redirect_stderr(output):
                with self.assertRaises(SystemExit) as stopped:
                    handoff_verify.main()
            self.assertEqual(stopped.exception.code, 1)
            self.assertIn(expected, output.getvalue())
            self.assertNotIn("synthetic-private-marker", output.getvalue())

    def test_handoff_module_is_stdlib_and_only_the_read_only_verifier_parses_yaml(self):
        # HAMCP-204: write jobs import publication_handoff; the locked YAML
        # reader is reachable only through the detect-release entry point.
        self.assertFalse(hasattr(handoff, "config_version"))
        # HAMCP-572: the one permitted "yaml" text is the VERSION_SOURCE data
        # path shared with the verifier; no code may name or load a YAML module.
        text = (ROOT / "scripts/publication_handoff.py").read_text()
        self.assertEqual(text.count("yaml"), 1)
        self.assertEqual(handoff.VERSION_SOURCE, "hass_mcp_engineering_beta/config.yaml")
        self.assertIn('VERSION_SOURCE = "hass_mcp_engineering_beta/config.yaml"\n', text)
        with self.assertRaises(TypeError):
            handoff.verify(7, 1, MERGE, self.api, self.git)
        with patch.object(sys, "argv", ["publication_handoff.py", "verify"]), \
                redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as stopped:
                handoff.main()
        self.assertEqual(stopped.exception.code, 2)

    def test_real_git_merge_tree_and_wrong_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.run(["git", "-C", directory, *args], check=True,
                                      capture_output=True, text=True).stdout.strip()
            git("init", "-b", "main")
            git("config", "user.name", "Synthetic fixture")
            git("config", "user.email", "fixture@example.invalid")
            Path(directory, "file").write_text("base\n")
            git("add", ".")
            git("commit", "-m", "base")
            base = git("rev-parse", "HEAD")
            git("switch", "-c", "feature")
            Path(directory, "file").write_text("release\n")
            git("commit", "-am", "head")
            head = git("rev-parse", "HEAD")
            git("switch", "main")
            git("merge", "--no-ff", "feature", "-m", "merge")
            merge = git("rev-parse", "HEAD")
            self.pr["head"]["sha"] = head
            self.pr["merge_commit_sha"] = merge
            handoff.merged_pr(5, base, head, merge, self.api, git)
            with self.assertRaises(ValueError):
                handoff.merged_pr(5, head, base, merge, self.api, git)


WORKFLOW, PARENT = "e" * 40, "f" * 40
CONFIG = handoff.VERSION_SOURCE
STAGED = handoff.STAGED_RELEASE


class MovedBaseSkipTests(HandoffFixture):
    """HAMCP-572: main moved after the PR's recorded base. The producer records
    one closed skip when there is no release transition; it never publishes."""

    def setUp(self):
        super().setUp()
        # BASE -> WORKFLOW (main at Ready) -> PARENT (main at merge) -> MERGE.
        self.git_data.update({
            ("merge-base", BASE, WORKFLOW): BASE,
            ("merge-base", WORKFLOW, PARENT): WORKFLOW,
            # The PR head is never on main's line from WORKFLOW.
            ("merge-base", WORKFLOW, HEAD): BASE,
            ("show", "-s", "--format=%P", PARENT): WORKFLOW,
            ("show", "-s", "--format=%P", MERGE): f"{PARENT} {HEAD}",
            ("merge-tree", "--write-tree", PARENT, HEAD): TREE,
            ("rev-parse", f"{PARENT}:{CONFIG}"): "1" * 40,
            ("rev-parse", f"{MERGE}:{CONFIG}"): "1" * 40,
            ("ls-tree", "--name-only", PARENT, "--", STAGED): "",
            ("show", f"{PARENT}:{CONFIG}"): 'version: "2.3.0"',
            ("show", f"{MERGE}:{CONFIG}"): 'version: "2.3.0"',
        })
        self.env = {"GITHUB_REPOSITORY": handoff.REPOSITORY, "GITHUB_ACTOR": "jeter-1",
                    "GITHUB_TRIGGERING_ACTOR": "jeter-1", "AUTHORIZED_BASE_SHA": BASE,
                    "AUTHORIZED_HEAD_SHA": HEAD, "PR_NUMBER": "5", "GITHUB_RUN_ID": "7",
                    "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "pull_request_target",
                    "GITHUB_WORKFLOW_SHA": WORKFLOW}
        self.skip = {
            "schema": 1, "repository": handoff.REPOSITORY, "pr_number": 5,
            "base_sha": BASE, "head_sha": HEAD, "merge_sha": MERGE,
            "merge_parent_sha": PARENT, "workflow_sha": WORKFLOW, "ready_event_id": 10,
            "source_run_id": 7, "source_run_attempt": 1,
            "source_event": "pull_request_target", "skip_reason": handoff.SKIP_REASON,
        }
        self.bind_artifact(archive(self.skip))

    def produce(self, **env):
        return handoff.produce({**self.env, **env}, {"event_id": 10}, self.api, self.git)

    def assert_refused(self, category, call):
        with self.assertRaises(handoff.Refusal) as refused:
            call()
        self.assertEqual(str(refused.exception), category)

    def test_moved_base_without_release_transition_records_closed_skip(self):
        with patch.dict(sys.modules, {"yaml": None}):
            result = self.produce()
        self.assertEqual(result, self.skip)
        self.assertEqual(set(result), handoff.SKIP_FIELDS)
        self.assertNotIn("source_workflow_sha", result)
        self.assertEqual(self.verify(), {"release_action": "none"})

    def test_cli_names_the_skip_and_writes_the_record(self):
        with tempfile.TemporaryDirectory() as directory:
            ready, output = Path(directory, "ready.json"), Path(directory, "out.json")
            ready.write_text('{"event_id": 10}')
            printed = io.StringIO()
            with patch.object(sys, "argv", ["publication_handoff.py", "produce", "--ready", str(ready),
                                            "--output", str(output)]), \
                    patch.object(handoff, "produce", return_value=self.skip), \
                    patch("sys.stdout", printed):
                handoff.main()
            self.assertEqual(json.loads(output.read_text()), self.skip)
        self.assertIn("Publication handoff skipped: " + handoff.SKIP_REASON, printed.getvalue())
        self.assertIn("no publication authority", printed.getvalue())

    def test_moved_base_with_a_release_transition_refuses(self):
        for key, value in (
            (("rev-parse", f"{MERGE}:{CONFIG}"), "2" * 40),
            (("rev-parse", f"{PARENT}:{CONFIG}"), "2" * 40),
            (("ls-tree", "--name-only", MERGE, "--", STAGED), STAGED),
            (("ls-tree", "--name-only", PARENT, "--", STAGED), STAGED),
        ):
            with self.subTest(key=key):
                old = self.git_data[key]
                self.git_data[key] = value
                self.assert_refused("skip_on_release_transition", self.produce)
                self.git_data[key] = old

    def test_non_descendant_or_malformed_workflow_sha_refuses(self):
        for key, value in ((("merge-base", BASE, WORKFLOW), "9" * 40),
                           (("merge-base", WORKFLOW, PARENT), PARENT)):
            with self.subTest(key=key):
                old = self.git_data[key]
                self.git_data[key] = value
                self.assert_refused("producer_workflow_base_mismatch", self.produce)
                self.git_data[key] = old
        for bad in (None, "", "E" * 40, WORKFLOW[:39], WORKFLOW + "0"):
            with self.subTest(workflow=bad):
                env = {**self.env, "GITHUB_WORKFLOW_SHA": bad}
                if bad is None:
                    del env["GITHUB_WORKFLOW_SHA"]
                with self.assertRaises(handoff.Refusal) as refused:
                    handoff.produce(env, {"event_id": 10}, self.api, self.git)
                self.assertEqual(str(refused.exception), "producer_workflow_base_mismatch")

    def test_untrusted_checkout_or_event_still_refuses_on_a_moved_base(self):
        self.git_data[("rev-parse", "HEAD")] = WORKFLOW
        self.assert_refused("untrusted_producer_checkout", self.produce)
        self.git_data[("rev-parse", "HEAD")] = BASE
        self.assert_refused("wrong_event", lambda: self.produce(GITHUB_EVENT_NAME="push"))

    def test_parents_must_be_the_main_tip_and_the_exact_head(self):
        other = "9" * 40
        self.git_data[("merge-base", WORKFLOW, other)] = WORKFLOW
        self.git_data[("merge-tree", "--write-tree", other, HEAD)] = TREE
        for parents in (PARENT, f"{PARENT} {HEAD} {other}", f"{HEAD} {PARENT}",
                        f"{PARENT} {other}", f"{other} {PARENT}", ""):
            with self.subTest(parents=parents):
                self.git_data[("show", "-s", "--format=%P", MERGE)] = parents
                with self.assertRaises(ValueError):
                    self.produce()
        self.git_data[("show", "-s", "--format=%P", MERGE)] = f"{PARENT} {HEAD}"
        self.git_data[("merge-tree", "--write-tree", PARENT, HEAD)] = "9" * 40
        self.assert_refused("merge_tree_mismatch", self.produce)

    def test_moved_base_still_requires_owner_ready_before_merge_and_exact_pr(self):
        for field, value in (("merged", False), ("draft", True), ("merge_commit_sha", PARENT)):
            with self.subTest(field=field):
                old = self.pr[field]
                self.pr[field] = value
                with self.assertRaises(ValueError):
                    self.produce()
                self.pr[field] = old
        self.pr["head"]["sha"] = PARENT
        with self.assertRaises(ValueError):
            self.produce()
        self.pr["head"]["sha"] = HEAD
        self.events[1]["actor"] = {"login": "someone-else"}
        with self.assertRaises(ValueError):
            self.produce()

    def test_skip_record_on_a_release_transition_refuses_in_verify(self):
        self.git_data[("show", f"{MERGE}:{CONFIG}")] = 'version: "2.3.1"'
        self.assert_refused("skip_on_release_transition", self.verify)

    def test_skip_record_with_staged_release_parent_refuses_in_verify(self):
        self.git_data[("ls-tree", "--name-only", PARENT, "--", STAGED)] = STAGED
        self.assert_refused("unmaterialized_release", self.verify)

    def test_skip_record_identity_is_closed(self):
        for change in ({"skip_reason": "other"}, {"workflow_sha": BASE}, {"schema": 2},
                       {"source_run_id": 8}, {"merge_parent_sha": "not-a-sha"},
                       {"source_event": "push"}, {"repository": "other/repo"}):
            with self.subTest(change=change):
                self.bind_artifact(archive({**self.skip, **change}))
                with self.assertRaises(ValueError):
                    self.verify()
        extra = {**self.skip, "release_sha": MERGE}
        missing = {key: value for key, value in self.skip.items() if key != "workflow_sha"}
        for value in (extra, missing, {**self.receipt, "skip_reason": handoff.SKIP_REASON}):
            with self.subTest(keys=sorted(value)):
                self.bind_artifact(archive(value))
                self.assert_refused("receipt_shape", self.verify)

    def test_skip_verify_rebinds_run_commit_and_ancestry(self):
        self.run["head_sha"] = PARENT
        self.job["head_sha"] = PARENT
        self.assert_refused("source_commit_mismatch", self.verify)
        self.run.update(event="issue_comment", head_sha=WORKFLOW)
        self.job["head_sha"] = WORKFLOW
        self.bind_artifact(archive({**self.skip, "source_event": "issue_comment"}))
        self.assertEqual(self.verify(), {"release_action": "none"})
        # A comment retry runs from main's tip, so it binds the recorded
        # workflow commit; the base, merge parent or PR head do not.
        for wrong in (BASE, PARENT, HEAD):
            with self.subTest(issue_comment_run_commit=wrong):
                self.run["head_sha"] = wrong
                self.job["head_sha"] = wrong
                self.assert_refused("source_commit_mismatch", self.verify)
        self.run["head_sha"] = WORKFLOW
        self.job["head_sha"] = WORKFLOW
        for key, value in ((("merge-base", BASE, WORKFLOW), "9" * 40),
                           (("merge-base", WORKFLOW, PARENT), PARENT)):
            with self.subTest(key=key):
                old = self.git_data[key]
                self.git_data[key] = value
                self.assert_refused("producer_workflow_base_mismatch", self.verify)
                self.git_data[key] = old

    def test_no_skip_record_ever_yields_publication(self):
        """Property: across every combination of version change, staged
        release, policy drift and event, a skip-shaped record either refuses or
        returns release_action none. It never returns a binding."""
        policy_key = ("rev-parse", f"{BASE}:{handoff.PRODUCER}")
        original_policy = self.git_data[policy_key]
        outcomes = set()
        for version in ('version: "2.3.0"', 'version: "2.3.1"', 'version: "9.9.9"'):
            for staged in ("", STAGED):
                for policy in (original_policy, "changed policy"):
                    for event in ("pull_request_target", "issue_comment"):
                        with self.subTest(version=version, staged=staged, policy=policy, event=event):
                            self.git_data[("show", f"{MERGE}:{CONFIG}")] = version
                            self.git_data[("ls-tree", "--name-only", PARENT, "--", STAGED)] = staged
                            self.git_data[policy_key] = policy
                            run_head = HEAD if event == "pull_request_target" else WORKFLOW
                            self.run.update(event=event, head_sha=run_head)
                            self.job["head_sha"] = run_head
                            self.bind_artifact(archive({**self.skip, "source_event": event}))
                            transition_only = (version != 'version: "2.3.0"' and not staged
                                               and policy == original_policy)
                            try:
                                result = self.verify()
                            except ValueError as refused:
                                if transition_only:
                                    # Only the skip's own version guard stands
                                    # between this record and a binding.
                                    self.assertEqual(str(refused), "skip_on_release_transition")
                                    outcomes.add("refused_by_skip_guard")
                                else:
                                    outcomes.add("refused")
                                continue
                            self.assertEqual(result, {"release_action": "none"})
                            outcomes.add("none")
        self.assertEqual(outcomes, {"refused", "refused_by_skip_guard", "none"})

    def test_skip_branch_mutant_that_drops_the_version_guard_is_caught(self):
        """Mutant: if verify returned none before comparing versions, a skip on
        a release transition would silently pass. The guard test above kills it;
        this pins that the guard is the one deciding."""
        self.git_data[("show", f"{MERGE}:{CONFIG}")] = 'version: "2.3.1"'
        calls = []

        def version_of(ref, run_git):
            calls.append(ref)
            return handoff_verify.config_version(ref, run_git)

        with self.assertRaises(handoff.Refusal) as refused:
            handoff.verify(7, 1, MERGE, self.api, self.git, version_of=version_of,
                           sleep=self.sleeps.append, log=self.logs.append)
        self.assertEqual(str(refused.exception), "skip_on_release_transition")
        self.assertEqual(calls, [PARENT, MERGE])

    def test_real_git_moved_base_ancestry_and_release_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.run(["git", "-C", directory, *args], check=True,
                                      capture_output=True, text=True).stdout.strip()

            def commit(path, text, message):
                Path(directory, path).parent.mkdir(parents=True, exist_ok=True)
                Path(directory, path).write_text(text)
                git("add", ".")
                git("commit", "-m", message)
                return git("rev-parse", "HEAD")

            git("init", "-b", "main")
            git("config", "user.name", "Synthetic fixture")
            git("config", "user.email", "fixture@example.invalid")
            base = commit(CONFIG, 'version: "2.3.0"\n', "base")
            workflow = commit("docs/a.md", "a\n", "main moves")
            parent = commit("docs/b.md", "b\n", "main moves again")
            git("switch", "-c", "feature", base)
            head = commit("docs/c.md", "c\n", "head")
            git("switch", "main")
            git("merge", "--no-ff", "feature", "-m", "merge")
            merge = git("rev-parse", "HEAD")
            self.assertTrue(handoff.descends(base, workflow, git))
            self.assertTrue(handoff.descends(workflow, parent, git))
            self.assertFalse(handoff.descends(head, parent, git))
            self.assertFalse(handoff.descends(workflow, head, git))
            self.assertEqual(handoff.merge_first_parent(merge, git), parent)
            self.assertTrue(handoff.release_inputs_unchanged(parent, merge, git))
            self.pr["head"]["sha"] = head
            self.pr["merge_commit_sha"] = merge
            handoff.merged_pr(5, parent, head, merge, self.api, git)
            with self.assertRaises(ValueError):
                handoff.merged_pr(5, base, head, merge, self.api, git)
            with self.assertRaises(handoff.Refusal):
                handoff.merge_first_parent(parent, git)
            git("switch", "-c", "release", base)
            release_head = commit(CONFIG, 'version: "2.3.1"\n', "release")
            git("switch", "main")
            git("merge", "--no-ff", "release", "-m", "release merge")
            release_merge = git("rev-parse", "HEAD")
            self.assertFalse(handoff.release_inputs_unchanged(merge, release_merge, git))
            git("switch", "-c", "staged", merge)
            staged = commit(STAGED, "2.3.1\n", "stage")
            self.assertFalse(handoff.release_inputs_unchanged(merge, staged, git))
            self.assertNotEqual(release_head, staged)

    def test_release_transition_paths_are_one_shared_definition(self):
        # The producer's skip and verify()'s version decision read the same
        # constants; no second literal list of release-authority paths exists.
        for name in ("publication_handoff.py", "publication_handoff_verify.py"):
            text = (ROOT / "scripts" / name).read_text()
            with self.subTest(script=name):
                self.assertEqual(text.count("hass_mcp_engineering_beta/config.yaml"),
                                 1 if name == "publication_handoff.py" else 0)
                self.assertEqual(text.count(".release/next-version"),
                                 1 if name == "publication_handoff.py" else 0)
        self.git_data[("show", f"{BASE}:{CONFIG}")] = 'version: "2.3.0"'
        seen = []
        handoff_verify.config_version(BASE, lambda *args: seen.append(args) or 'version: "1"')
        self.assertEqual(seen, [("show", f"{BASE}:{CONFIG}")])

    def test_unmoved_base_keeps_the_exact_receipt(self):
        self.git_data[("show", "-s", "--format=%P", MERGE)] = f"{BASE} {HEAD}"
        result = self.produce(GITHUB_WORKFLOW_SHA=BASE)
        self.assertEqual(result, self.receipt)
        # A moved-base merge never satisfies the exact receipt's parent check.
        self.git_data[("show", "-s", "--format=%P", MERGE)] = f"{PARENT} {HEAD}"
        self.assert_refused("merge_parents_mismatch", lambda: self.produce(GITHUB_WORKFLOW_SHA=BASE))
        self.assertIn("source_workflow_sha", result)
        self.assertNotIn("skip_reason", result)


class TimelinePaginationTests(unittest.TestCase):
    """HAMCP-348: the receipt reads the complete timeline, like the Ready check.

    #383 had 130 timeline events (112 commits). The merge succeeded, then the
    receipt refused ``timeline_incomplete`` because it read one page of 100.
    """

    setUp = HandoffTests.setUp
    bind_artifact = HandoffTests.bind_artifact
    api = HandoffTests.api
    timeline_page = HandoffTests.timeline_page
    git = HandoffTests.git
    verify = HandoffTests.verify
    ENV = {"GITHUB_REPOSITORY": handoff.REPOSITORY, "GITHUB_ACTOR": "jeter-1",
           "GITHUB_TRIGGERING_ACTOR": "jeter-1", "AUTHORIZED_BASE_SHA": BASE,
           "AUTHORIZED_HEAD_SHA": HEAD, "PR_NUMBER": "5", "GITHUB_RUN_ID": "7",
           "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "pull_request_target",
           "GITHUB_WORKFLOW_SHA": BASE}

    def produce(self):
        return handoff.produce(self.ENV, {"event_id": 10}, self.api, self.git)

    def timeline_calls(self):
        return [route for route in self.calls if route.startswith(TIMELINE)]

    def pages(self, *numbers):
        return [f"{TIMELINE}&page={number}" for number in numbers]

    def commits(self, count):
        return [{"event": "committed", "sha": f"{index:040x}"} for index in range(count)]

    def with_history(self, before_ready, after_merge=1):
        ready, merged, closed = self.events[1:4]
        self.events[:] = (self.commits(before_ready) + [ready, merged, closed]
                          + [{"event": "commented", "id": 100 + index}
                             for index in range(after_merge - 1)])

    def assert_incomplete(self, call):
        with self.assertRaises(handoff.Refusal) as refused:
            call()
        self.assertEqual(str(refused.exception), "timeline_incomplete")

    def test_383_shaped_130_event_timeline_produces_and_verifies(self):
        self.with_history(127)
        self.assertEqual(len(self.events), 130)
        self.assertEqual(self.produce(), self.receipt)
        self.assertEqual(self.timeline_calls(), self.pages(1, 2))
        self.calls.clear()
        self.assertEqual(self.verify()["release_action"], "inspect")
        self.assertEqual(self.timeline_calls(), self.pages(1, 2))

    def test_ready_on_page_one_and_merge_on_page_two(self):
        ready, merged, closed = self.events[1:4]
        self.events[:] = self.commits(60) + [ready] + [
            {"event": "commented", "id": 200 + index} for index in range(60)] + [merged, closed]
        self.assertLess(self.events.index(ready), 100)
        self.assertGreaterEqual(self.events.index(merged), 100)
        self.assertEqual(self.produce(), self.receipt)
        self.assertEqual(self.verify()["release_action"], "inspect")

    def test_lifecycle_change_on_a_later_page_still_withdraws_ready(self):
        # Page 2 is consulted: a commit after the page-1 Ready, before the
        # merge, is still a head change that withdraws the Ready authority.
        ready, merged, closed = self.events[1:4]
        self.events[:] = self.commits(50) + [ready] + [
            {"event": "commented", "id": 300 + index} for index in range(60)] + [
            {"event": "committed", "sha": "e" * 40}, merged, closed]
        for call in (self.produce, self.verify):
            with self.subTest(call=call.__name__):
                with self.assertRaises(ValueError) as refused:
                    call()
                self.assertNotEqual(str(refused.exception), "timeline_incomplete")

    def test_post_merge_lifecycle_on_a_later_page_still_refuses(self):
        self.with_history(97)
        self.events.extend({"event": "commented", "id": 400 + i} for i in range(10))
        self.events.append({"event": "reopened"})
        self.assertGreater(len(self.events), 100)
        with self.assertRaisesRegex(handoff.Refusal, "post_merge_lifecycle_changed"):
            self.produce()

    def test_exactly_100_events_reads_the_empty_second_page(self):
        self.with_history(97)
        self.assertEqual(len(self.events), 100)
        self.assertEqual(self.produce(), self.receipt)
        self.assertEqual(self.timeline_calls(), self.pages(1, 2))

    def test_short_first_page_reads_once(self):
        self.assertEqual(self.produce(), self.receipt)
        self.assertEqual(self.timeline_calls(), self.pages(1))

    def test_49_full_pages_and_a_short_page_pass_at_the_bound(self):
        self.with_history(4996)
        self.assertEqual(len(self.events), 4999)
        self.assertEqual(self.produce(), self.receipt)
        self.assertEqual(self.timeline_calls(), self.pages(*range(1, 51)))

    def test_50_full_pages_refuse_without_reading_page_51(self):
        # 5,000 events: a full last page cannot prove the timeline ended.
        self.with_history(4997)
        self.assertEqual(len(self.events), 5000)
        self.assert_incomplete(self.produce)
        self.assertEqual(self.timeline_calls(), self.pages(*range(1, 51)))
        self.calls.clear()
        self.with_history(6000)
        self.assert_incomplete(self.verify)
        self.assertEqual(self.timeline_calls(), self.pages(*range(1, 51)))

    def test_unreadable_or_failed_page_refuses(self):
        for page in (1, 2):
            for failure in (handoff.Refusal("github_read_failed"),
                            handoff.Refusal("github_read_unavailable"),
                            handoff.Refusal("github_response_bound"),
                            handoff.Refusal("duplicate_json_key"),
                            json.JSONDecodeError("synthetic", "", 0)):
                for call in ("produce", "verify"):
                    with self.subTest(page=page, failure=failure, call=call):
                        self.setUp()
                        self.with_history(127)
                        self.timeline_pages[page] = failure
                        with redirect_stderr(io.StringIO()):
                            self.assert_incomplete(getattr(self, call))
                        self.assertEqual(self.timeline_calls(), self.pages(*range(1, page + 1)))

    def test_truncated_or_malformed_page_refuses(self):
        full = [{"event": "commented", "id": 500 + index} for index in range(100)]
        for page, value in (
            (2, None), (2, {}), (2, {"items": []}), (2, "[]"),
            (2, [{"event": "merged", "commit_id": MERGE}, "commented"]),
            (2, [None]),
            # More than a full page: the server ignored per_page, so the
            # page boundary, and with it completeness, is unknown.
            (2, full + [{"event": "commented", "id": 999}]),
            (1, full + [{"event": "commented", "id": 999}]),
        ):
            with self.subTest(page=page, value=str(value)[:40]):
                self.setUp()
                self.with_history(127)
                self.timeline_pages[page] = value
                self.assert_incomplete(self.produce)
                self.assertEqual(self.timeline_calls(), self.pages(*range(1, page + 1)))

    def test_failed_page_diagnostic_names_only_page_and_category(self):
        self.with_history(127)
        self.timeline_pages[2] = handoff.Refusal("github_read_failed")
        output = io.StringIO()
        with redirect_stderr(output):
            self.assert_incomplete(self.produce)
        self.assertEqual(output.getvalue(),
                         "Timeline page 2 unreadable: github_read_failed\n")
        self.setUp()
        self.with_history(127)
        self.timeline_pages[1] = json.JSONDecodeError("secret-looking text", "token=x", 0)
        output = io.StringIO()
        with redirect_stderr(output):
            self.assert_incomplete(self.produce)
        self.assertEqual(output.getvalue(), "Timeline page 1 unreadable: malformed_json\n")

    def test_routes_are_numbered_repository_routes_never_response_urls(self):
        self.with_history(127)
        self.events[0]["url"] = "https://example.invalid/next"
        self.produce()
        for route in self.timeline_calls():
            self.assertRegex(route, r"\Arepos/jeter-1/hass-mcp-admin/issues/5/timeline"
                                    r"\?per_page=100&page=[1-9][0-9]?\Z")

    def test_bounds_match_the_pre_merge_ready_read(self):
        # enable-auto-merge.yml reads the Ready timeline with github_retry
        # api-get --pages 50 over per_page=100; both readers share one bound.
        workflow = (ROOT / ".github/workflows/enable-auto-merge.yml").read_text()
        self.assertIn('github_retry.py api-get --pages 50 \\\n'
                      '            --route "repos/${REPOSITORY}/issues/${PR_NUMBER}/timeline?per_page=100"',
                      workflow)
        self.assertEqual((handoff.TIMELINE_PAGES, handoff.TIMELINE_PAGE_SIZE),
                         (retry.MAX_PAGES, retry.PAGE_SIZE))
        self.assertEqual((handoff.TIMELINE_PAGES, handoff.TIMELINE_PAGE_SIZE), (50, 100))

    def test_cli_names_timeline_incomplete(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["publication_handoff.py", "produce", "--ready", "r", "--output", "o"]), \
                patch.object(Path, "read_text", return_value='{"event_id": 10}'), \
                patch.object(handoff, "produce", side_effect=handoff.Refusal("timeline_incomplete")), \
                redirect_stderr(output):
            with self.assertRaises(SystemExit) as stopped:
                handoff.main()
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(output.getvalue(), "Publication handoff refused: timeline_incomplete\n")


class SourceMergeJobRereadTests(unittest.TestCase):
    """HAMCP-258: GitHub reported merge runs complete before their job records
    settled (2026-10-30, runs 41122145397 and 41122307269), so one jobs
    snapshot refused a lifecycle no-op and a successful merge."""

    setUp, bind_artifact, api, timeline_page, git, verify = (
        HandoffTests.setUp, HandoffTests.bind_artifact, HandoffTests.api,
        HandoffTests.timeline_page, HandoffTests.git, HandoffTests.verify)
    JOBS = f"{PREFIX}/actions/runs/7/attempts/1/jobs?per_page=100"
    RETIRE = {"head_sha": HEAD, "name": "retire-stale-ready-run", "run_id": 7, "run_attempt": 1,
              "status": "completed", "conclusion": "skipped"}

    def sequence(self, *snapshots):
        """Serve one jobs snapshot per read; the last one repeats."""
        reads = iter(snapshots)
        last = None

        def api(route, binary=False):
            nonlocal last
            if route == self.JOBS:
                self.calls.append(route)
                last = next(reads, last)
                jobs = [self.RETIRE] + ([] if last is None else [last])
                return deepcopy({"total_count": len(jobs), "jobs": jobs})
            return HandoffTests.api(self, route, binary)
        return api

    def responses(self, *lists):
        """Serve one whole jobs response per read; the last one repeats."""
        reads = iter(lists)
        last = None

        def api(route, binary=False):
            nonlocal last
            if route == self.JOBS:
                self.calls.append(route)
                last = next(reads, last)
                return deepcopy(last)
            return HandoffTests.api(self, route, binary)
        return api

    def verify_with(self, api):
        return handoff_verify.verify(7, 1, MERGE, api, self.git,
                                     sleep=self.sleeps.append, log=self.logs.append)

    def job_with(self, **fields):
        return {**self.job, **fields}

    def test_absent_then_successful_merge_job_publishes_the_merge(self):
        # Reproduces #1118's window: the attempt's job records had not settled.
        api = self.sequence(None, self.job_with(status="in_progress", conclusion=None), self.job)
        result = self.verify_with(api)
        self.assertEqual(result["release_action"], "inspect")
        self.assertEqual(result["release_sha"], MERGE)
        self.assertEqual(self.sleeps, [5, 10])
        self.assertEqual(self.calls.count(self.JOBS), 3)
        self.assertEqual(len(self.logs), 3)
        self.assertIn("merge-authorized-head absent", self.logs[0])
        self.assertIn("status in_progress, conclusion none, attempt 1", self.logs[1])
        self.assertIn("status completed, conclusion success, attempt 1", self.logs[2])

    def test_contradictory_unsuccessful_read_settles_to_success(self):
        # The source run already concluded success, so a failed merge job is
        # re-read rather than trusted; only the settled success publishes.
        for transient in ("failure", "cancelled", None):
            with self.subTest(transient=transient):
                self.calls, self.sleeps, self.logs = [], [], []
                api = self.sequence(self.job_with(conclusion=transient), self.job)
                self.assertEqual(self.verify_with(api)["release_action"], "inspect")
                self.assertEqual(self.sleeps, [5])

    def test_absent_then_skipped_merge_job_is_a_lifecycle_no_op(self):
        # Reproduces #1117: the skipped job record appeared after the check.
        api = self.sequence(None, self.job_with(conclusion="skipped"))
        self.assertEqual(self.verify_with(api), {"release_action": "none"})
        self.assertEqual(self.sleeps, [5])
        self.assertFalse(any("artifacts" in route for route in self.calls))

    def test_settled_success_reads_once_without_waiting(self):
        self.assertEqual(self.verify()["release_action"], "inspect")
        self.assertEqual(self.sleeps, [])
        self.assertEqual(self.calls.count(self.JOBS), 1)
        self.assertEqual(self.logs, [
            "Source merge job read 1/6: run 7 attempt 1, total_count 1, 1 job(s) listed "
            "[merge-authorized-head completed/success attempt 1], "
            "merge-authorized-head status completed, conclusion success, attempt 1"])

    def assert_refused(self, api, category):
        with self.assertRaises(handoff.Refusal) as refused:
            self.verify_with(api)
        self.assertEqual(str(refused.exception), category)
        self.assertFalse(any("artifacts" in route for route in self.calls))

    def test_truly_unsuccessful_merge_job_stays_source_merge_unsuccessful(self):
        for conclusion in ("failure", "cancelled", "timed_out", "action_required"):
            with self.subTest(conclusion=conclusion):
                self.calls, self.sleeps, self.logs = [], [], []
                self.assert_refused(self.sequence(self.job_with(conclusion=conclusion)),
                                    "source_merge_unsuccessful")
                self.assertEqual(self.sleeps, list(handoff.JOB_READ_DELAYS))
                self.assertEqual(self.calls.count(self.JOBS), 6)
                self.assertEqual(len(self.logs), 7)
                self.assertIn(f"read 6/6: run 7 attempt 1, total_count 2, 2 job(s) listed "
                              f"[retire-stale-ready-run completed/skipped attempt 1; "
                              f"merge-authorized-head completed/{conclusion} attempt 1], "
                              f"merge-authorized-head status completed, conclusion {conclusion}, "
                              f"attempt 1", self.logs[-2])
                self.assertEqual(self.logs[-1], (
                    "Source merge job refused after 6 reads: source_merge_unsuccessful; final set "
                    "total_count 2, 2 job(s) listed, 1 merge-authorized-head match(es), "
                    "names [merge-authorized-head, retire-stale-ready-run]"))

    def test_status_still_not_final_after_the_window_has_its_own_reason(self):
        for status, conclusion in (("in_progress", None), ("queued", None),
                                   ("waiting", None), ("completed", None),
                                   ("in_progress", "success"), (None, "success"),
                                   ("in_progress", "skipped"), ("queued", "skipped"),
                                   (None, "skipped")):
            with self.subTest(status=status, conclusion=conclusion):
                self.calls, self.sleeps, self.logs = [], [], []
                self.assert_refused(self.sequence(self.job_with(status=status, conclusion=conclusion)),
                                    "source_merge_not_final")
                self.assertEqual(self.sleeps, list(handoff.JOB_READ_DELAYS))
                self.assertEqual(self.calls.count(self.JOBS), 6)
                self.assertEqual(len(self.logs), 7)
                self.assertTrue(self.logs[-1].startswith(
                    "Source merge job refused after 6 reads: source_merge_not_final;"))

    def test_merge_job_still_absent_after_the_window_is_a_job_mismatch(self):
        self.assert_refused(self.sequence(None), "source_job_mismatch")
        self.assertEqual(self.sleeps, list(handoff.JOB_READ_DELAYS))
        self.assertEqual(len(self.logs), 7)
        self.assertTrue(all(line.endswith("merge-authorized-head absent") for line in self.logs[:6]))
        self.assertEqual(self.logs[-1], (
            "Source merge job refused after 6 reads: source_job_mismatch; final set total_count 1, "
            "1 job(s) listed, 0 merge-authorized-head match(es), names [retire-stale-ready-run]"))

    def test_wrong_run_attempt_or_head_binding_refuses_at_once(self):
        for key, bad in (("run_id", 6), ("run_attempt", 2), ("head_sha", BASE),
                         ("run_id", "7"), ("run_attempt", True)):
            for before in ((), (None,), (self.job_with(status="in_progress", conclusion=None),)):
                with self.subTest(key=key, bad=bad, before=before):
                    self.calls, self.sleeps, self.logs = [], [], []
                    # Even a "successful" job from another run or attempt is never read as ours.
                    self.assert_refused(self.sequence(*before, self.job_with(**{key: bad})),
                                        "source_job_mismatch")
                    self.assertEqual(self.sleeps, [5] * len(before))
                    # The refused read itself is logged before the refusal.
                    self.assertEqual(len(self.logs), len(before) + 2)
                    self.assertIn(f"read {len(before) + 1}/6", self.logs[-2])
                    self.assertEqual(self.logs[-1], (
                        f"Source merge job refused at read {len(before) + 1}/6: source_job_mismatch, "
                        "merge-authorized-head bound to another run, attempt or head"))

    def test_foreign_duplicate_refuses_at_once(self):
        # A duplicate is retried only while every copy is bound to this attempt.
        api = self.responses({"total_count": 2, "jobs": [self.job, self.job_with(run_attempt=2)]})
        self.assert_refused(api, "source_job_mismatch")
        self.assertEqual(self.sleeps, [])
        self.assertEqual(len(self.logs), 2)

    def test_duplicate_merge_jobs_settling_to_one_publish(self):
        api = self.responses({"total_count": 2, "jobs": [self.job, deepcopy(self.job)]},
                             {"total_count": 2, "jobs": [self.RETIRE, self.job]})
        self.assertEqual(self.verify_with(api)["release_action"], "inspect")
        self.assertEqual(self.sleeps, [5])
        self.assertEqual(self.calls.count(self.JOBS), 2)
        self.assertEqual(len(self.logs), 2)
        self.assertTrue(self.logs[0].endswith("merge-authorized-head 2 matches"))

    def test_count_and_list_disagreement_settling_publishes(self):
        # total_count already names a job the list does not yet return.
        api = self.responses({"total_count": 2, "jobs": [self.job]},
                             {"total_count": 1, "jobs": [self.RETIRE, self.job]},
                             {"total_count": 2, "jobs": [self.RETIRE, self.job]})
        self.assertEqual(self.verify_with(api)["release_action"], "inspect")
        self.assertEqual(self.sleeps, [5, 10])
        self.assertIn("total_count 2, 1 job(s) listed", self.logs[0])
        self.assertIn("total_count 1, 2 job(s) listed", self.logs[1])

    def test_persistent_job_set_mismatch_refuses_after_the_window(self):
        for name, response, matches in (
                ("duplicate", {"total_count": 2, "jobs": [self.job, deepcopy(self.job)]}, 2),
                ("count above list", {"total_count": 2, "jobs": [self.job]}, 1),
                ("count below list", {"total_count": 1, "jobs": [self.RETIRE, self.job]}, 1),
                ("absent", {"total_count": 1, "jobs": [self.RETIRE]}, 0)):
            with self.subTest(name=name):
                self.calls, self.sleeps, self.logs = [], [], []
                self.assert_refused(self.responses(response), "source_job_mismatch")
                self.assertEqual(self.sleeps, list(handoff.JOB_READ_DELAYS))
                self.assertEqual(self.calls.count(self.JOBS), 6)
                self.assertEqual(len(self.logs), 7)
                self.assertTrue(all(f"read {n}/6:" in line for n, line in enumerate(self.logs[:6], 1)))
                self.assertIn(f"total_count {response['total_count']}, "
                              f"{len(response['jobs'])} job(s) listed, "
                              f"{matches} merge-authorized-head match(es)", self.logs[-1])

    def test_duplicate_merge_job_in_the_final_read_refuses(self):
        api = self.responses(*[{"total_count": 1, "jobs": [self.RETIRE]}] * 5,
                             {"total_count": 2, "jobs": [self.job, deepcopy(self.job)]})
        self.assert_refused(api, "source_job_mismatch")
        self.assertEqual(self.calls.count(self.JOBS), 6)
        self.assertTrue(self.logs[5].endswith("merge-authorized-head 2 matches"))
        self.assertIn("2 merge-authorized-head match(es)", self.logs[-1])

    def test_publish_1117_observed_job_set_settles_to_a_lifecycle_no_op(self):
        # #1117 (2026-10-30): source run 41122145397 attempt 1 listed only its
        # successful retire-stale-ready-run when publish read it at 20:21:22;
        # the skipped merge-authorized-head record was created at 20:21:26.
        retire = {**self.RETIRE, "conclusion": "success"}
        merge = self.job_with(conclusion="skipped")
        for first in ({"total_count": 1, "jobs": [retire]},
                      {"total_count": 2, "jobs": [retire]}):
            with self.subTest(first=first):
                self.calls, self.sleeps, self.logs = [], [], []
                api = self.responses(first, {"total_count": 2, "jobs": [retire, merge]})
                self.assertEqual(self.verify_with(api), {"release_action": "none"})
                self.assertEqual(self.sleeps, [5])
                self.assertFalse(any("artifacts" in route for route in self.calls))
                self.assertIn("[retire-stale-ready-run completed/success attempt 1], "
                              "merge-authorized-head absent", self.logs[0])
                self.assertIn("merge-authorized-head status completed, conclusion skipped",
                              self.logs[1])

    def test_non_final_skipped_job_is_re_read(self):
        not_final = self.job_with(status="in_progress", conclusion="skipped")
        api = self.sequence(not_final, self.job)
        self.assertEqual(self.verify_with(api)["release_action"], "inspect")
        self.assertEqual(self.sleeps, [5])
        self.calls, self.sleeps, self.logs = [], [], []
        api = self.sequence(not_final, self.job_with(conclusion="skipped"))
        self.assertEqual(self.verify_with(api), {"release_action": "none"})
        self.assertEqual(self.sleeps, [5])
        self.assertEqual(self.calls.count(self.JOBS), 2)
        self.assertFalse(any("artifacts" in route for route in self.calls))

    def test_malformed_or_oversized_job_list_refuses_at_once_with_a_log(self):
        for response, category in (
                ([], "malformed_collection"),
                ({"total_count": "1", "jobs": [self.job]}, "malformed_collection"),
                ({"total_count": 1, "jobs": "x"}, "malformed_collection"),
                ({"total_count": 1, "jobs": ["x"]}, "malformed_collection"),
                ({"total_count": 101, "jobs": [self.job]}, "incomplete_collection"),
                ({"total_count": -1, "jobs": []}, "incomplete_collection"),
                ({"total_count": 1, "jobs": [self.job] * 101}, "incomplete_collection")):
            with self.subTest(response=str(response)[:60]):
                self.calls, self.sleeps, self.logs = [], [], []
                self.assert_refused(self.responses(response), category)
                self.assertEqual(self.sleeps, [])
                self.assertEqual(self.logs, [f"Source merge job read 1/6: run 7 attempt 1, "
                                             f"job list refused: {category}"])

    def test_only_the_triggering_attempt_route_is_read(self):
        self.run["run_attempt"] = 2
        self.data[f"{PREFIX}/actions/runs/7/attempts/2/jobs?per_page=100"] = {
            "total_count": 1, "jobs": [self.job_with(run_attempt=2)]}
        with self.assertRaises(handoff.Refusal):
            handoff_verify.verify(7, 2, MERGE, self.api, self.git,
                                  sleep=self.sleeps.append, log=self.logs.append)
        jobs_routes = [route for route in self.calls if "/jobs" in route]
        self.assertEqual(jobs_routes, [f"{PREFIX}/actions/runs/7/attempts/2/jobs?per_page=100"])
        self.assertFalse(any("attempts/1/" in route for route in self.calls))

    def test_refusal_log_is_bounded_and_carries_no_api_text(self):
        hostile = "::add-mask::synthetic-secret-marker"
        api = self.sequence(self.job_with(status=hostile, conclusion="Failure\nsynthetic-secret-marker"))
        output = io.StringIO()
        with redirect_stderr(output), self.assertRaises(handoff.Refusal) as refused:
            handoff_verify.verify(7, 1, MERGE, api, self.git, sleep=self.sleeps.append)
        self.assertEqual(str(refused.exception), "source_merge_not_final")
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 7)
        self.assertIn("merge-authorized-head status invalid, conclusion invalid, attempt 1", lines[-2])
        self.assertNotIn("synthetic-secret-marker", output.getvalue())
        self.assertNotIn("::", output.getvalue())

    def test_listed_sibling_fields_are_bounded_in_the_log(self):
        hostile = {"name": "::add-mask::synthetic-secret-marker", "run_attempt": "1\nsynthetic-secret-marker",
                   "status": "completed", "conclusion": "skipped", "run_id": 7, "head_sha": HEAD}
        api = self.responses({"total_count": 1, "jobs": [hostile]})
        self.assert_refused(api, "source_job_mismatch")
        text = "\n".join(self.logs)
        self.assertIn("[invalid completed/skipped attempt invalid]", self.logs[0])
        self.assertIn("names [invalid]", self.logs[-1])
        self.assertNotIn("synthetic-secret-marker", text)
        self.assertNotIn("::", text)

    def test_production_default_waits_between_reads(self):
        api = self.sequence(None, self.job)
        with patch.object(handoff.time, "sleep") as waited, redirect_stderr(io.StringIO()):
            self.assertEqual(handoff_verify.verify(7, 1, MERGE, api, self.git)["release_action"],
                             "inspect")
        waited.assert_called_once_with(5)

    def test_observed_field_tokens(self):
        self.assertEqual(handoff.observed(None), "none")
        self.assertEqual(handoff.observed("completed"), "completed")
        self.assertEqual(handoff.observed("timed_out"), "timed_out")
        for bad in ("", "Success", "a" * 33, "in-progress", 1, ["success"], "success\n"):
            with self.subTest(bad=bad):
                self.assertEqual(handoff.observed(bad), "invalid")
        self.assertEqual(handoff.observed("a" * 32), "a" * 32)
        self.assertEqual(handoff.observed_name("merge-authorized-head"), "merge-authorized-head")
        self.assertEqual(handoff.observed_name("a" * 64), "a" * 64)
        for bad in ("", "-x", "Merge", "a" * 65, "a b", "a\n", None, 1):
            with self.subTest(name=bad):
                self.assertEqual(handoff.observed_name(bad), "invalid")
        self.assertEqual(handoff.observed_attempt(1), "1")
        self.assertEqual(handoff.observed_attempt(999_999), "999999")
        for bad in (0, -1, 1_000_000, True, "1", None, 1.0):
            with self.subTest(attempt=bad):
                self.assertEqual(handoff.observed_attempt(bad), "invalid")

    def test_cli_refusal_names_the_new_category(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["publication_handoff_verify.py"]), \
                patch.object(handoff_verify, "verify",
                             side_effect=handoff.Refusal("source_merge_not_final")), \
                redirect_stderr(output):
            with self.assertRaises(SystemExit) as stopped:
                handoff_verify.main()
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(output.getvalue(), "Publication handoff refused: source_merge_not_final\n")

    def test_read_window_is_bounded_inside_the_detect_job_timeout(self):
        self.assertEqual(handoff.JOB_READ_DELAYS, (5, 10, 15, 20, 30))
        workflow = yaml.safe_load((ROOT / ".github/workflows/publish-rc-image.yml").read_text())
        detect = workflow["jobs"]["detect-release"]["timeout-minutes"] * 60
        # Every read can take its full 30 s subprocess timeout; half the job stays free.
        worst = sum(handoff.JOB_READ_DELAYS) + (len(handoff.JOB_READ_DELAYS) + 1) * 30
        self.assertLessEqual(worst, detect / 2)


class ClaimTests(unittest.TestCase):
    def setUp(self):
        self.value = {"schema": 2, "release_sha": MERGE, "version": "2.3.0-beta.5",
                      "workflow_sha": MERGE, "run_id": 9, "run_attempt": 1, "event": "workflow_run",
                      "handoff": {"release_sha": MERGE, "run_id": 7, "run_attempt": 1,
                                  "workflow_id": 8, "event": "pull_request_target", "head_sha": HEAD}}
        self.tags = {}
        self.reference = None
        self.lock = threading.Lock()
        self.writes = []

    def post(self, route, payload):
        with self.lock:
            self.writes.append(route)
            if route.endswith("/git/tags"):
                oid = hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()
                self.tags[oid] = {"sha": oid, "tag": payload["tag"], "message": payload["message"],
                                  "object": {"type": "commit", "sha": payload["object"]}}
                return {"sha": oid}
            self.assertEqual(route, PREFIX + "/git/refs")
            if self.reference is not None:
                raise handoff.Refusal("already_exists")
            self.reference = {"ref": payload["ref"], "object": {"type": "tag", "sha": payload["sha"]}}
            return deepcopy(self.reference)

    def api(self, route):
        if "/git/ref/" in route:
            return deepcopy(self.reference)
        return deepcopy(self.tags[route.rsplit("/", 1)[1]])

    def test_claim_requires_exact_protected_publisher_context(self):
        env = {
            "GITHUB_REPOSITORY": handoff.REPOSITORY, "GITHUB_REF": "refs/heads/main",
            "GITHUB_WORKFLOW_REF": handoff.REPOSITORY + "/.github/workflows/publish-rc-image.yml@refs/heads/main",
            "GITHUB_SHA": MERGE, "GITHUB_WORKFLOW_SHA": MERGE,
            "GITHUB_RUN_ID": "9", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "workflow_run",
        }
        self.assertEqual(claim.identity(env, MERGE, self.value["version"], json.dumps(self.value["handoff"])), self.value)
        for key, wrong in (("GITHUB_WORKFLOW_REF", "untrusted/workflow"),
                           ("GITHUB_WORKFLOW_SHA", HEAD), ("GITHUB_REF", "refs/heads/feature"),
                           ("GITHUB_REPOSITORY", "foreign/repo"), ("GITHUB_EVENT_NAME", "pull_request")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                claim.identity({**env, key: wrong}, MERGE, self.value["version"], json.dumps(self.value["handoff"]))

    def test_automatic_claim_requires_bounded_binding_before_any_write(self):
        candidates = [{key: value for key, value in self.value.items() if key != "handoff"},
                      {**self.value, "schema": 1}]
        for key, bad in (("run_id", True), ("run_id", 10 ** 20), ("run_attempt", 101),
                         ("workflow_id", 0), ("release_sha", HEAD), ("event", "push"),
                         ("head_sha", "invalid")):
            candidates.append({**self.value, "handoff": {**self.value["handoff"], key: bad}})
        for candidate in candidates:
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                claim.create(candidate, self.post, self.api)
        self.assertEqual(self.writes, [])

    def test_push_and_manual_schema_one_claims_remain_recoverable(self):
        for event in ("push", "workflow_dispatch"):
            with self.subTest(event=event):
                self.setUp()
                value = {key: item for key, item in self.value.items() if key != "handoff"}
                value.update(schema=1, event=event)
                claim.create(value, self.post, self.api)
                self.assertIsNone(claim.resume(value, 9, 1, MERGE, event, self.api))
                self.assertEqual(len(self.writes), 2)

    def test_unbound_automatic_record_is_not_repaired_or_recovered(self):
        claim.create(self.value, self.post, self.api)
        tag = self.tags[self.reference["object"]["sha"]]
        unbound = {key: value for key, value in self.value.items() if key != "handoff"}
        unbound["schema"] = 1
        tag["message"] = json.dumps(unbound)
        with self.assertRaises(ValueError):
            claim.resume(self.value, 9, 1, MERGE, "workflow_run", self.api)
        self.assertEqual(len(self.writes), 2)

    def test_create_and_exact_digest_resume_succeed_without_new_writes(self):
        claim.create(self.value, self.post, self.api)
        self.assertEqual(claim.read(self.value["version"], self.api), self.value)
        claim.resume(self.value, 9, 1, MERGE, "workflow_run", self.api)
        self.assertEqual(len(self.writes), 2)

    def test_duplicate_same_attempt_or_rerun_cannot_claim_again(self):
        claim.create(self.value, self.post, self.api)
        for attempt in (1, 2):
            candidate = {**self.value, "run_attempt": attempt}
            with self.assertRaises(ValueError):
                claim.create(candidate, self.post, self.api)
        self.assertEqual(claim.read(self.value["version"], self.api), self.value)

    def test_concurrent_handoffs_only_one_can_pass_build_authority(self):
        def attempt(run_id):
            try:
                claim.create({**self.value, "run_id": run_id}, self.post, self.api)
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sum(workers.map(attempt, (8, 9))), 1)

    def test_uncertain_creation_does_not_retry_or_delete_marker(self):
        def ambiguous(route, payload):
            result = self.post(route, payload)
            if route.endswith("/git/refs"):
                raise handoff.Refusal("acknowledgement_lost")
            return result
        with self.assertRaises(ValueError):
            claim.create(self.value, ambiguous, self.api)
        self.assertIsNotNone(self.reference)
        self.assertEqual(len(self.writes), 2)
        with self.assertRaises(ValueError):
            claim.create(self.value, self.post, self.api)

    def test_failed_readback_consumes_authority(self):
        with self.assertRaises((ValueError, AttributeError)):
            claim.create(self.value, self.post, lambda route: {})
        with self.assertRaises(ValueError):
            claim.create(self.value, self.post, self.api)

    def test_recovery_cannot_borrow_other_run_attempt_commit_or_version(self):
        claim.create(self.value, self.post, self.api)
        for run, attempt, workflow, event in ((8, 1, MERGE, "workflow_run"), (9, 2, MERGE, "workflow_run"),
                                             (9, 1, HEAD, "workflow_run"), (9, 1, MERGE, "push")):
            with self.subTest(run=run, attempt=attempt, workflow=workflow, event=event):
                with self.assertRaises(ValueError):
                    claim.resume(self.value, run, attempt, workflow, event, self.api)
        with self.assertRaises(ValueError):
            claim.resume({**self.value, "release_sha": HEAD}, 9, 1, MERGE, "workflow_run", self.api)
        self.assertEqual(len(self.writes), 2)


class WorkflowBoundaryTests(unittest.TestCase):
    def test_handoff_validation_read_only_and_claim_precedes_registry_access(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/publish-rc-image.yml").read_text())
        events = workflow.get("on", workflow.get(True))
        self.assertEqual(events["workflow_run"], {"workflows": ["Merge owner-authorized pull request"],
                                                 "types": ["completed"]})
        self.assertEqual(workflow["permissions"], {})
        self.assertNotIn("write", workflow["jobs"]["detect-release"]["permissions"].values())
        # HAMCP-204: the claim moved to its own job. It still follows an
        # authority recheck, and the registry-holding build job needs it, so
        # no GHCR login or build can start before the attempt is consumed.
        jobs = workflow["jobs"]
        steps = jobs["claim"]["steps"]
        names = [step.get("name") for step in steps]
        claim_index = names.index("Consume create-only publication attempt authority")
        self.assertEqual(names[claim_index - 1], "Revalidate publication authority before claiming the attempt")
        self.assertEqual(claim_index + 1, len(names))
        self.assertIn("claim", jobs["build"]["needs"])
        build_names = [step.get("name") for step in jobs["build"]["steps"]]
        self.assertEqual(build_names[build_names.index("Revalidate publication authority before registry access"):],
                         ["Revalidate publication authority before registry access",
                          "Bind the image build to this attempt's publication claim",
                          "Log in to GHCR", "Build release commit without a temporary tag"])
        for name, job in jobs.items():
            if name != "build":
                job_names = [step.get("name") for step in job.get("steps", [])]
                self.assertNotIn("Log in to GHCR", job_names, name)
                self.assertNotIn("Build release commit without a temporary tag", job_names, name)
        self.assertIn('"$SOURCE_MODE" == "resume_digest"', steps[claim_index]["run"])
        self.assertIn('publication_claim.py" resume', steps[claim_index]["run"])
        text = (ROOT / ".github/workflows/publish-rc-image.yml").read_text()
        needle = '"$DETECTED_RELEASE_MODE" == "protected_merge_handoff"'
        self.assertEqual(text.count(needle), 6)
        locations = {(name, step.get("name")): str(step.get("run", "")).count(needle)
                     for name, job in jobs.items() for step in job.get("steps", [])
                     if needle in str(step.get("run", ""))}
        self.assertEqual(locations, {
            ("verify-release", "Validate protected release commit"): 1,
            ("claim", "Revalidate publication authority before claiming the attempt"): 1,
            ("build", "Revalidate publication authority before registry access"): 1,
            ("promote", "Revalidate publication authority before final image tags"): 1,
            ("promote", "Finalize release commit and annotated tag"): 1,
            ("promote", "Create and verify GitHub Release"): 1,
        })
        self.assertNotIn("actions: write", text)


if __name__ == "__main__":
    unittest.main()
