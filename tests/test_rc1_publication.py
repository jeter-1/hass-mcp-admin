import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

from awesomeversion import AwesomeVersion
import yaml


ROOT = Path(__file__).resolve().parents[1]
CI_PATH = ROOT / ".github" / "workflows" / "ci.yml"
PUBLISH_PATH = ROOT / ".github" / "workflows" / "publish-rc-image.yml"
TAG_GUARD_PATH = ROOT / "scripts" / "assert_registry_tags_absent.sh"
ANCESTOR_GUARD_PATH = ROOT / "scripts" / "assert_protected_release_ancestor.sh"
PROMOTION_PATH = ROOT / "scripts" / "promote_next_release.py"
RELEASE_TRANSITION_PATH = ROOT / "scripts" / "release_transition.py"
GUARDED_PUBLISHER_PATH = (
    ROOT / "scripts" / "publish_registry_tags_guarded.py"
)
SOURCE_VERIFIER_PATH = ROOT / "scripts" / "verify_publication_source_image.py"
IMAGE = "ghcr.io/jeter-1/hass-mcp-engineering-beta"
NEXT_VERSION = "2.2.0-rc.1"
PROMOTION_FIXTURE_CURRENT_VERSION = "2.2.0-beta.58"
PLATFORMS = ("linux/amd64", "linux/arm64")
# HAMCP-204: the former single promote job is split into this ordered chain.
PUBLICATION_CHAIN = ("verify-release", "claim", "build", "verify-image", "promote")
BUILD_ARGUMENTS = (
    "BUILD_VERSION",
    "HAMCP_BUILD_SHA",
    "HAMCP_BUILD_TIME",
    "HAMCP_BUILD_DIRTY",
)

PROMOTION_SPEC = importlib.util.spec_from_file_location(
    "promote_next_release",
    PROMOTION_PATH,
)
PROMOTION_MODULE = importlib.util.module_from_spec(PROMOTION_SPEC)
assert PROMOTION_SPEC.loader is not None
PROMOTION_SPEC.loader.exec_module(PROMOTION_MODULE)
CURRENT_REPOSITORY_VERSION = PROMOTION_MODULE.advertised_version(ROOT)
CURRENT_STAGED_VERSION = (
    PROMOTION_MODULE.read_next_version(ROOT)
    if (ROOT / PROMOTION_MODULE.NEXT_VERSION_PATH).exists()
    else CURRENT_REPOSITORY_VERSION
)


def load_workflow(path):
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise AssertionError(f"workflow is not a mapping: {path}")
    return value


def workflow_events(workflow):
    return workflow.get("on", workflow.get(True))


def action_steps(job, action_prefix):
    return [
        step
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith(action_prefix)
    ]


def run_steps(job):
    return [str(step["run"]) for step in job.get("steps", []) if "run" in step]


def named_step(job, name):
    matches = [step for step in job.get("steps", []) if step.get("name") == name]
    if len(matches) != 1:
        raise AssertionError(f"expected exactly one step named {name!r}")
    return matches[0]


def _step_materialized_policies(job):
    """Return the policy scripts a job materializes from the workflow authority."""
    names = set()
    for step in run_steps(job):
        match = re.search(r"for policy in ([A-Za-z0-9_. \\\n]+); do", step)
        if match:
            names.update(match.group(1).replace("\\", " ").split())
    return names


def step_names(job):
    return [step.get("name", "") for step in job.get("steps", [])]


def assignment_lines(value):
    result = {}
    for raw_line in str(value).splitlines():
        line = raw_line.strip()
        if line:
            key, separator, item = line.partition("=")
            if not separator:
                raise AssertionError(f"expected KEY=VALUE workflow input: {line!r}")
            result[key] = item
    return result


class AutomatedPromotionWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ci = load_workflow(CI_PATH)
        cls.workflow = load_workflow(PUBLISH_PATH)
        cls.jobs = cls.workflow["jobs"]
        # HAMCP-204 split the former single privileged job into
        # least-privilege jobs: verify-release -> claim -> build ->
        # verify-image -> promote, plus a permissionless always() summary.
        cls.verify_release = cls.jobs["verify-release"]
        cls.claim = cls.jobs["claim"]
        cls.build = cls.jobs["build"]
        cls.verify_image = cls.jobs["verify-image"]
        cls.promote = cls.jobs["promote"]
        cls.summary = cls.jobs["summary"]
        cls.steps = cls.promote["steps"]
        cls.text = PUBLISH_PATH.read_text(encoding="utf-8")

    def test_only_main_push_verified_handoff_or_guarded_manual_recovery_can_publish(self):
        events = workflow_events(self.workflow)
        self.assertEqual(
            set(events),
            {"push", "workflow_dispatch", "workflow_run"},
        )
        self.assertEqual(events["push"], {"branches": ["main"]})
        dispatch = events["workflow_dispatch"]
        self.assertEqual(set(dispatch), {"inputs"})
        self.assertEqual(
            set(dispatch["inputs"]),
            {
                "release_sha",
                "expected_version",
                "recovery_run_id",
                "recovery_run_attempt",
                "recovery_source_digest",
                "recovery_build_time",
            },
        )
        for name in ("release_sha", "expected_version"):
            value = dispatch["inputs"][name]
            self.assertIs(value["required"], True)
            self.assertEqual(value["type"], "string")
        for name in (
            "recovery_run_id",
            "recovery_run_attempt",
            "recovery_source_digest",
            "recovery_build_time",
        ):
            value = dispatch["inputs"][name]
            self.assertIs(value["required"], False)
            self.assertEqual(value["type"], "string")
        self.assertEqual(self.workflow["permissions"], {})
        self.assertNotIn("push:\n    tags:", self.text)
        self.assertEqual(
            self.workflow["concurrency"],
            {
                "group": "hass-mcp-engineering-release-publication",
                "cancel-in-progress": False,
            },
        )

    def test_every_promotion_workflow_bash_step_parses(self):
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is required to validate workflow scripts")
        for job_name, job in self.jobs.items():
            for step in job.get("steps", []):
                if "run" not in step or step.get("shell", "bash") != "bash":
                    continue
                with self.subTest(job=job_name, step=step.get("name", "unnamed")):
                    result = subprocess.run(
                        [bash, "-n", "-c", str(step["run"])],
                        text=True,
                        capture_output=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_feature_pr_or_promoted_source_is_version_consistent(self):
        versions = PROMOTION_MODULE.authoritative_versions(ROOT)
        self.assertEqual(len(set(versions.values())), 1)
        configured_version = next(iter(versions.values()))
        declaration = ROOT / ".release" / "next-version"
        if declaration.exists():
            current, candidate = PROMOTION_MODULE.validate_candidate(ROOT)
            self.assertEqual(current, configured_version)
            self.assertEqual(candidate, CURRENT_STAGED_VERSION)
            self.assertEqual(
                declaration.read_text(encoding="utf-8").strip(),
                CURRENT_STAGED_VERSION,
            )
        else:
            self.assertEqual(configured_version, CURRENT_REPOSITORY_VERSION)

    def test_staged_or_advertised_version_is_ordered(self):
        versions = PROMOTION_MODULE.authoritative_versions(ROOT)
        configured_version = next(iter(versions.values()))
        declaration = ROOT / ".release" / "next-version"
        if declaration.exists():
            effective_version = declaration.read_text(encoding="utf-8").strip()
            self.assertGreater(
                AwesomeVersion(effective_version),
                AwesomeVersion(configured_version),
            )
        else:
            effective_version = configured_version
            self.assertEqual(configured_version, CURRENT_REPOSITORY_VERSION)
        if declaration.exists():
            self.assertEqual(effective_version, CURRENT_STAGED_VERSION)
        else:
            maintenance_version = AwesomeVersion(effective_version)
            self.assertEqual(
                maintenance_version,
                AwesomeVersion(CURRENT_REPOSITORY_VERSION),
            )
            self.assertGreater(maintenance_version, AwesomeVersion("2.0.0"))

    def test_complete_validation_precedes_release_publication(self):
        self.assertEqual(
            self.jobs["validate"]["uses"],
            "./.github/workflows/ci.yml",
        )
        # HAMCP-437: kept from the retired test_publication_ci_event_context.
        self.assertEqual(self.jobs["validate"]["permissions"], {"contents": "read"})
        self.assertNotIn("needs", self.jobs["detect-release"])
        self.assertEqual(self.jobs["validate"]["needs"], "detect-release")
        self.assertEqual(self.jobs["validate"]["if"],
                         "needs.detect-release.outputs.release_action == 'publish'")
        # Every publication phase waits for complete validation, and each
        # later phase strictly waits for every earlier one.
        validated = ["validate", "detect-release", "recovery-source"]
        chain = PUBLICATION_CHAIN
        for index, name in enumerate(chain):
            with self.subTest(job=name):
                self.assertEqual(
                    self.jobs[name]["needs"],
                    validated + (["verify-release", "verify-release-aggregate"] + list(chain[1:index])
                                 if index else []),
                )
                self.assertEqual(
                    self.jobs[name]["if"],
                    "needs.detect-release.outputs.release_action == 'publish'",
                )
                self.assertEqual(self.jobs[name]["runs-on"], "ubuntu-24.04")
        self.assertEqual(
            self.summary["needs"],
            ["detect-release", *chain],
        )
        self.assertEqual(
            self.summary["if"],
            "always() && needs.detect-release.outputs.release_action == 'publish'",
        )
        self.assertNotIn("prepare-promotion-pr", self.jobs)
        self.assertIn("workflow_call", workflow_events(self.ci))

    def test_dependency_audit_is_a_required_release_validation_gate(self):
        validate_steps = self.ci["jobs"]["validate_prerequisites"]["steps"]
        audit = next(
            step
            for step in validate_steps
            if step.get("name") == "Audit Engineering dependencies"
        )
        self.assertEqual(
            audit["run"],
            "python -m pip_audit --strict --progress-spinner off "
            "--requirement hass_mcp_engineering_beta/requirements.lock",
        )
        install = next(
            step
            for step in validate_steps
            if step.get("name") == "Install dependencies"
        )
        self.assertIn("tests/requirements.lock", install["run"])
        self.assertIn("--require-hashes --only-binary=:all:", install["run"])
        self.assertNotIn("hass_mcp_admin/requirements-dev.txt", install["run"])
        # Only the two read-only jobs install the hashed tests lock; the
        # token-holding claim, build, and promote jobs install nothing.
        for job in (self.verify_release, self.verify_image):
            release_install = named_step(
                job, "Install release validation dependencies"
            )
            self.assertNotIn(
                "hass_mcp_admin/requirements-dev.txt",
                release_install["run"],
            )
        for job in (self.claim, self.build, self.promote):
            self.assertNotIn(
                "Install release validation dependencies", step_names(job)
            )
            self.assertIsNone(
                re.search(r"\bpip\b", "\n".join(run_steps(job)))
            )

    def test_pull_request_ci_requires_materialized_release_state(self):
        validate_steps = self.ci["jobs"]["validate_prerequisites"]["steps"]
        transition_validation = next(
            step
            for step in validate_steps
            if step.get("name") == "Validate exact materialized release transition"
        )
        candidate_validation = next(
            step
            for step in validate_steps
            if step.get("name") == "Validate staged promotion candidate"
        )
        self.assertEqual(
            candidate_validation["run"],
            "python scripts/validate_promotion_candidate.py --repo-root . "
            "--require-materialized",
        )
        transition_script = str(transition_validation["run"])
        self.assertIn(
            "git show origin/main:hass_mcp_engineering_beta/config.yaml",
            transition_script,
        )
        self.assertIn("--validate-transition", transition_script)
        self.assertLess(
            validate_steps.index(transition_validation),
            validate_steps.index(candidate_validation),
        )
        declaration = ROOT / PROMOTION_MODULE.NEXT_VERSION_PATH
        if not declaration.exists():
            self.assertEqual(
                PROMOTION_MODULE.advertised_version(ROOT),
                CURRENT_REPOSITORY_VERSION,
            )
            return
        result = subprocess.run(
            [
                sys.executable,
                "scripts/validate_promotion_candidate.py",
                "--repo-root",
                ".",
                "--require-materialized",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "release declaration is not final review state",
            result.stderr,
        )

    def test_pull_request_ci_rejects_skipped_and_cross_channel_materialization(self):
        validate_steps = self.ci["jobs"]["validate_prerequisites"]["steps"]
        transition_script = str(
            next(
                step["run"]
                for step in validate_steps
                if step.get("name")
                == "Validate exact materialized release transition"
            )
        )
        cases = (
            ("2.2.0-beta.50", "2.2.0-beta.50", True),
            ("2.2.0-beta.50", "2.2.0-beta.51", True),
            ("2.2.0-beta.50", "2.2.0-beta.52", False),
            ("2.2.0-beta.50", "2.2.0-rc2-dev51", False),
            ("2.4.0-rc.1", "2.4.1-beta.1", True),
            ("2.4.0-rc.1", "2.4.1-beta.2", False),
            ("2.4.0-rc.1", "2.4.2-beta.1", False),
            ("2.4.0-rc.1", "2.4.1", False),
        )
        for current, candidate, succeeds in cases:
            with (
                self.subTest(current=current, candidate=candidate),
                tempfile.TemporaryDirectory() as directory,
            ):
                repo = Path(directory)
                config = repo / "hass_mcp_engineering_beta" / "config.yaml"
                script = repo / "scripts" / "promote_next_release.py"
                config.parent.mkdir(parents=True)
                script.parent.mkdir(parents=True)
                config.write_text(f'version: "{current}"\n', encoding="utf-8")
                shutil.copy2(PROMOTION_PATH, script)
                shutil.copy2(
                    RELEASE_TRANSITION_PATH,
                    script.with_name("release_transition.py"),
                )
                subprocess.run(
                    ["git", "init", "-b", "main"],
                    cwd=repo,
                    text=True,
                    capture_output=True,
                    check=True,
                )
                subprocess.run(
                    ["git", "config", "user.name", "CI transition test"],
                    cwd=repo,
                    check=True,
                )
                subprocess.run(
                    ["git", "config", "user.email", "ci-transition@example.invalid"],
                    cwd=repo,
                    check=True,
                )
                subprocess.run(["git", "add", "."], cwd=repo, check=True)
                subprocess.run(
                    ["git", "commit", "-m", "base"],
                    cwd=repo,
                    text=True,
                    capture_output=True,
                    check=True,
                )
                base_sha = subprocess.run(
                    ["git", "rev-parse", "HEAD"],
                    cwd=repo,
                    text=True,
                    capture_output=True,
                    check=True,
                ).stdout.strip()
                subprocess.run(
                    ["git", "update-ref", "refs/remotes/origin/main", base_sha],
                    cwd=repo,
                    check=True,
                )
                config.write_text(f'version: "{candidate}"\n', encoding="utf-8")

                bin_dir = repo / "test-bin"
                bin_dir.mkdir()
                python_wrapper = bin_dir / "python"
                python_wrapper.write_text(
                    f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n',
                    encoding="utf-8",
                )
                python_wrapper.chmod(0o700)
                result = subprocess.run(
                    ["bash", "-c", transition_script],
                    cwd=repo,
                    env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode == 0, succeeds, result.stderr)

    def test_reviewed_release_transition_is_detected_and_validated(self):
        detect_step = self.jobs["detect-release"]["steps"][-1]
        detect = str(detect_step["run"])
        prepare = str(
            named_step(self.verify_release, "Validate protected release commit")["run"]
        )
        self.assertEqual(detect_step["env"]["EVENT_BEFORE"], "${{ github.event.before }}")
        self.assertIn("current_version", detect)
        self.assertIn("previous_version", detect)
        self.assertIn("release_action=publish", detect)
        self.assertIn('EVENT_ACTOR" != "jeter-1', detect)
        self.assertIn('EVENT_TRIGGERING_ACTOR" != "jeter-1', detect)
        self.assertIn('EVENT_REF" != "refs/heads/main', detect)
        self.assertIn("git merge-base --is-ancestor", detect)
        self.assertIn("git diff --quiet", detect)
        self.assertIn(".release/next-version", prepare)
        self.assertNotIn("staged_version", prepare)
        self.assertIn('version="$current_version"', prepare)
        self.assertIn(
            'python scripts/promote_next_release.py --validate-authority "$version"',
            prepare,
        )
        self.assertIn(
            'python scripts/promote_next_release.py --resolve-release-notes "$version"',
            prepare,
        )
        self.assertIn("gh api", prepare)
        self.assertIn("HTTP 404", prepare)
        self.assertIn('--deployed-version "$deployed_version"', prepare)
        self.assertIn('--base-ref "$validation_base"', prepare)
        self.assertIn(
            '--validate-transition "$deployed_version" "$version"',
            prepare,
        )
        self.assertIn("--require-materialized", prepare)
        self.assertIn("actual-release-paths", prepare)
        self.assertIn('git status --porcelain', prepare)
        self.assertNotIn("promote_next_release.py --apply", prepare)
        self.assertNotIn("git commit", prepare)

    def run_release_detector(
        self,
        *,
        subject,
        current_version=CURRENT_REPOSITORY_VERSION,
        previous_version="2.0.0-rc2-dev16",
        previous_staged_version=None,
        current_staged_version=None,
        event_name="push",
        event_actor="jeter-1",
        event_triggering_actor=None,
        event_ref="refs/heads/main",
        event_expected_version=None,
        recovery_run_id="",
        recovery_run_attempt="",
        recovery_source_digest="",
        recovery_build_time="",
        manual_target="release",
        release_topology="linear",
        post_release_staged_version=None,
        runtime_drift=False,
        expect_success=True,
    ):
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is required to execute the release detector")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "hass_mcp_engineering_beta" / "config.yaml"
            config.parent.mkdir(parents=True)

            def git(*arguments):
                return subprocess.run(
                    ["git", *arguments],
                    cwd=root,
                    text=True,
                    capture_output=True,
                    check=True,
                ).stdout.strip()

            git("init", "-b", "main")
            git("config", "user.name", "Detector Fixture")
            git("config", "user.email", "detector-fixture@example.invalid")
            config.write_text(
                f'version: "{previous_version}"\n',
                encoding="utf-8",
            )
            if previous_staged_version is not None:
                declaration = root / ".release" / "next-version"
                declaration.parent.mkdir()
                declaration.write_text(
                    f"{previous_staged_version}\n", encoding="utf-8"
                )
            git("add", "-A")
            git("commit", "-m", "Establish previous Engineering version")
            before = git("rev-parse", "HEAD")

            if release_topology == "feature_merge":
                git("switch", "-c", "reviewed-release")
            elif release_topology != "linear":
                raise AssertionError(
                    f"unsupported release topology: {release_topology}"
                )
            config.write_text(
                f'version: "{current_version}"\n',
                encoding="utf-8",
            )
            declaration = root / ".release" / "next-version"
            if current_staged_version is not None:
                declaration.parent.mkdir(exist_ok=True)
                declaration.write_text(
                    f"{current_staged_version}\n", encoding="utf-8"
                )
            elif declaration.exists():
                declaration.unlink()
            git("add", "-A")
            git("commit", "--allow-empty", "-m", subject)
            feature_release_sha = git("rev-parse", "HEAD")
            if release_topology == "feature_merge":
                git("switch", "main")
                git(
                    "merge",
                    "--no-ff",
                    "reviewed-release",
                    "-m",
                    "Merge reviewed release pull request",
                )
                release_sha = git("rev-parse", "HEAD")
            else:
                release_sha = feature_release_sha

            manual_release_sha = release_sha
            if manual_target == "nonancestor":
                git("switch", "-c", "unrelated-release", before)
                config.write_text(
                    f'version: "{current_version}"\n',
                    encoding="utf-8",
                )
                git("add", "-A")
                git("commit", "--allow-empty", "-m", "Unrelated release candidate")
                manual_release_sha = git("rev-parse", "HEAD")
                git("switch", "main")
            elif manual_target == "unavailable":
                manual_release_sha = "a" * 40
            elif manual_target == "malformed":
                manual_release_sha = "not-a-commit"
            elif manual_target == "feature_commit":
                if release_topology != "feature_merge":
                    raise AssertionError(
                        "feature_commit requires the feature_merge topology"
                    )
                manual_release_sha = feature_release_sha
            elif manual_target != "release":
                raise AssertionError(f"unsupported manual target: {manual_target}")

            if event_name == "workflow_dispatch":
                recovery = root / ".github" / "workflows" / "recovery.txt"
                recovery.parent.mkdir(parents=True, exist_ok=True)
                recovery.write_text("reviewed publication recovery\n", encoding="utf-8")
                if runtime_drift:
                    drift = root / "hass_mcp_engineering_beta" / "runtime-drift.txt"
                    drift.write_text("drift\n", encoding="utf-8")
                if post_release_staged_version is not None:
                    declaration = root / ".release" / "next-version"
                    declaration.parent.mkdir(parents=True, exist_ok=True)
                    declaration.write_text(
                        f"{post_release_staged_version}\n", encoding="utf-8"
                    )
                git("add", "-A")
                git("commit", "-m", "Add reviewed publication recovery")

            trigger_sha = git("rev-parse", "HEAD")
            git("remote", "add", "origin", str(root))

            output = root / "github-output"
            summary = root / "github-summary"
            environment = os.environ.copy()
            environment.update(
                {
                    "EVENT_ACTOR": event_actor,
                    "EVENT_BEFORE": before,
                    "EVENT_EXPECTED_VERSION": (
                        event_expected_version
                        if event_expected_version is not None
                        else current_version
                    ),
                    "EVENT_NAME": event_name,
                    "EVENT_REF": event_ref,
                    "EVENT_RELEASE_SHA": manual_release_sha,
                    "EVENT_RECOVERY_BUILD_TIME": recovery_build_time,
                    "EVENT_RECOVERY_RUN_ID": recovery_run_id,
                    "EVENT_RECOVERY_RUN_ATTEMPT": recovery_run_attempt,
                    "EVENT_RECOVERY_SOURCE_DIGEST": recovery_source_digest,
                    "EVENT_TRIGGERING_ACTOR": (
                        event_triggering_actor
                        if event_triggering_actor is not None
                        else event_actor
                    ),
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_STEP_SUMMARY": str(summary),
                    "TRIGGER_SHA": trigger_sha,
                    "HANDOFF_ACTION": "inspect",
                    "HANDOFF_RELEASE_SHA": release_sha,
                    "HANDOFF_BASE_SHA": before,
                }
            )
            detector = str(self.jobs["detect-release"]["steps"][-1]["run"])
            result = subprocess.run(
                [bash, "-c", detector],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
                env=environment,
            )
            if expect_success:
                self.assertEqual(result.returncode, 0, result.stderr)
            else:
                self.assertNotEqual(result.returncode, 0)
            values = (
                assignment_lines(output.read_text(encoding="utf-8"))
                if output.exists()
                else {}
            )
            self.assertEqual(git("tag", "--list"), "")
            return (
                values,
                summary.read_text(encoding="utf-8") if summary.exists() else "",
                result,
                {
                    "before": before,
                    "release_sha": release_sha,
                    "feature_release_sha": feature_release_sha,
                    "requested_release_sha": manual_release_sha,
                    "trigger_sha": trigger_sha,
                },
            )

    def run_prepublication_recheck(
        self,
        *,
        job_name="build",
        step_name="Revalidate publication authority before registry access",
        move_main_after_trigger=False,
        trigger_contains_staged_declaration=False,
        event_triggering_actor="jeter-1",
        github_release_exists=False,
        github_release_probe_error=False,
        git_tag_probe_error=False,
        present_git_tag=False,
        present_registry_tags=(),
        registry_probe_error=False,
    ):
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is required to execute the pre-publication guard")
        # Executes the real step body from the job where it now lives.
        step = named_step(self.jobs[job_name], step_name)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "hass_mcp_engineering_beta" / "config.yaml"
            config.parent.mkdir(parents=True)

            def git(*arguments):
                return subprocess.run(
                    ["git", *arguments],
                    cwd=root,
                    text=True,
                    capture_output=True,
                    check=True,
                ).stdout.strip()

            git("init", "-b", "main")
            git("config", "user.name", "Pre-publication Fixture")
            git("config", "user.email", "prepublication-fixture@example.invalid")
            config.write_text('version: "2.2.0-beta.52"\n', encoding="utf-8")
            git("add", "-A")
            git("commit", "-m", "Establish previous version")

            config.write_text('version: "2.2.0-beta.53"\n', encoding="utf-8")
            git("add", "-A")
            git("commit", "-m", "Merge reviewed Beta 53 release")
            release_sha = git("rev-parse", "HEAD")

            recovery = root / ".github" / "workflows" / "recovery.txt"
            recovery.parent.mkdir(parents=True)
            recovery.write_text("reviewed publication recovery\n", encoding="utf-8")
            if trigger_contains_staged_declaration:
                declaration = root / ".release" / "next-version"
                declaration.parent.mkdir()
                declaration.write_text("2.2.0-beta.54\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-m", "Add reviewed publication recovery")
            trigger_sha = git("rev-parse", "HEAD")

            if move_main_after_trigger:
                later = root / "docs" / "later-main-change.md"
                later.parent.mkdir(exist_ok=True)
                later.write_text("later protected-main change\n", encoding="utf-8")
                git("add", "-A")
                git("commit", "-m", "Advance protected main after preparation")
            current_main_sha = git("rev-parse", "HEAD")

            helper = root / "scripts" / ANCESTOR_GUARD_PATH.name
            helper.parent.mkdir()
            shutil.copy2(ANCESTOR_GUARD_PATH, helper)
            registry_helper = root / "scripts" / TAG_GUARD_PATH.name
            shutil.copy2(TAG_GUARD_PATH, registry_helper)
            registry_log = root / "registry-probes.txt"
            fake_docker = root / "fake-docker"
            fake_docker.write_text(
                """#!/usr/bin/env python3
import os
from pathlib import Path
import sys

args = sys.argv[1:]
if args[:3] != ["buildx", "imagetools", "inspect"] or len(args) != 4:
    raise SystemExit(f"unexpected docker arguments: {args!r}")
image = args[3]
with Path(os.environ["MOCK_REGISTRY_LOG"]).open("a", encoding="utf-8") as stream:
    stream.write(image + "\\n")
if image in set(filter(None, os.environ.get("MOCK_PRESENT_TAGS", "").split(","))):
    print("synthetic existing manifest")
    raise SystemExit(0)
if os.environ.get("MOCK_REGISTRY_PROBE_ERROR") == "true":
    print("synthetic registry transport failure", file=sys.stderr)
    raise SystemExit(2)
print("manifest unknown", file=sys.stderr)
raise SystemExit(1)
""",
                encoding="utf-8",
            )
            fake_docker.chmod(0o755)
            release_tag = "v2.2.0-beta.53"
            if present_git_tag:
                git("tag", release_tag)
            initial_tags = git("tag", "--list")
            git("remote", "add", "origin", str(root))
            git("switch", "--detach", release_sha)

            fake_git = root / "git"
            fake_git.write_text(
                """#!/usr/bin/env python3
import os
import sys

args = sys.argv[1:]
if args[:3] == ["ls-remote", "--exit-code", "--tags"] and os.environ.get("MOCK_GIT_TAG_PROBE_ERROR") == "true":
    print("synthetic Git tag transport failure", file=sys.stderr)
    raise SystemExit(128)
real_git = os.environ["REAL_GIT"]
os.execv(real_git, [real_git, *args])
""",
                encoding="utf-8",
            )
            fake_git.chmod(0o755)
            fake_gh = root / "gh"
            fake_gh.write_text(
                """#!/usr/bin/env python3
import os
import sys

args = sys.argv[1:]
if not args or args[0] != "api":
    raise SystemExit(f"unexpected gh arguments: {args!r}")
if os.environ.get("MOCK_GITHUB_RELEASE_EXISTS") == "true":
    print('{"tag_name":"v2.2.0-beta.53"}')
    raise SystemExit(0)
if os.environ.get("MOCK_GITHUB_RELEASE_PROBE_ERROR") == "true":
    print("synthetic GitHub Release transport failure", file=sys.stderr)
    raise SystemExit(2)
print("gh: Not Found (HTTP 404)", file=sys.stderr)
raise SystemExit(1)
""",
                encoding="utf-8",
            )
            fake_gh.chmod(0o755)

            result = subprocess.run(
                [bash, "-c", str(step["run"])],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
                env={
                    **os.environ,
                    "DETECTED_EXPECTED_VERSION": "2.2.0-beta.53",
                    "DETECTED_RELEASE_MODE": "manual_recovery",
                    "DETECTED_RELEASE_SHA": release_sha,
                    "EVENT_ACTOR": "jeter-1",
                    "EVENT_REF": "refs/heads/main",
                    "EVENT_TRIGGERING_ACTOR": event_triggering_actor,
                    "GH_TOKEN": "synthetic-github-token",
                    "GITHUB_REPOSITORY": "jeter-1/hass-mcp-admin",
                    "IMAGE_REPOSITORY": IMAGE,
                    "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                    "PREPARED_RELEASE_SHA": release_sha,
                    "PREPARED_RELEASE_TAG": release_tag,
                    "PREPARED_VERSION": "2.2.0-beta.53",
                    "REAL_GIT": shutil.which("git") or "git",
                    "RUNNER_TEMP": str(root),
                    "TRIGGER_SHA": trigger_sha,
                    "DOCKER_CLI": str(fake_docker),
                    "MOCK_GITHUB_RELEASE_EXISTS": str(
                        github_release_exists
                    ).lower(),
                    "MOCK_GITHUB_RELEASE_PROBE_ERROR": str(
                        github_release_probe_error
                    ).lower(),
                    "MOCK_GIT_TAG_PROBE_ERROR": str(
                        git_tag_probe_error
                    ).lower(),
                    "MOCK_PRESENT_TAGS": ",".join(present_registry_tags),
                    "MOCK_REGISTRY_PROBE_ERROR": str(
                        registry_probe_error
                    ).lower(),
                    "MOCK_REGISTRY_LOG": str(registry_log),
                },
            )
            self.assertEqual(git("tag", "--list"), initial_tags)
            return result, {
                "release_sha": release_sha,
                "trigger_sha": trigger_sha,
                "current_main_sha": current_main_sha,
                "registry_probes": (
                    registry_log.read_text(encoding="utf-8").splitlines()
                    if registry_log.exists()
                    else []
                ),
            }

    def run_annotated_tag_finalization(
        self,
        *,
        manual_recovery=False,
        main_sha=None,
        trigger_sha=None,
        main_is_descendant=True,
        main_first_parent=True,
        engineering_drift=False,
        main_has_staged_declaration=False,
        main_version=CURRENT_REPOSITORY_VERSION,
    ):
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is required to execute annotated-tag finalization")
        release_sha = "d" * 40
        release_tag = f"v{CURRENT_REPOSITORY_VERSION}"
        step = named_step(
            self.promote,
            "Finalize release commit and annotated tag",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_git = root / "git"
            fake_git.write_text(
                """#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
# The tag push carries step-scoped `-c` credential-helper overrides; parse
# them only for the push so every other invocation stays exact.
config_overrides = []
while args[:1] == ["-c"] and len(args) >= 2:
    config_overrides.append(args[1])
    args = args[2:]
if config_overrides and args[:2] != ["push", "origin"]:
    raise SystemExit(f"unexpected git config override: {config_overrides!r}")
if args == ["rev-parse", "HEAD"]:
    print(os.environ["RELEASE_SHA"])
elif args == ["rev-parse", "refs/remotes/origin/main"]:
    print(os.environ["MOCK_MAIN_SHA"])
elif args[:2] == ["rev-parse", f"{os.environ['RELEASE_TAG']}^{{commit}}"]:
    print(os.environ["RELEASE_SHA"])
elif args[:2] == ["config", "user.name"] or args[:2] == ["config", "user.email"]:
    pass
elif args[:3] == ["config", "--get", "user.name"]:
    print("github-actions[bot]")
elif args[:3] == ["config", "--get", "user.email"]:
    print("41898282+github-actions[bot]@users.noreply.github.com")
elif args[:2] == ["tag", "-a"]:
    pass
elif args == ["fetch", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main"]:
    pass
elif args[:2] == ["cat-file", "-e"]:
    if args[2].endswith(":.release/next-version"):
        raise SystemExit(
            0 if os.environ["MOCK_MAIN_HAS_STAGED_DECLARATION"] == "true" else 1
        )
elif args[:2] == ["merge-base", "--is-ancestor"]:
    raise SystemExit(0 if os.environ["MOCK_MAIN_IS_DESCENDANT"] == "true" else 1)
elif args[:2] == ["rev-list", "--first-parent"]:
    if os.environ["MOCK_MAIN_FIRST_PARENT"] == "true":
        print(os.environ["RELEASE_SHA"])
elif args[:2] == ["diff", "--quiet"]:
    raise SystemExit(1 if os.environ["MOCK_ENGINEERING_DRIFT"] == "true" else 0)
elif args[0] == "show" and args[1].endswith(":hass_mcp_engineering_beta/config.yaml"):
    print(f'version: "{os.environ["MOCK_MAIN_VERSION"]}"')
elif args[:3] == ["ls-remote", "--exit-code", "--tags"]:
    raise SystemExit(2)
elif args[:2] == ["ls-remote", "origin"] and args[2].endswith("^{}"):
    print(os.environ["RELEASE_SHA"], args[2])
elif args[:2] == ["push", "origin"]:
    with Path(os.environ["MOCK_GIT_WRITE_LOG"]).open("a", encoding="utf-8") as stream:
        stream.write("push " + " ".join(args[2:]) + "\\n")
    with Path(os.environ["MOCK_GIT_PUSH_CONFIG_LOG"]).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(config_overrides) + "\\n")
else:
    raise SystemExit(f"unexpected git arguments: {args!r}")
""",
                encoding="utf-8",
            )
            fake_git.chmod(0o755)
            helper = root / "scripts" / ANCESTOR_GUARD_PATH.name
            helper.parent.mkdir()
            shutil.copy2(ANCESTOR_GUARD_PATH, helper)
            output = root / "github-output"
            write_log = root / "git-writes.txt"
            push_config_log = root / "git-push-config.jsonl"
            current_main_sha = main_sha or release_sha
            environment = os.environ.copy()
            environment.update(
                {
                    "PATH": f"{root}{os.pathsep}{environment['PATH']}",
                    "GITHUB_OUTPUT": str(output),
                    "RUNNER_TEMP": str(root),
                    "DETECTED_EXPECTED_VERSION": CURRENT_REPOSITORY_VERSION,
                    "DETECTED_RELEASE_MODE": (
                        "manual_recovery" if manual_recovery else "protected_main_push"
                    ),
                    "DETECTED_RELEASE_SHA": release_sha,
                    "EVENT_ACTOR": "jeter-1",
                    "EVENT_REF": "refs/heads/main",
                    "EVENT_TRIGGERING_ACTOR": "jeter-1",
                    "TRIGGER_SHA": trigger_sha or current_main_sha,
                    "RELEASE_SHA": release_sha,
                    "RELEASE_TAG": release_tag,
                    "VERSION": CURRENT_REPOSITORY_VERSION,
                    "BUILD_TIME": "2026-08-06T00:00:00Z",
                    "IMAGE_DIGEST": f"sha256:{'e' * 64}",
                    "MOCK_MAIN_SHA": current_main_sha,
                    "MOCK_MAIN_IS_DESCENDANT": str(main_is_descendant).lower(),
                    "MOCK_MAIN_FIRST_PARENT": str(main_first_parent).lower(),
                    "MOCK_ENGINEERING_DRIFT": str(engineering_drift).lower(),
                    "MOCK_MAIN_HAS_STAGED_DECLARATION": str(
                        main_has_staged_declaration
                    ).lower(),
                    "MOCK_MAIN_VERSION": main_version,
                    "MOCK_GIT_WRITE_LOG": str(write_log),
                    "MOCK_GIT_PUSH_CONFIG_LOG": str(push_config_log),
                }
            )
            result = subprocess.run(
                [bash, "-c", str(step["run"])],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
                env=environment,
            )
            return {
                "result": result,
                "outputs": (
                    assignment_lines(output.read_text(encoding="utf-8"))
                    if output.exists()
                    else {}
                ),
                "writes": (
                    write_log.read_text(encoding="utf-8").splitlines()
                    if write_log.exists()
                    else []
                ),
                "push_config": (
                    [
                        json.loads(line)
                        for line in push_config_log.read_text(
                            encoding="utf-8"
                        ).splitlines()
                    ]
                    if push_config_log.exists()
                    else []
                ),
                "release_tag": release_tag,
            }

    def run_github_release_finalization(
        self,
        *,
        existing_release=False,
        main_sha=None,
        main_is_descendant=True,
        tag_sha=None,
        manual_recovery=False,
        trigger_sha=None,
        main_first_parent=True,
        engineering_drift=False,
        main_has_staged_declaration=False,
        main_version=CURRENT_REPOSITORY_VERSION,
        event_actor="jeter-1",
        event_triggering_actor="jeter-1",
        event_ref="refs/heads/main",
    ):
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is required to execute release finalization")
        release_sha = "d" * 40
        release_tag = f"v{CURRENT_REPOSITORY_VERSION}"
        step = named_step(
            self.promote,
            "Create and verify GitHub Release",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            notes = root / "docs" / "V2_2_0_BETA22_RELEASE_NOTES.md"
            notes.parent.mkdir()
            notes.write_text(
                f"# {CURRENT_REPOSITORY_VERSION} release notes\n\n"
                "Synthetic offline release fixture.\n",
                encoding="utf-8",
            )
            fake_git = root / "git"
            fake_git.write_text(
                """#!/usr/bin/env python3
import os
import sys

args = sys.argv[1:]
if args == ["fetch", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main"]:
    pass
elif args == ["rev-parse", "refs/remotes/origin/main"]:
    print(os.environ["MOCK_MAIN_SHA"])
elif args[:2] == ["cat-file", "-e"]:
    if args[2].endswith(":.release/next-version"):
        raise SystemExit(
            0 if os.environ["MOCK_MAIN_HAS_STAGED_DECLARATION"] == "true" else 1
        )
elif args[:2] == ["merge-base", "--is-ancestor"]:
    raise SystemExit(0 if os.environ["MOCK_MAIN_IS_DESCENDANT"] == "true" else 1)
elif args[:2] == ["rev-list", "--first-parent"]:
    if os.environ["MOCK_MAIN_FIRST_PARENT"] == "true":
        print(os.environ["RELEASE_SHA"])
elif args[:2] == ["diff", "--quiet"]:
    raise SystemExit(1 if os.environ["MOCK_ENGINEERING_DRIFT"] == "true" else 0)
elif args[0] == "show" and args[1].endswith(":hass_mcp_engineering_beta/config.yaml"):
    print(f'version: "{os.environ["MOCK_MAIN_VERSION"]}"')
elif args[:2] == ["ls-remote", "origin"] and args[2].startswith("refs/tags/"):
    print(os.environ["MOCK_TAG_SHA"], args[2])
else:
    raise SystemExit(f"unexpected git arguments: {args!r}")
""",
                encoding="utf-8",
            )
            fake_git.chmod(0o755)
            helper = root / "scripts" / ANCESTOR_GUARD_PATH.name
            helper.parent.mkdir()
            shutil.copy2(ANCESTOR_GUARD_PATH, helper)
            # HAMCP-204: the step runs the workflow-authority release script
            # that the promote materialization step writes here.
            policy = root / "publication-policy"
            policy.mkdir()
            shutil.copy2(
                ROOT / "scripts" / "publication_github_release.py",
                policy / "publication_github_release.py",
            )
            (root / "python3").symlink_to(sys.executable)
            fake_gh = root / "gh"
            fake_gh.write_text(
                """#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
state = Path(os.environ["MOCK_RELEASE_STATE"])
if args and args[0] == "api":
    if state.exists():
        print(state.read_text(encoding="utf-8"))
        raise SystemExit(0)
    if os.environ.get("MOCK_EXISTING_RELEASE") == "true":
        print(json.dumps({"tag_name": os.environ["RELEASE_TAG"]}))
        raise SystemExit(0)
    print("gh: Not Found (HTTP 404)", file=sys.stderr)
    raise SystemExit(1)
if args[:2] == ["release", "create"]:
    if "--verify-tag" not in args:
        raise SystemExit("missing --verify-tag")
    def option(name):
        return args[args.index(name) + 1]
    tag = args[2]
    title = option("--title")
    body = Path(option("--notes-file")).read_text(encoding="utf-8")
    url = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/releases/tag/{tag}"
    payload = {
        "id": 220022,
        "tag_name": tag,
        "name": title,
        "html_url": url,
        "body": body,
        "draft": False,
        "prerelease": "--prerelease" in args,
        "published_at": "2026-08-06T00:00:00Z",
        "target_commitish": option("--target"),
    }
    state.write_text(json.dumps(payload), encoding="utf-8")
    print(url)
    raise SystemExit(0)
raise SystemExit(f"unexpected gh arguments: {args!r}")
""",
                encoding="utf-8",
            )
            fake_gh.chmod(0o755)
            output = root / "github-output"
            state = root / "release-state.json"
            environment = os.environ.copy()
            environment.update(
                {
                    "PATH": f"{root}{os.pathsep}{environment['PATH']}",
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_REPOSITORY": "jeter-1/hass-mcp-admin",
                    "GH_TOKEN": "synthetic-release-token",
                    "RUNNER_TEMP": str(root),
                    "RELEASE_SHA": release_sha,
                    "RELEASE_TAG": release_tag,
                    "RELEASE_NOTES_PATH": str(notes),
                    "SOURCE_MAIN_SHA": release_sha,
                    "VERSION": CURRENT_REPOSITORY_VERSION,
                    "BUILD_TIME": "2026-08-06T00:00:00Z",
                    "IMAGE_DIGEST": f"sha256:{'e' * 64}",
                    # HAMCP-204: architectures now arrive through step env
                    # from verify-release instead of inline expressions.
                    "BUILD_PLATFORMS": "linux/amd64,linux/arm64",
                    "MOCK_RELEASE_STATE": str(state),
                    "MOCK_EXISTING_RELEASE": str(existing_release).lower(),
                    "MOCK_MAIN_SHA": main_sha or release_sha,
                    "MOCK_MAIN_IS_DESCENDANT": str(main_is_descendant).lower(),
                    "MOCK_MAIN_FIRST_PARENT": str(main_first_parent).lower(),
                    "MOCK_ENGINEERING_DRIFT": str(engineering_drift).lower(),
                    "MOCK_MAIN_HAS_STAGED_DECLARATION": str(
                        main_has_staged_declaration
                    ).lower(),
                    "MOCK_MAIN_VERSION": main_version,
                    "MOCK_TAG_SHA": tag_sha or release_sha,
                    "DETECTED_EXPECTED_VERSION": CURRENT_REPOSITORY_VERSION,
                    "DETECTED_RELEASE_MODE": (
                        "manual_recovery" if manual_recovery else "protected_main_push"
                    ),
                    "DETECTED_RELEASE_SHA": release_sha,
                    "EVENT_ACTOR": event_actor,
                    "EVENT_REF": event_ref,
                    "EVENT_TRIGGERING_ACTOR": event_triggering_actor,
                    "TRIGGER_SHA": trigger_sha or main_sha or release_sha,
                }
            )
            result = subprocess.run(
                [bash, "-c", str(step["run"])],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
                env=environment,
            )
            return {
                "result": result,
                "outputs": (
                    assignment_lines(output.read_text(encoding="utf-8"))
                    if output.exists()
                    else {}
                ),
                "release": (
                    json.loads(state.read_text(encoding="utf-8"))
                    if state.exists()
                    else None
                ),
            }

    def test_release_detector_routes_only_final_reviewed_version_state(self):
        publish_values, publish_summary, _, identities = self.run_release_detector(
            subject="Merge reviewed release pull request",
            current_version="2.0.0-rc2-dev16",
            previous_version="2.0.0-rc2-dev15",
        )
        self.assertEqual(
            publish_values,
            {
                "release_action": "publish",
                "release_sha": identities["release_sha"],
                "validation_base": identities["before"],
                "expected_version": "2.0.0-rc2-dev16",
                "release_mode": "protected_main_push",
                "source_mode": "build",
                "recovery_run_id": "",
                "recovery_run_attempt": "",
                "recovery_source_digest": "",
                "recovery_build_time": "",
            },
        )
        self.assertIn("eligible for protected_main_push publication", publish_summary)

        none_values, none_summary, _, _ = self.run_release_detector(
            subject="Ordinary source correction",
            current_version="2.0.0-rc2-dev16",
            previous_version="2.0.0-rc2-dev16",
        )
        self.assertEqual(none_values, {"release_action": "none"})
        self.assertIn("No reviewed Engineering version transition", none_summary)

    def test_verified_handoff_publishes_release_and_ordinary_merge_is_no_op(self):
        values, _summary, _result, identities = self.run_release_detector(
            subject="Reviewed release", event_name="workflow_run", release_topology="feature_merge")
        self.assertEqual(values["release_action"], "publish")
        self.assertEqual(values["release_mode"], "protected_merge_handoff")
        self.assertEqual(values["release_sha"], identities["release_sha"])
        values, _summary, _result, _identities = self.run_release_detector(
            subject="Ordinary change", event_name="workflow_run",
            previous_version=CURRENT_REPOSITORY_VERSION)
        self.assertEqual(values, {"release_action": "none"})

    def test_release_detector_rejects_unmaterialized_or_legacy_markers(self):
        cases = (
            {
                "subject": "Merge unmaterialized declaration",
                "previous_version": "2.0.0-rc2-dev15",
                "current_version": "2.0.0-rc2-dev15",
                "current_staged_version": "2.0.0-rc2-dev16",
            },
            {
                "subject": "Consume a legacy staged declaration",
                "current_version": "2.0.0-rc2-dev16",
                "previous_version": "2.0.0-rc2-dev15",
                "previous_staged_version": "2.0.0-rc2-dev16",
            },
        )
        for values in cases:
            with self.subTest(subject=values["subject"]):
                output, _summary, result = self.run_release_detector(
                    expect_success=False,
                    **values,
                )[:3]
                self.assertEqual(output, {})
                self.assertIn("::error::", result.stdout)

    def test_manual_recovery_selects_exact_unchanged_release_commit(self):
        values, summary, _result, identities = self.run_release_detector(
            subject="Merge reviewed release pull request",
            current_version="2.2.0-beta.53",
            previous_version="2.2.0-beta.52",
            event_name="workflow_dispatch",
        )
        self.assertNotEqual(identities["release_sha"], identities["trigger_sha"])
        self.assertEqual(
            values,
            {
                "release_action": "publish",
                "release_sha": identities["release_sha"],
                "validation_base": identities["before"],
                "expected_version": "2.2.0-beta.53",
                "release_mode": "manual_recovery",
                "source_mode": "build",
                "recovery_run_id": "",
                "recovery_run_attempt": "",
                "recovery_source_digest": "",
                "recovery_build_time": "",
            },
        )
        self.assertIn("eligible for manual_recovery publication", summary)

    def test_manual_recovery_accepts_only_complete_bounded_digest_authority(self):
        digest = f"sha256:{'2' * 64}"
        values, summary, _result, identities = self.run_release_detector(
            subject="Merge reviewed release pull request",
            current_version="2.2.0-beta.53",
            previous_version="2.2.0-beta.52",
            event_name="workflow_dispatch",
            recovery_run_id="33379623142",
            recovery_source_digest=digest,
            recovery_build_time="2026-08-31T10:10:06Z",
        )
        self.assertEqual(values["release_sha"], identities["release_sha"])
        self.assertEqual(values["source_mode"], "resume_digest")
        self.assertEqual(values["recovery_run_id"], "33379623142")
        self.assertEqual(values["recovery_source_digest"], digest)
        self.assertEqual(
            values["recovery_build_time"], "2026-08-31T10:10:06Z"
        )
        self.assertIn("using resume_digest", summary)

        invalid_cases = (
            {"recovery_run_id": "33379623142"},
            {
                "recovery_run_id": "0",
                "recovery_source_digest": digest,
                "recovery_build_time": "2026-08-31T10:10:06Z",
            },
            {
                "recovery_run_id": "33379623142",
                "recovery_source_digest": "sha256:not-a-digest",
                "recovery_build_time": "2026-08-31T10:10:06Z",
            },
            {
                "recovery_run_id": "33379623142",
                "recovery_source_digest": digest,
                "recovery_build_time": "2026-08-31 10:10:06",
            },
        )
        for delta in invalid_cases:
            with self.subTest(delta=delta):
                rejected, _summary, result, _identities = self.run_release_detector(
                    subject="Reject invalid digest recovery",
                    current_version="2.2.0-beta.53",
                    previous_version="2.2.0-beta.52",
                    event_name="workflow_dispatch",
                    expect_success=False,
                    **delta,
                )
                self.assertEqual(rejected, {})
                self.assertIn("::error::", result.stdout)

    def test_digest_recovery_can_select_original_failed_attempt_after_rerun(self):
        fields = {"recovery_run_id": "123", "recovery_source_digest": "sha256:" + "a" * 64,
                  "recovery_build_time": "2026-09-20T00:00:00Z"}
        values, _summary, _result, _identities = self.run_release_detector(
            subject="Reviewed release", event_name="workflow_dispatch", recovery_run_attempt="1", **fields)
        self.assertEqual(values["recovery_run_attempt"], "1")
        for attempt, complete in (("0", True), ("101", True), ("1/other", True), ("1", False)):
            with self.subTest(attempt=attempt, complete=complete):
                self.run_release_detector(subject="Reviewed release", event_name="workflow_dispatch",
                                          recovery_run_attempt=attempt, expect_success=False,
                                          **(fields if complete else {}))

    def test_manual_recovery_requires_protected_main_first_parent_commit(self):
        values, _summary, _result, identities = self.run_release_detector(
            subject="Materialize reviewed release on feature branch",
            current_version="2.2.0-beta.53",
            previous_version="2.2.0-beta.52",
            event_name="workflow_dispatch",
            release_topology="feature_merge",
        )
        self.assertEqual(values["release_sha"], identities["release_sha"])
        self.assertNotEqual(
            identities["release_sha"], identities["feature_release_sha"]
        )

        rejected, _summary, result, rejected_identities = self.run_release_detector(
            subject="Materialize reviewed release on feature branch",
            current_version="2.2.0-beta.53",
            previous_version="2.2.0-beta.52",
            event_name="workflow_dispatch",
            release_topology="feature_merge",
            manual_target="feature_commit",
            expect_success=False,
        )
        self.assertEqual(rejected, {})
        self.assertEqual(
            rejected_identities["requested_release_sha"],
            rejected_identities["feature_release_sha"],
        )
        self.assertIn("not on protected main's first-parent history", result.stdout)

    def test_manual_recovery_rejects_declaration_added_after_release(self):
        values, _summary, result, _identities = self.run_release_detector(
            subject="Merge reviewed release pull request",
            current_version="2.2.0-beta.53",
            previous_version="2.2.0-beta.52",
            event_name="workflow_dispatch",
            post_release_staged_version="2.2.0-beta.54",
            expect_success=False,
        )
        self.assertEqual(values, {})
        self.assertIn(
            "Current protected main contains an unmaterialized release declaration",
            result.stdout,
        )

    def test_manual_recovery_rejects_missing_authority_or_drift(self):
        cases = (
            {"event_actor": "someone-else"},
            {"event_triggering_actor": "someone-else"},
            {"event_ref": "refs/heads/feature"},
            {"manual_target": "malformed"},
            {"manual_target": "unavailable"},
            {"manual_target": "nonancestor"},
            {"event_expected_version": "2.2.0-beta.54"},
            {"event_expected_version": "not/version"},
            {"runtime_drift": True},
            {"previous_version": "2.2.0-beta.53"},
            {"current_staged_version": "2.2.0-beta.54"},
            {"post_release_staged_version": "2.2.0-beta.54"},
        )
        for delta in cases:
            with self.subTest(**delta):
                case = dict(delta)
                values, _summary, result, _identities = self.run_release_detector(
                    subject="Synthetic manual recovery case",
                    current_version="2.2.0-beta.53",
                    previous_version=case.pop(
                        "previous_version", "2.2.0-beta.52"
                    ),
                    current_staged_version=case.pop(
                        "current_staged_version", None
                    ),
                    post_release_staged_version=case.pop(
                        "post_release_staged_version", None
                    ),
                    event_name="workflow_dispatch",
                    expect_success=False,
                    **case,
                )
                self.assertEqual(values, {})
                self.assertIn("::error::", result.stdout)

    def test_promote_checks_out_only_the_detected_release_commit(self):
        # HAMCP-204: each job of the split chain checks out only the detected
        # release commit, persists no credential, and uses no Python cache.
        for name in PUBLICATION_CHAIN:
            with self.subTest(job=name):
                checkout = action_steps(self.jobs[name], "actions/checkout")
                self.assertEqual(len(checkout), 1)
                self.assertEqual(
                    checkout[0]["with"]["ref"],
                    "${{ needs.detect-release.outputs.release_sha }}",
                )
                self.assertIs(checkout[0]["with"]["persist-credentials"], False)
                setup = action_steps(self.jobs[name], "actions/setup-python")
                self.assertEqual(len(setup), 1)
                self.assertNotIn("cache", setup[0]["with"])
        self.assertEqual(action_steps(self.summary, "actions/checkout"), [])
        prepare = named_step(
            self.verify_release,
            "Validate protected release commit",
        )
        self.assertEqual(
            prepare["env"]["DETECTED_RELEASE_SHA"],
            "${{ needs.detect-release.outputs.release_sha }}",
        )
        script = str(prepare["run"])
        self.assertIn('source_main_sha" != "$DETECTED_RELEASE_SHA', script)
        self.assertIn('DETECTED_RELEASE_MODE" == "manual_recovery', script)
        self.assertIn("git diff --quiet", script)

    def test_manual_recovery_rechecks_request_and_rerun_actor(self):
        detector = self.jobs["detect-release"]["steps"][-1]
        prepare = named_step(
            self.verify_release,
            "Validate protected release commit",
        )
        claim_recheck = named_step(
            self.claim,
            "Revalidate publication authority before claiming the attempt",
        )
        recheck = named_step(
            self.build,
            "Revalidate publication authority before registry access",
        )
        final_image_recheck = named_step(
            self.promote,
            "Revalidate publication authority before final image tags",
        )
        finalize = named_step(
            self.promote,
            "Finalize release commit and annotated tag",
        )
        release = named_step(
            self.promote,
            "Create and verify GitHub Release",
        )
        for step in (
            detector,
            prepare,
            claim_recheck,
            recheck,
            final_image_recheck,
            finalize,
            release,
        ):
            with self.subTest(step=step.get("name", "detect")):
                self.assertEqual(
                    step["env"]["EVENT_TRIGGERING_ACTOR"],
                    "${{ github.triggering_actor }}",
                )
                self.assertIn(
                    'EVENT_TRIGGERING_ACTOR" != "jeter-1',
                    str(step["run"]),
                )

        rejected, _summary, result, _identities = self.run_release_detector(
            subject="Synthetic non-owner rerun",
            current_version="2.2.0-beta.53",
            previous_version="2.2.0-beta.52",
            event_name="workflow_dispatch",
            event_actor="jeter-1",
            event_triggering_actor="repository-writer",
            expect_success=False,
        )
        self.assertEqual(rejected, {})
        self.assertIn("request or rerun", result.stdout)

    def test_github_release_finalization_succeeds_with_exact_identity(self):
        outcome = self.run_github_release_finalization()
        result = outcome["result"]
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            outcome["outputs"],
            {
                "github_release_created": "true",
                "github_release_verified": "true",
                "release_complete": "true",
                "release_url": (
                    "https://github.com/jeter-1/hass-mcp-admin/releases/tag/"
                    f"v{CURRENT_REPOSITORY_VERSION}"
                ),
            },
        )
        release = outcome["release"]
        self.assertEqual(release["target_commitish"], "d" * 40)
        version = AwesomeVersion(CURRENT_REPOSITORY_VERSION)
        self.assertEqual(
            release["prerelease"],
            version.beta or version.release_candidate or version.dev,
        )
        self.assertIn("Immutable publication identity", release["body"])
        self.assertIn(f"sha256:{'e' * 64}", release["body"])
        self.assertIn(
            "- Architectures: `linux/amd64,linux/arm64`", release["body"]
        )
        step = named_step(self.promote, "Create and verify GitHub Release")
        self.assertEqual(
            step["env"]["BUILD_PLATFORMS"],
            "${{ needs.verify-release.outputs.build_platforms }}",
        )

    def test_github_release_finalization_fails_closed_on_drift(self):
        cases = (
            {"existing_release": True},
            {"main_sha": "a" * 40, "main_is_descendant": False},
            {"tag_sha": "b" * 40},
        )
        for values in cases:
            with self.subTest(**values):
                outcome = self.run_github_release_finalization(**values)
                self.assertNotEqual(outcome["result"].returncode, 0)
                self.assertEqual(outcome["outputs"], {})

    def test_manual_recovery_main_drift_after_image_tags_blocks_metadata_writes(self):
        trigger_sha = "c" * 40
        moved_main_sha = "a" * 40

        tag_outcome = self.run_annotated_tag_finalization(
            manual_recovery=True,
            trigger_sha=trigger_sha,
            main_sha=moved_main_sha,
        )
        self.assertNotEqual(tag_outcome["result"].returncode, 0)
        self.assertIn(
            "Protected main moved before the annotated-tag write",
            tag_outcome["result"].stdout,
        )
        self.assertEqual(tag_outcome["writes"], [])
        self.assertEqual(tag_outcome["outputs"], {})

        release_outcome = self.run_github_release_finalization(
            manual_recovery=True,
            trigger_sha=trigger_sha,
            main_sha=moved_main_sha,
        )
        self.assertNotEqual(release_outcome["result"].returncode, 0)
        self.assertIn(
            "Protected main moved before the GitHub Release write",
            release_outcome["result"].stdout,
        )
        self.assertIsNone(release_outcome["release"])
        self.assertEqual(release_outcome["outputs"], {})

        # HAMCP-204: image-tag verification and both metadata writes stay
        # together, in order, inside the promote job.
        names = step_names(self.promote)
        image_verify_index = names.index("Verify immutable release tags anonymously")
        tag_index = names.index("Finalize release commit and annotated tag")
        release_index = names.index("Create and verify GitHub Release")
        self.assertLess(image_verify_index, tag_index)
        self.assertLess(tag_index, release_index)

    def test_manual_recovery_current_authority_allows_metadata_writes(self):
        current_main_sha = "a" * 40
        tag_outcome = self.run_annotated_tag_finalization(
            manual_recovery=True,
            trigger_sha=current_main_sha,
            main_sha=current_main_sha,
        )
        self.assertEqual(
            tag_outcome["result"].returncode,
            0,
            tag_outcome["result"].stderr,
        )
        self.assertEqual(len(tag_outcome["writes"]), 1)
        release_tag = tag_outcome["release_tag"]
        self.assertEqual(
            tag_outcome["writes"],
            [f"push refs/tags/{release_tag}:refs/tags/{release_tag}"],
        )
        # HAMCP-204: the only tag push resets inherited helpers and uses the
        # step-scoped gh credential helper; the checkout persists nothing.
        self.assertEqual(
            tag_outcome["push_config"],
            [["credential.helper=", "credential.helper=!gh auth git-credential"]],
        )
        finalize = named_step(
            self.promote, "Finalize release commit and annotated tag"
        )
        self.assertIn(
            "git -c credential.helper= -c 'credential.helper=!gh auth git-credential' \\\n"
            '  push origin "refs/tags/${RELEASE_TAG}:refs/tags/${RELEASE_TAG}"',
            finalize["run"],
        )
        self.assertEqual(
            finalize["env"]["GH_TOKEN"], "${{ github.token }}"
        )
        promote_checkout = action_steps(self.promote, "actions/checkout")
        self.assertEqual(len(promote_checkout), 1)
        self.assertIs(promote_checkout[0]["with"]["persist-credentials"], False)
        self.assertEqual(
            tag_outcome["outputs"],
            {"tag_created": "true", "tag_verified": "true"},
        )

        release_outcome = self.run_github_release_finalization(
            manual_recovery=True,
            trigger_sha=current_main_sha,
            main_sha=current_main_sha,
        )
        self.assertEqual(
            release_outcome["result"].returncode,
            0,
            release_outcome["result"].stderr,
        )
        self.assertIsNotNone(release_outcome["release"])
        self.assertEqual(release_outcome["outputs"]["release_complete"], "true")

    def test_publication_has_no_second_pull_request_or_branch_write(self):
        detect = str(self.jobs["detect-release"]["steps"][-1]["run"])
        scripts = "\n".join(
            script for job in self.jobs.values() for script in run_steps(job)
        )
        self.assertNotIn("release_action=prepare", detect)
        self.assertNotIn("docker", detect)
        self.assertNotIn("git tag", detect)
        self.assertNotIn("git push", detect)
        self.assertNotIn("gh pr create", scripts)
        self.assertNotIn("git switch -c", scripts)
        self.assertNotIn("HEAD:refs/heads/main", scripts)

    def test_only_publication_has_write_permissions(self):
        writers = {
            name: job.get("permissions", {})
            for name, job in self.jobs.items()
            if "write" in (job.get("permissions") or {}).values()
        }
        # HAMCP-204: the former single writer is split by least privilege.
        self.assertEqual(
            writers,
            {
                "claim": {"contents": "write"},
                "build": {"contents": "read", "packages": "write"},
                "promote": {
                    "contents": "write",
                    "packages": "write",
                },
            },
        )
        self.assertEqual(
            self.jobs["verify-release"]["permissions"], {"contents": "read"}
        )
        self.assertEqual(
            self.jobs["verify-image"]["permissions"], {"contents": "read"}
        )
        self.assertEqual(self.jobs["summary"]["permissions"], {})
        self.assertEqual(
            self.jobs["detect-release"]["permissions"],
            {"contents": "read", "actions": "read", "pull-requests": "read"},
        )
        self.assertEqual(
            self.jobs["recovery-source"]["permissions"],
            {"actions": "read", "contents": "read"},
        )

    def test_recovery_run_lookup_is_isolated_from_publication_authority(self):
        recovery = self.jobs["recovery-source"]
        self.assertEqual(recovery["needs"], ["detect-release"])
        self.assertEqual(
            recovery["if"],
            "needs.detect-release.outputs.release_action == 'publish'",
        )
        checkout = action_steps(recovery, "actions/checkout")
        self.assertEqual(len(checkout), 1)
        self.assertEqual(
            checkout[0]["if"],
            "needs.detect-release.outputs.source_mode == 'resume_digest'",
        )
        self.assertIs(checkout[0]["with"]["persist-credentials"], False)
        recovery_script = "\n".join(run_steps(recovery))
        self.assertIn("/actions/runs/${RECOVERY_RUN_ID}", recovery_script)
        self.assertIn("verify-recovery-run", recovery_script)
        for forbidden in (
            "docker",
            "git push",
            "gh release create",
            "packages: write",
        ):
            self.assertNotIn(forbidden, recovery_script)
        # HAMCP-204: every job of the split publication chain stays isolated
        # from recovery run lookup, not only the final promote job.
        for name in PUBLICATION_CHAIN + ("summary",):
            with self.subTest(job=name):
                publication_script = "\n".join(run_steps(self.jobs[name]))
                self.assertNotIn("/actions/runs/", publication_script)
                self.assertNotIn("verify-recovery-run", publication_script)

    def test_pull_request_ci_cannot_authenticate_or_push(self):
        events = workflow_events(self.ci)
        self.assertIn("pull_request", events)
        self.assertNotIn("packages", self.ci.get("permissions", {}))
        actions = [
            str(step.get("uses", ""))
            for job in self.ci["jobs"].values()
            for step in job.get("steps", [])
        ]
        self.assertFalse(any(value.startswith("docker/login-action") for value in actions))
        scripts = "\n".join(
            script
            for job in self.ci["jobs"].values()
            for script in run_steps(job)
        )
        self.assertNotIn("docker login", scripts)
        self.assertNotIn("--push", scripts)
        self.assertNotIn("git push", scripts)
        self.assertNotIn("gh release create", scripts)

    def test_protected_release_commit_is_validated_before_registry_login(self):
        # HAMCP-204: the former single-job adjacency chain is now (a) exact
        # step order inside each job of the split chain and (b) job order
        # through `needs`, so no later job can start before its predecessor.
        for index, name in enumerate(PUBLICATION_CHAIN[1:], start=1):
            with self.subTest(job=name):
                self.assertIn(PUBLICATION_CHAIN[index - 1], self.jobs[name]["needs"])

        # verify-release validates the protected commit, then resolves the
        # exact architectures; it holds no registry credential at all.
        release_names = step_names(self.verify_release)
        prepare_index = release_names.index("Validate protected release commit")
        self.assertEqual(
            release_names[prepare_index + 1], "Resolve exact release architectures"
        )
        self.assertEqual(prepare_index + 2, len(release_names))
        self.assertEqual(action_steps(self.verify_release, "docker/login-action"), [])

        # claim: the recheck immediately precedes the create-only claim, and
        # the claim is the job's last step.
        claim_names = step_names(self.claim)
        claim_recheck_index = claim_names.index(
            "Revalidate publication authority before claiming the attempt"
        )
        self.assertEqual(
            claim_names[claim_recheck_index + 1],
            "Consume create-only publication attempt authority",
        )
        self.assertEqual(claim_recheck_index + 2, len(claim_names))
        self.assertEqual(action_steps(self.claim, "docker/login-action"), [])

        # build: recheck -> claim binding -> GHCR login -> build is exact,
        # and the build is the job's last step.
        build_names = step_names(self.build)
        qemu_index = build_names.index("Set up QEMU")
        recheck_index = build_names.index(
            "Revalidate publication authority before registry access"
        )
        login_index = build_names.index("Log in to GHCR")
        build_index = build_names.index(
            "Build release commit without a temporary tag"
        )
        self.assertLess(qemu_index, recheck_index)
        self.assertEqual(
            build_names[recheck_index + 1],
            "Bind the image build to this attempt's publication claim",
        )
        self.assertEqual(self.build["steps"][recheck_index + 1]["id"], "claim_binding")
        self.assertEqual(recheck_index + 2, login_index)
        self.assertEqual(login_index + 1, build_index)
        self.assertEqual(build_index + 1, len(build_names))
        self.assertEqual(len(action_steps(self.build, "docker/login-action")), 1)

        # verify-image: source resolution -> provenance build job -> anonymous
        # verification is exact, with no registry login.
        image_names = step_names(self.verify_image)
        source_index = image_names.index("Resolve immutable source image")
        self.assertEqual(
            image_names[source_index + 1],
            "Resolve the provenance build job of the exact source workflow",
        )
        source_verify_index = image_names.index(
            "Verify digest-addressed image architectures and raw attestations anonymously"
        )
        self.assertEqual(source_index + 2, source_verify_index)
        self.assertEqual(source_verify_index + 1, len(image_names))
        self.assertEqual(action_steps(self.verify_image, "docker/login-action"), [])

        # promote: digest binding -> final recheck -> tag publication is exact.
        promote_names = step_names(self.promote)
        bind_index = promote_names.index(
            "Bind the promoted digest to this attempt's build and verification"
        )
        final_recheck_index = promote_names.index(
            "Revalidate publication authority before final image tags"
        )
        publish_index = promote_names.index(
            "Create release image tags with bounded GHCR checks"
        )
        self.assertEqual(bind_index + 1, final_recheck_index)
        self.assertEqual(final_recheck_index + 1, publish_index)
        prepare = str(self.verify_release["steps"][prepare_index]["run"])
        for value in (
            "git fetch --no-tags origin refs/heads/main:refs/remotes/origin/main",
            "actual-release-paths",
            "--require-materialized",
            "git ls-remote --exit-code --tags",
            "scripts/assert_protected_release_ancestor.sh",
            "scripts/assert_registry_tags_absent.sh",
            "python scripts/validate_addon_metadata.py",
            'count --repo-root . --expected-source-sha "$release_sha"',
            "git diff --check",
        ):
            self.assertIn(value, prepare)
        self.assertIn('date -u +\'%Y-%m-%dT%H:%M:%SZ\'', prepare)
        self.assertNotIn("git push", prepare)
        self.assertNotIn("promote_next_release.py --apply", prepare)
        self.assertNotIn("git commit", prepare)
        self.assertNotIn("expected-release-paths", prepare)

    def test_prepublication_recheck_blocks_main_movement_before_any_write(self):
        # The claim job rechecks before consuming the create-only attempt, and
        # the build job rechecks again before GHCR login; both execute here.
        for job_name, step_name in (
            ("claim", "Revalidate publication authority before claiming the attempt"),
            ("build", "Revalidate publication authority before registry access"),
        ):
            with self.subTest(job=job_name):
                self.assert_prepublication_recheck_blocks_writes(
                    job_name, step_name
                )

    def assert_prepublication_recheck_blocks_writes(self, job_name, step_name):
        def recheck_step(**overrides):
            return self.run_prepublication_recheck(
                job_name=job_name, step_name=step_name, **overrides
            )

        accepted, accepted_identities = recheck_step()
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual(
            accepted_identities["trigger_sha"],
            accepted_identities["current_main_sha"],
        )
        self.assertEqual(
            accepted_identities["registry_probes"],
            [
                f"{IMAGE}:2.2.0-beta.53",
                f"{IMAGE}:sha-{accepted_identities['release_sha']}",
            ],
        )

        moved, moved_identities = recheck_step(
            move_main_after_trigger=True
        )
        self.assertNotEqual(moved.returncode, 0)
        self.assertNotEqual(
            moved_identities["trigger_sha"], moved_identities["current_main_sha"]
        )
        self.assertIn("Protected main moved before registry access", moved.stdout)

        staged, staged_identities = recheck_step(
            trigger_contains_staged_declaration=True
        )
        self.assertNotEqual(staged.returncode, 0)
        self.assertEqual(
            staged_identities["trigger_sha"], staged_identities["current_main_sha"]
        )
        self.assertIn(
            "Current protected main contains an unmaterialized release declaration",
            staged.stdout,
        )

        changed_rerun_actor, changed_actor_identities = (
            recheck_step(
                event_triggering_actor="repository-writer"
            )
        )
        self.assertNotEqual(changed_rerun_actor.returncode, 0)
        self.assertEqual(changed_actor_identities["registry_probes"], [])
        self.assertIn(
            "authority changed before registry access",
            changed_rerun_actor.stdout,
        )

        existing_git_tag, existing_git_tag_identities = (
            recheck_step(present_git_tag=True)
        )
        self.assertNotEqual(existing_git_tag.returncode, 0)
        self.assertEqual(existing_git_tag_identities["registry_probes"], [])
        self.assertIn(
            "immutable release tag v2.2.0-beta.53 appeared",
            existing_git_tag.stdout,
        )

        ambiguous_git_tag, ambiguous_git_tag_identities = (
            recheck_step(git_tag_probe_error=True)
        )
        self.assertNotEqual(ambiguous_git_tag.returncode, 0)
        self.assertEqual(ambiguous_git_tag_identities["registry_probes"], [])
        self.assertIn(
            "Unable to prove that the immutable release tag is absent",
            ambiguous_git_tag.stdout,
        )

        existing_release, existing_release_identities = (
            recheck_step(github_release_exists=True)
        )
        self.assertNotEqual(existing_release.returncode, 0)
        self.assertEqual(existing_release_identities["registry_probes"], [])
        self.assertIn(
            "GitHub Release for v2.2.0-beta.53 appeared",
            existing_release.stdout,
        )

        ambiguous_release, ambiguous_release_identities = (
            recheck_step(github_release_probe_error=True)
        )
        self.assertNotEqual(ambiguous_release.returncode, 0)
        self.assertEqual(ambiguous_release_identities["registry_probes"], [])
        self.assertIn(
            "Unable to prove that the GitHub Release is absent",
            ambiguous_release.stdout,
        )

        occupied_version_tag = f"{IMAGE}:2.2.0-beta.53"
        occupied, occupied_identities = recheck_step(
            present_registry_tags=(occupied_version_tag,)
        )
        self.assertNotEqual(occupied.returncode, 0)
        self.assertEqual(
            occupied_identities["registry_probes"], [occupied_version_tag]
        )
        self.assertIn(
            f"Refusing to overwrite immutable tag {occupied_version_tag}",
            occupied.stdout,
        )

        ambiguous, ambiguous_identities = recheck_step(
            registry_probe_error=True
        )
        self.assertNotEqual(ambiguous.returncode, 0)
        self.assertEqual(
            ambiguous_identities["registry_probes"], [occupied_version_tag]
        )
        self.assertIn(
            "Unable to prove registry tag is absent",
            ambiguous.stdout,
        )

        recheck = named_step(self.jobs[job_name], step_name)
        script = str(recheck["run"])
        self.assertIn("git rev-list --first-parent", script)
        self.assertIn("git diff --quiet", script)
        self.assertIn(".release/next-version", script)
        self.assertIn("git ls-remote --exit-code --tags", script)
        self.assertIn("remote_tag_status", script)
        self.assertIn("gh api", script)
        self.assertIn("HTTP 404", script)
        self.assertIn("scripts/assert_registry_tags_absent.sh", script)
        self.assertIn('"${IMAGE_REPOSITORY}:${PREPARED_VERSION}"', script)
        self.assertIn(
            '"${IMAGE_REPOSITORY}:sha-${PREPARED_RELEASE_SHA}"', script
        )
        self.assertNotIn("docker", script)
        self.assertNotIn("gh release", script)
        self.assertNotIn("git push", script)

    def test_final_tag_recheck_blocks_main_movement_after_digest_build(self):
        accepted, _ = self.run_prepublication_recheck(
            job_name="promote",
            step_name="Revalidate publication authority before final image tags",
        )
        self.assertEqual(accepted.returncode, 0, accepted.stderr)

        moved, identities = self.run_prepublication_recheck(
            job_name="promote",
            step_name="Revalidate publication authority before final image tags",
            move_main_after_trigger=True,
        )
        self.assertNotEqual(moved.returncode, 0)
        self.assertEqual(identities["registry_probes"], [])
        self.assertIn("Protected main moved before final image tags", moved.stdout)

        names = step_names(self.promote)
        final_recheck_index = names.index(
            "Revalidate publication authority before final image tags"
        )
        publish_index = names.index(
            "Create release image tags with bounded GHCR checks"
        )
        self.assertEqual(final_recheck_index + 1, publish_index)
        # HAMCP-204: the digest binding immediately precedes the final recheck.
        self.assertEqual(
            names[final_recheck_index - 1],
            "Bind the promoted digest to this attempt's build and verification",
        )
        final_recheck = str(self.promote["steps"][final_recheck_index]["run"])
        for value in (
            "git fetch --no-tags origin refs/heads/main:refs/remotes/origin/main",
            "git rev-list --first-parent",
            "git diff --quiet",
            ".release/next-version",
            "git ls-remote --exit-code --tags",
            "gh api",
            "scripts/assert_registry_tags_absent.sh",
        ):
            self.assertIn(value, final_recheck)
        self.assertNotIn('python "$publisher"', final_recheck)

    def test_later_nonrelease_merge_preserves_release_ancestor(self):
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is required to execute the release ancestry guard")
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(
                ["git", "init", "-b", "main"],
                cwd=repo,
                text=True,
                capture_output=True,
                check=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Release ancestry test"],
                cwd=repo,
                check=True,
            )
            subprocess.run(
                ["git", "config", "user.email", "release-ancestry@example.invalid"],
                cwd=repo,
                check=True,
            )
            marker = repo / "state.txt"
            marker.write_text("release A\n", encoding="utf-8")
            subprocess.run(["git", "add", "state.txt"], cwd=repo, check=True)
            subprocess.run(
                ["git", "commit", "-m", "merge release PR A"],
                cwd=repo,
                text=True,
                capture_output=True,
                check=True,
            )
            release_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=repo,
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip()
            marker.write_text("release A\nordinary PR B\n", encoding="utf-8")
            subprocess.run(["git", "add", "state.txt"], cwd=repo, check=True)
            subprocess.run(
                ["git", "commit", "-m", "merge ordinary PR B"],
                cwd=repo,
                text=True,
                capture_output=True,
                check=True,
            )
            later_main_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=repo,
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip()

            preserved = subprocess.run(
                [bash, str(ANCESTOR_GUARD_PATH), release_sha, later_main_sha],
                cwd=repo,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(preserved.returncode, 0, preserved.stderr)
            reversed_history = subprocess.run(
                [bash, str(ANCESTOR_GUARD_PATH), later_main_sha, release_sha],
                cwd=repo,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(reversed_history.returncode, 0)

        publication_scripts = "\n".join(run_steps(self.promote))
        self.assertGreaterEqual(
            publication_scripts.count("scripts/assert_protected_release_ancestor.sh"),
            4,
        )
        # HAMCP-204: every ancestry guard of the split chain, by exact step.
        guard_locations = {
            (name, step.get("name")): str(step["run"]).count(
                "scripts/assert_protected_release_ancestor.sh"
            )
            for name in PUBLICATION_CHAIN + ("summary",)
            for step in self.jobs[name]["steps"]
            if "scripts/assert_protected_release_ancestor.sh" in str(step.get("run", ""))
        }
        self.assertEqual(
            guard_locations,
            {
                ("verify-release", "Validate protected release commit"): 1,
                (
                    "claim",
                    "Revalidate publication authority before claiming the attempt",
                ): 1,
                ("build", "Revalidate publication authority before registry access"): 1,
                (
                    "promote",
                    "Revalidate publication authority before final image tags",
                ): 1,
                ("promote", "Finalize release commit and annotated tag"): 2,
                ("promote", "Create and verify GitHub Release"): 2,
            },
        )

    def test_one_build_pushes_exact_multiarch_by_digest_before_tagging(self):
        # HAMCP-204: the only image build lives in the build job, which holds
        # packages: write without contents: write; promote only re-tags.
        builds = action_steps(self.build, "docker/build-push-action")
        self.assertEqual(len(builds), 1)
        for name, job in self.jobs.items():
            if name != "build":
                with self.subTest(job=name):
                    self.assertEqual(
                        action_steps(job, "docker/build-push-action"), []
                    )
        self.assertEqual(self.build["timeout-minutes"], 45)
        self.assertEqual(
            self.build["permissions"],
            {"contents": "read", "packages": "write"},
        )
        self.assertEqual(self.promote["timeout-minutes"], 30)
        self.assertEqual(
            self.promote["permissions"],
            {"contents": "write", "packages": "write"},
        )
        build_only = "needs.detect-release.outputs.source_mode == 'build'"
        self.assertEqual(builds[0]["if"], build_only)
        # Every build-job step, not only the build itself, is build-mode only.
        for step in self.build["steps"]:
            with self.subTest(step=step.get("name") or step.get("uses")):
                self.assertEqual(step.get("if"), build_only)
        qemu = named_step(
            self.build,
            "Set up QEMU",
        )
        login = named_step(
            self.build,
            "Log in to GHCR",
        )
        self.assertEqual(qemu["if"], build_only)
        self.assertEqual(login["if"], build_only)
        values = builds[0]["with"]
        self.assertNotIn("push", values)
        self.assertNotIn("tags", values)
        self.assertEqual(
            values["outputs"],
            "type=image,name=ghcr.io/jeter-1/hass-mcp-engineering-beta,"
            "push-by-digest=true,name-canonical=true,push=true",
        )
        self.assertEqual(values["provenance"], "mode=max")
        self.assertIs(values["sbom"], True)
        self.assertEqual(
            values["platforms"],
            "${{ needs.verify-release.outputs.build_platforms }}",
        )
        arguments = assignment_lines(values["build-args"])
        self.assertEqual(set(arguments), set(BUILD_ARGUMENTS))
        self.assertEqual(
            arguments,
            {
                "BUILD_VERSION": "${{ needs.verify-release.outputs.version }}",
                "HAMCP_BUILD_SHA": "${{ needs.verify-release.outputs.release_sha }}",
                "HAMCP_BUILD_TIME": "${{ needs.verify-release.outputs.build_time }}",
                "HAMCP_BUILD_DIRTY": "false",
            },
        )
        # verify-release exposes exactly the step outputs the build consumes.
        for output, step_output in (
            ("build_platforms", "platforms.outputs.build_platforms"),
            ("version", "prepare.outputs.version"),
            ("release_sha", "prepare.outputs.release_sha"),
            ("build_time", "prepare.outputs.build_time"),
        ):
            self.assertEqual(
                self.verify_release["outputs"][output],
                f"${{{{ steps.{step_output} }}}}",
            )
        publisher = named_step(
            self.promote,
            "Create release image tags with bounded GHCR checks",
        )
        self.assertEqual(publisher["id"], "publish_tags")
        publish_script = str(publisher["run"])
        # HAMCP-204: the publisher runs from the policy directory that the
        # promote materialization step wrote from the workflow authority.
        self.assertIn(
            'python3 -I -S "$RUNNER_TEMP/publication-policy/publish_registry_tags_guarded.py"',
            publish_script,
        )
        self.assertNotIn("git show", publish_script)
        self.assertIn(
            "publish_registry_tags_guarded.py",
            _step_materialized_policies(self.promote),
        )
        self.assertIn('--source-digest "$SOURCE_DIGEST"', publish_script)
        sha_target = '--target-tag "sha-${RELEASE_SHA}"'
        version_target = '--target-tag "$VERSION"'
        self.assertIn(sha_target, publish_script)
        self.assertIn(version_target, publish_script)
        self.assertLess(
            publish_script.index(sha_target), publish_script.index(version_target)
        )
        self.assertEqual(
            publisher["env"]["SOURCE_DIGEST"],
            "${{ steps.bind.outputs.digest }}",
        )
        self.assertEqual(publisher["env"]["GHCR_TOKEN"], "${{ github.token }}")
        self.assertEqual(publisher["env"]["GHCR_USERNAME"], "${{ github.actor }}")
        # The authority binding lives on the materialization step only.
        self.assertNotIn("WORKFLOW_AUTHORITY_SHA", publisher["env"])
        self.assertTrue(GUARDED_PUBLISHER_PATH.is_file())
        publisher_source = GUARDED_PUBLISHER_PATH.read_text(encoding="utf-8")
        self.assertNotIn("If-None-Match", publisher_source)
        self.assertIn("TARGET_TAG_ORDER_INVALID", publisher_source)
        self.assertIn("TARGET_TAG_ABSENCE_AMBIGUOUS", publisher_source)
        self.assertIn("can still race the check-to-write interval", publisher_source)
        self.assertTrue(SOURCE_VERIFIER_PATH.is_file())

    def test_digest_recovery_resolves_existing_source_without_a_build_path(self):
        source = named_step(
            self.verify_image,
            "Resolve immutable source image",
        )
        self.assertEqual(source["id"], "source")
        self.assertEqual(
            source["env"]["RECOVERY_DIGEST"],
            "${{ needs.detect-release.outputs.recovery_source_digest }}",
        )
        script = str(source["run"])
        self.assertIn('SOURCE_MODE" == "resume_digest', script)
        self.assertIn('-n "$BUILT_DIGEST"', script)
        self.assertIn("source_image_reused=true", script)
        self.assertIn("source_image_published=false", script)
        self.assertNotIn("docker", script)

        workflow_source = PUBLISH_PATH.read_text(encoding="utf-8")
        self.assertNotIn("docker pull", workflow_source)
        self.assertNotIn("docker image inspect", workflow_source)
        builds = action_steps(self.build, "docker/build-push-action")
        self.assertEqual(len(builds), 1)
        for step in builds:
            self.assertEqual(
                step["if"], "needs.detect-release.outputs.source_mode == 'build'"
            )
        # HAMCP-204: the built digest crosses jobs only through build outputs.
        self.assertEqual(
            source["env"]["BUILT_DIGEST"], "${{ needs.build.outputs.digest }}"
        )
        self.assertEqual(
            self.build["outputs"]["digest"], "${{ steps.build.outputs.digest }}"
        )

        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is required to execute the source resolver")
        digest = f"sha256:{'2' * 64}"
        cases = (
            ("build", digest, "", True, "true", "false"),
            ("resume_digest", "", digest, True, "false", "true"),
            ("resume_digest", digest, digest, False, None, None),
            ("build", "", digest, False, None, None),
            ("unsupported", "", digest, False, None, None),
        )
        for mode, built, recovery, succeeds, published, reused in cases:
            with self.subTest(mode=mode, built=bool(built), recovery=bool(recovery)):
                with tempfile.TemporaryDirectory() as directory:
                    output = Path(directory) / "github-output"
                    environment = os.environ.copy()
                    environment.update(
                        {
                            "BUILT_DIGEST": built,
                            "GITHUB_OUTPUT": str(output),
                            "RECOVERY_DIGEST": recovery,
                            "SOURCE_MODE": mode,
                        }
                    )
                    result = subprocess.run(
                        [bash, "-c", script],
                        text=True,
                        capture_output=True,
                        check=False,
                        env=environment,
                    )
                    self.assertEqual(result.returncode == 0, succeeds, result.stderr)
                    if succeeds:
                        outputs = assignment_lines(output.read_text(encoding="utf-8"))
                        self.assertEqual(outputs["digest"], digest)
                        self.assertEqual(outputs["source_image_published"], published)
                        self.assertEqual(outputs["source_image_reused"], reused)
                    else:
                        self.assertFalse(output.exists())

    def test_failure_after_build_cannot_leave_a_temporary_registry_tag(self):
        build = action_steps(self.build, "docker/build-push-action")[0]
        values = build["with"]
        self.assertNotIn("tags", values)
        self.assertIn("push-by-digest=true", values["outputs"])
        self.assertIn("name-canonical=true", values["outputs"])
        self.assertEqual(self.build["timeout-minutes"], 45)

        workflow_source = PUBLISH_PATH.read_text(encoding="utf-8")
        self.assertNotIn("publication-staging-", workflow_source)
        summary = named_step(
            self.summary,
            "Write promotion and reconciliation summary",
        )
        self.assertIn(
            "temporary_registry_tag_created: false",
            str(summary["run"]),
        )

    def test_anonymous_verification_precedes_release_finalization(self):
        # HAMCP-204: source verification lives in verify-image; promote needs
        # verify-image, and within promote the digest binding precedes tags.
        self.assertIn("verify-image", self.promote["needs"])
        self.assertIn("build", self.verify_image["needs"])
        source_verify_step = named_step(
            self.verify_image,
            "Verify digest-addressed image architectures and raw attestations anonymously",
        )
        names = step_names(self.promote)
        bind_index = names.index(
            "Bind the promoted digest to this attempt's build and verification"
        )
        verify_index = names.index(
            "Verify immutable release tags anonymously"
        )
        publish_image_index = names.index(
            "Create release image tags with bounded GHCR checks"
        )
        push_index = names.index("Finalize release commit and annotated tag")
        release_index = names.index("Create and verify GitHub Release")
        self.assertLess(bind_index, publish_image_index)
        self.assertLess(publish_image_index, verify_index)
        self.assertLess(verify_index, push_index)
        self.assertLess(push_index, release_index)
        self.assertEqual(
            source_verify_step["env"]["BUILD_PLATFORMS"],
            "${{ needs.verify-release.outputs.build_platforms }}",
        )
        self.assertEqual(
            source_verify_step["env"]["EXPECTED_BUILD_JOB"],
            "${{ steps.build_job.outputs.build_job }}",
        )
        self.assertEqual(
            source_verify_step["env"]["EXPECTED_DIGEST"],
            "${{ steps.source.outputs.digest }}",
        )
        source_verify = str(source_verify_step["run"])
        for value in (
            'anonymous_config="$RUNNER_TEMP/anonymous-docker"',
            'source_image="${IMAGE_REPOSITORY}@${EXPECTED_DIGEST}"',
            'DOCKER_CONFIG="$anonymous_config"',
            'imagetools inspect --raw',
            "{{json .Image}}",
            "extract-manifest",
            "verify-source",
            '--image-repository "$IMAGE_REPOSITORY"',
            'git show "${WORKFLOW_AUTHORITY_SHA}:scripts/verify_publication_source_image.py"',
            '--release-repo . --expected-release-sha "$RELEASE_SHA"',
            'image_arguments+=(--image-json "$platform=$image_json")',
            'linux/amd64) digest="$SOURCE_AMD64_DIGEST"',
            'linux/arm64) digest="$SOURCE_ARM64_DIGEST"',
            'linux/arm/v7) digest="$SOURCE_ARMV7_DIGEST"',
            'IFS=\',\' read -ra platforms <<< "$BUILD_PLATFORMS"',
            '--expected-build-job "$EXPECTED_BUILD_JOB"',

        ):
            self.assertIn(value, source_verify)
        self.assertNotIn("docker pull", source_verify)
        self.assertNotIn("docker image inspect", source_verify)
        verify = str(self.promote["steps"][verify_index]["run"])
        self.assertIn("version_digest", verify)
        self.assertIn("sha_digest", verify)
        push = str(self.promote["steps"][push_index]["run"])
        # HAMCP-204: the tag push authenticates only through a step-scoped
        # credential helper because the checkout persists no credentials.
        tag_push = (
            "git -c credential.helper= -c 'credential.helper=!gh auth git-credential' \\\n"
            '  push origin "refs/tags/'
        )
        self.assertIn(tag_push, push)
        self.assertEqual(push.count("push origin"), 1)
        self.assertNotIn("git push", push)
        self.assertNotIn("HEAD:refs/heads/main", push)
        self.assertNotIn("git push --atomic", push)
        self.assertNotIn("--force", push)
        self.assertIn("scripts/assert_protected_release_ancestor.sh", push)
        self.assertNotIn('"$remote_main_sha" != "$SOURCE_MAIN_SHA"', push)
        self.assertIn('git config user.name "github-actions[bot]"', push)
        self.assertIn('git config user.email "41898282+github-actions[bot]@users.noreply.github.com"', push)
        self.assertIn('git rev-parse "${RELEASE_TAG}^{commit}"', push)
        for value in (
            "git rev-list --first-parent",
            "git diff --quiet",
            ".release/next-version",
            "Protected main moved before the annotated-tag write",
            "git ls-remote --exit-code --tags",
        ):
            self.assertIn(value, push)
        tag_push_index = push.index(tag_push)
        self.assertNotEqual(
            push.rfind(
                "git fetch --no-tags origin refs/heads/main:refs/remotes/origin/main",
                0,
                tag_push_index,
            ),
            -1,
        )
        self.assertLess(
            push.index("Protected main moved before the annotated-tag write"),
            tag_push_index,
        )
        self.assertGreater(push.index("tag_created=true"), tag_push_index)
        for value in ("Version:", "Source SHA:", "Image digest:", "Build timestamp:"):
            self.assertIn(value, push)

        release = str(self.promote["steps"][release_index]["run"])
        for value in (
            "gh release create",
            "--verify-tag",
            "--notes-file",
            "--target",
            "gh api",
            "HTTP 404",
            'python3 -I -S "$RUNNER_TEMP/publication-policy/publication_github_release.py" notes',
            'python3 -I -S "$RUNNER_TEMP/publication-policy/publication_github_release.py" verify',
            "scripts/assert_protected_release_ancestor.sh",
            '"$promoted_tag" != "$RELEASE_SHA"',
            "github_release_created=true",
            "github_release_verified=true",
            "release_complete=true",
            "git rev-list --first-parent",
            "git diff --quiet",
            ".release/next-version",
            "Protected main moved before the GitHub Release write",
        ):
            self.assertIn(value, release)
        release_create_index = release.index("gh release create")
        self.assertNotEqual(
            release.rfind(
                "git fetch --no-tags origin refs/heads/main:refs/remotes/origin/main",
                0,
                release_create_index,
            ),
            -1,
        )
        self.assertLess(
            release.index("Protected main moved before the GitHub Release write"),
            release_create_index,
        )
        self.assertNotEqual(release.rfind("gh api", 0, release_create_index), -1)
        self.assertNotIn("--latest", release)

    def test_failures_produce_reconciliation_without_silent_reuse(self):
        failure = named_step(
            self.summary,
            "Write promotion and reconciliation summary",
        )
        # HAMCP-204: the former always() step is now the only always() job.
        # It runs after any chain failure, holds no token, and its single
        # step has no condition that could skip the reconciliation record.
        self.assertNotIn("if", failure)
        self.assertEqual(len(self.summary["steps"]), 1)
        self.assertEqual(
            self.summary["if"],
            "always() && needs.detect-release.outputs.release_action == 'publish'",
        )
        self.assertEqual(self.summary["permissions"], {})
        self.assertEqual(
            self.summary["needs"], ["detect-release", *PUBLICATION_CHAIN]
        )
        self.assertEqual(
            failure["env"]["ATTEMPT_AUTHORITY_OUTCOME"],
            "${{ needs.claim.result || 'not_attempted' }}",
        )
        self.assertEqual(
            failure["env"]["DIGEST"],
            "${{ needs.promote.outputs.digest || needs.verify-image.outputs.digest"
            " || needs.build.outputs.digest"
            " || needs.detect-release.outputs.recovery_source_digest }}",
        )
        self.assertEqual(
            failure["env"]["SOURCE_IMAGE_VERIFIED"],
            "${{ needs.verify-image.outputs.source_image_verified || 'false' }}",
        )
        script = str(failure["run"])
        self.assertIn("requires reconciliation", script)
        self.assertIn("Do not rebuild or overwrite", script)
        self.assertIn("did not push, force-push, or overwrite main", script)
        for field in (
            "temporary_registry_tag_created",
            "source_image_published", "source_image_reused", "source_mode",
            "source_image_verified",
            "image_published", "image_publication_disposition",
            "known_release_tags_created", "image_verified", "manifest_digest",
            "tag_created", "tag_verified", "github_release_created",
            "github_release_verified", "github_release_url",
            "release_complete",
        ):
            self.assertIn(field, script)
        self.assertIn("Digest-addressed source image", script)
        self.assertIn("creating or correcting only the GitHub Release", script)

    def test_promotion_exposes_truthful_phase_outputs(self):
        outputs = self.promote["outputs"]
        # HAMCP-204: promote now also republishes the bound source-image
        # disposition, the known created tag count, and the release URL that
        # the separate summary job can only read through job outputs.
        self.assertEqual(
            set(outputs),
            {
                "version", "release_sha", "digest",
                "source_image_published", "source_image_reused",
                "image_published", "image_publication_disposition",
                "known_release_tags_created",
                "image_verified", "tag_created", "tag_verified",
                "github_release_created", "github_release_verified",
                "github_release_url", "release_complete",
            },
        )
        for output in ("digest", "source_image_published", "source_image_reused"):
            self.assertEqual(
                outputs[output], f"${{{{ steps.bind.outputs.{output} }}}}"
            )
        for output in ("version", "release_sha"):
            self.assertEqual(
                outputs[output], f"${{{{ needs.verify-release.outputs.{output} }}}}"
            )
        self.assertEqual(
            outputs["known_release_tags_created"],
            "${{ steps.publish_tags.outputs.known_created_tag_count || '0' }}",
        )
        self.assertEqual(
            outputs["github_release_url"], "${{ steps.release.outputs.release_url }}"
        )
        self.assertEqual(
            self.claim["outputs"],
            {
                "run_attempt": (
                    "${{ steps.attempt.outcome == 'success' && "
                    "github.run_attempt || '' }}"
                ),
                "source_handoff": "${{ steps.attempt.outputs.source_handoff }}",
            },
        )
        self.assertEqual(
            self.build["outputs"],
            {
                "digest": "${{ steps.build.outputs.digest }}",
                "push_outcome": "${{ steps.build.outcome }}",
                "run_attempt": "${{ steps.claim_binding.outputs.run_attempt }}",
            },
        )
        self.assertEqual(
            self.verify_image["outputs"],
            {
                "digest": "${{ steps.source.outputs.digest }}",
                "manifest_digest": "${{ steps.verify_source.outputs.manifest_digest }}",
                "run_attempt": (
                    "${{ steps.verify_source.outputs.verified_run_attempt }}"
                ),
                "source_image_verified": (
                    "${{ steps.verify_source.outputs.source_image_verified }}"
                ),
            },
        )
        verify = named_step(
            self.verify_image,
            "Verify digest-addressed image architectures and raw attestations anonymously",
        )
        self.assertEqual(verify["id"], "verify_source")
        self.assertIn("verify_publication_source_image.py", str(verify["run"]))
        # The verified attempt is written only after verification succeeds.
        self.assertTrue(
            str(verify["run"]).rstrip().endswith(
                'echo "verified_run_attempt=$GITHUB_RUN_ATTEMPT" >> "$GITHUB_OUTPUT"'
            )
        )
        verifier_source = SOURCE_VERIFIER_PATH.read_text(encoding="utf-8")
        self.assertIn("attestation-manifest", verifier_source)
        self.assertIn('"sbom_status=present"', verifier_source)
        self.assertEqual(
            outputs["image_published"],
            "${{ steps.publish_tags.outputs.publication_disposition == 'complete' }}",
        )
        self.assertEqual(
            outputs["image_publication_disposition"],
            "${{ steps.publish_tags.outputs.publication_disposition || 'none' }}",
        )

    def test_declared_architectures_match_ci_and_publication(self):
        config = yaml.safe_load(
            (ROOT / "hass_mcp_engineering_beta" / "config.yaml").read_text(
                encoding="utf-8"
            )
        )
        mapping = {
            "amd64": "linux/amd64",
            "aarch64": "linux/arm64",
            "armv7": "linux/arm/v7",
        }
        self.assertEqual(
            tuple(mapping[arch] for arch in config["arch"]),
            PLATFORMS,
        )

    def test_dockerfile_consumes_all_provenance_arguments(self):
        dockerfile = (
            ROOT / "hass_mcp_engineering_beta" / "Dockerfile"
        ).read_text(encoding="utf-8")
        for name in BUILD_ARGUMENTS:
            self.assertIn(f"ARG {name}=unknown", dockerfile)
            self.assertIn(f"{name}=${{{name}}}", dockerfile)
        for label in ("version", "revision", "created", "source"):
            self.assertIn(f"org.opencontainers.image.{label}", dockerfile)


class PromotionScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = PROMOTION_MODULE

    def make_repo(
        self,
        root,
        current=PROMOTION_FIXTURE_CURRENT_VERSION,
        candidate=NEXT_VERSION,
    ):
        files = {
            ".release/next-version": candidate + "\n",
            "hass_mcp_engineering_beta/config.yaml": f'version: "{current}"\n',
            "hass_mcp_engineering_beta/ha_mcp_engineering/version.py": (
                f'SERVER_VERSION = "{current}"\n'
            ),
            "scripts/validate_addon_metadata.py": f'BETA_VERSION = "{current}"\n',
            "docs/V2_2_0_RC1_RELEASE_NOTES.md": (
                f"# {candidate} release notes\n\nVersion: `{candidate}`\n"
            ),
            "docs/V2_2_0_RC1_ACCEPTANCE.md": (
                f"# {candidate} acceptance\n\nVersion: `{candidate}`\n"
            ),
        }
        for relative, content in files.items():
            path = Path(root) / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    def test_apply_updates_authoritative_versions_and_consumes_declaration(self):
        with tempfile.TemporaryDirectory() as directory:
            self.make_repo(directory)
            current, candidate = self.module.apply_candidate(Path(directory))
            self.assertEqual(
                (current, candidate),
                (PROMOTION_FIXTURE_CURRENT_VERSION, NEXT_VERSION),
            )
            self.assertFalse((Path(directory) / ".release/next-version").exists())
            self.assertEqual(
                set(self.module.authoritative_versions(Path(directory)).values()),
                {NEXT_VERSION},
            )

    def test_ready_validation_requires_the_release_to_be_materialized(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_repo(root)
            scripts = root / "scripts"
            shutil.copy2(PROMOTION_PATH, scripts / "promote_next_release.py")
            shutil.copy2(
                RELEASE_TRANSITION_PATH,
                scripts / "release_transition.py",
            )
            shutil.copy2(ROOT / "scripts" / "codex-context.py", scripts / "codex-context.py")
            command = [
                sys.executable,
                str(ROOT / "scripts" / "validate_promotion_candidate.py"),
                "--repo-root",
                str(root),
                "--require-materialized",
            ]

            staged = subprocess.run(
                command,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(staged.returncode, 0)
            self.assertIn("release declaration is not final review state", staged.stderr)

            self.module.apply_candidate(root)
            materialized = subprocess.run(
                command,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(
                materialized.returncode,
                0,
                materialized.stdout + materialized.stderr,
            )
            self.assertIn("Validated exact advertised release", materialized.stdout)

    def test_candidate_must_be_newer_and_below_final_rc3(self):
        for candidate in (
            PROMOTION_FIXTURE_CURRENT_VERSION,
            "2.0.0-rc.3",
            "not-a-version",
        ):
            with self.subTest(candidate=candidate), tempfile.TemporaryDirectory() as directory:
                self.make_repo(directory, candidate=candidate)
                with self.assertRaises(self.module.PromotionError):
                    self.module.validate_candidate(Path(directory))

    def test_materialized_transition_must_be_exact_next_in_same_channel(self):
        self.module.validate_sequenced_transition(
            "2.2.0-beta.50", "2.2.0-beta.51"
        )
        for candidate in (
            "2.2.0-beta.50",
            "2.2.0-beta.52",
            "2.2.0-rc2-dev51",
            "2.3.0-beta.51",
            "not-a-version",
        ):
            with self.subTest(candidate=candidate):
                with self.assertRaises(self.module.PromotionError):
                    self.module.validate_sequenced_transition(
                        "2.2.0-beta.50", candidate
                    )

    def test_materialized_transition_cli_rejects_skip_and_cross_channel(self):
        cases = (
            ("2.2.0-beta.50", "2.2.0-beta.51", True),
            ("2.2.0-beta.50", "2.2.0-beta.52", False),
            ("2.2.0-beta.50", "2.2.0-rc2-dev51", False),
            ("2.4.0-rc.1", "2.4.1-beta.1", True),
            ("2.4.0-rc.1", "2.4.1-beta.2", False),
            ("2.4.0-rc.1", "2.4.1", False),
        )
        for current, candidate, succeeds in cases:
            with self.subTest(current=current, candidate=candidate):
                result = subprocess.run(
                    [
                        sys.executable,
                        str(PROMOTION_PATH),
                        "--validate-transition",
                        current,
                        candidate,
                    ],
                    cwd=ROOT,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode == 0, succeeds, result.stderr)

    def test_authoritative_version_disagreement_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            self.make_repo(directory)
            path = Path(directory) / "hass_mcp_engineering_beta/config.yaml"
            path.write_text('version: "2.0.0-rc.2"\n', encoding="utf-8")
            with self.assertRaises(self.module.PromotionError):
                self.module.validate_candidate(Path(directory))

    def test_missing_or_non_authoritative_staged_documents_fail_closed(self):
        for relative, replacement in (
            ("docs/V2_2_0_RC1_ACCEPTANCE.md", None),
            (
                "docs/V2_2_0_RC1_ACCEPTANCE.md",
                "# 2.2.0-rc.1 acceptance\n\nHistorical only; cannot authorize.\n",
            ),
            ("docs/V2_2_0_RC1_RELEASE_NOTES.md", None),
        ):
            with self.subTest(relative=relative, replacement=replacement), tempfile.TemporaryDirectory() as directory:
                self.make_repo(directory)
                path = Path(directory) / relative
                if replacement is None:
                    path.unlink()
                else:
                    path.write_text(replacement, encoding="utf-8")
                with self.assertRaises(self.module.PromotionError):
                    self.module.validate_candidate(Path(directory))

    def test_preversioned_document_authority_is_validated_without_declaration(self):
        with tempfile.TemporaryDirectory() as directory:
            self.make_repo(directory)
            (Path(directory) / ".release" / "next-version").unlink()
            resolution = self.module.validate_document_authority(
                Path(directory), NEXT_VERSION
            )
            self.assertEqual(resolution["resolution_status"], "exact")
            (
                Path(directory) / "docs" / "V2_2_0_RC1_ACCEPTANCE.md"
            ).unlink()
            with self.assertRaises(self.module.PromotionError):
                self.module.validate_document_authority(
                    Path(directory), NEXT_VERSION
                )

    def test_repository_ga_document_authority_is_exact(self):
        resolution = self.module.validate_document_authority(ROOT, "2.0.1")
        self.assertEqual(resolution["resolution_status"], "exact")
        self.assertEqual(
            resolution["active_release_notes"],
            "docs/V2_0_1_RELEASE_NOTES.md",
        )
        self.assertEqual(
            resolution["active_acceptance_document"],
            "docs/V2_0_1_ACCEPTANCE.md",
        )

    def test_repository_advertised_document_authority_is_exact(self):
        resolution = self.module.validate_document_authority(
            ROOT, CURRENT_REPOSITORY_VERSION
        )
        self.assertEqual(resolution["resolution_status"], "exact")
        for key in ("active_release_notes", "active_acceptance_document"):
            relative = resolution[key]
            self.assertNotEqual(relative, "unknown")
            self.assertTrue((ROOT / str(relative)).is_file())


class RegistryTagGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bash = shutil.which("bash")
        if cls.bash is None and os.name == "nt":
            for candidate in (
                Path("C:/Program Files/Git/bin/bash.exe"),
                Path("C:/Program Files/Git/usr/bin/bash.exe"),
            ):
                if candidate.is_file():
                    cls.bash = str(candidate)
                    break
        if cls.bash is None:
            raise unittest.SkipTest("bash is required to validate the release tag guard")

    def run_guard(self, mode):
        with tempfile.TemporaryDirectory() as directory:
            fake_docker = Path(directory) / "docker"
            fake_docker.write_text(
                """#!/usr/bin/env bash
case "$MOCK_INSPECT_MODE" in
  absent_manifest)
    echo 'ERROR: manifest unknown' >&2
    exit 1
    ;;
  absent_not_found)
    echo 'ERROR: ghcr.io/jeter-1/hass-mcp-engineering-beta:test: not found' >&2
    exit 1
    ;;
  exists)
    echo 'Name: ghcr.io/jeter-1/hass-mcp-engineering-beta:test'
    exit 0
    ;;
  network)
    echo 'ERROR: failed to dial registry: connection reset by peer' >&2
    exit 1
    ;;
  auth)
    echo 'ERROR: denied: permission_denied' >&2
    exit 1
    ;;
  *)
    echo 'unexpected mock mode' >&2
    exit 9
    ;;
esac
""",
                encoding="utf-8",
            )
            fake_docker.chmod(0o755)
            environment = os.environ.copy()
            environment["DOCKER_CLI"] = str(fake_docker).replace("\\", "/")
            environment["MOCK_INSPECT_MODE"] = mode
            return subprocess.run(
                [self.bash, str(TAG_GUARD_PATH), f"{IMAGE}:test"],
                text=True,
                capture_output=True,
                check=False,
                env=environment,
            )

    def test_explicit_absence_allows_publication(self):
        for mode in ("absent_manifest", "absent_not_found"):
            with self.subTest(mode=mode):
                result = self.run_guard(mode)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_existing_or_ambiguous_tags_fail_closed(self):
        for mode in ("exists", "network", "auth", "unknown"):
            with self.subTest(mode=mode):
                result = self.run_guard(mode)
                self.assertEqual(result.returncode, 1)



SUMMARY_BUILT = "sha256:" + "b" * 64
SUMMARY_RECOVERED = "sha256:" + "c" * 64
SUMMARY_RELEASE = "a" * 40
SUMMARY_REPOSITORY = "synthetic.invalid/repository"


def _resolve_summary_expression(expression, needs):
    """Evaluate a summary ``${{ a || b || 'literal' }}`` env expression."""
    body = expression.strip()
    if not (body.startswith("${{") and body.endswith("}}")):
        return body
    for part in body[3:-2].strip().split(" || "):
        part = part.strip()
        if part.startswith("'"):
            value = part.strip("'")
        else:
            bits = part.split(".")
            if bits[0] != "needs":
                raise AssertionError(f"unexpected summary expression {part!r}")
            job = needs.get(bits[1], {})
            if bits[2] == "result":
                value = job.get("result", "")
            else:
                value = job.get("outputs", {}).get(bits[3], "")
        if value:
            return value
    return ""


def _summary_needs(**jobs):
    needs = {
        "detect-release": {"result": "success", "outputs": {"source_mode": "build"}},
        "verify-release": {
            "result": "success",
            "outputs": {
                "release_sha": SUMMARY_RELEASE,
                "release_tag": "v2.2.0-rc.1",
                "version": "2.2.0-rc.1",
                "build_platforms": "linux/amd64,linux/arm64",
            },
        },
        "claim": {"result": "success"},
        "build": {
            "result": "success",
            "outputs": {"digest": SUMMARY_BUILT, "push_outcome": "success"},
        },
        "verify-image": {
            "result": "success",
            "outputs": {"digest": SUMMARY_BUILT, "source_image_verified": "true"},
        },
        "promote": {"result": "success", "outputs": {}},
    }
    for name, value in jobs.items():
        needs[name.replace("_", "-")] = value
    return needs


class PublicationSummaryTruthTests(unittest.TestCase):
    """HAMCP-204 L1: the summary reports only what job evidence proves."""

    def run_summary(self, needs):
        workflow = load_workflow(PUBLISH_PATH)
        step = named_step(
            workflow["jobs"]["summary"], "Write promotion and reconciliation summary"
        )
        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / "summary.md"
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "IMAGE_REPOSITORY": SUMMARY_REPOSITORY,
                "GITHUB_STEP_SUMMARY": str(summary),
            }
            env.update(
                {
                    key: _resolve_summary_expression(str(value), needs)
                    for key, value in step["env"].items()
                }
            )
            result = subprocess.run(
                ["bash", "-c", str(step["run"])],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return summary.read_text(encoding="utf-8")

    def test_verification_failure_after_push_reports_the_pushed_digest(self):
        text = self.run_summary(
            _summary_needs(
                verify_image={"result": "failure", "outputs": {}},
                promote={"result": "skipped", "outputs": {}},
            )
        )
        self.assertNotIn("No source image was pushed", text)
        self.assertIn(
            "- source_image_published: true (the build push step recorded digest "
            f"{SUMMARY_BUILT})",
            text,
        )
        self.assertIn(
            "- A digest-addressed source image was pushed without release tags and "
            f"was not promoted: {SUMMARY_REPOSITORY}@{SUMMARY_BUILT}",
            text,
        )
        self.assertIn("- First unsuccessful job: verify-image=failure", text)
        self.assertIn("- Failed phase: digest-addressed source image verification.", text)
        self.assertIn(f"- built_digest: {SUMMARY_BUILT}", text)
        self.assertIn("- verified_digest: not-verified", text)
        self.assertIn("- promoted_digest: not-bound", text)
        self.assertIn(f"- OCI digest: {SUMMARY_BUILT}", text)
        self.assertIn(
            "- Job outcomes: verify-release=success, claim=success, build=success "
            "(push step: success), verify-image=failure, promote=skipped",
            text,
        )

    def test_promote_failure_before_tags_still_reports_the_pushed_digest(self):
        text = self.run_summary(
            _summary_needs(promote={"result": "failure", "outputs": {}})
        )
        self.assertNotIn("No source image was pushed", text)
        self.assertIn("- source_image_published: true", text)
        self.assertIn("- Failed phase: promotion before any final image tag was created.", text)
        self.assertIn(f"{SUMMARY_REPOSITORY}@{SUMMARY_BUILT}", text)

    def test_claim_failure_proves_no_push(self):
        text = self.run_summary(
            _summary_needs(
                claim={"result": "failure"},
                build={"result": "skipped", "outputs": {}},
                verify_image={"result": "skipped", "outputs": {}},
                promote={"result": "skipped", "outputs": {}},
            )
        )
        self.assertIn(
            "- source_image_published: false (the build push step did not run)", text
        )
        self.assertIn("- First unsuccessful job: claim=failure", text)
        self.assertIn("- Failed phase: publication claim.", text)
        self.assertIn("- No source image was pushed: the build push step did not run.", text)
        self.assertIn("- built_digest: none-recorded", text)

    def test_build_failure_without_a_digest_is_unknown_not_unpushed(self):
        for outcome, rendered in (("failure", "failure"), ("", "unrecorded")):
            with self.subTest(push_outcome=outcome or "missing"):
                text = self.run_summary(
                    _summary_needs(
                        build={"result": "failure", "outputs": {"push_outcome": outcome}},
                        verify_image={"result": "skipped", "outputs": {}},
                        promote={"result": "skipped", "outputs": {}},
                    )
                )
                self.assertNotIn("No source image was pushed", text)
                self.assertIn(
                    "- source_image_published: unknown (the build push step recorded "
                    f"no digest (outcome: {rendered}))",
                    text,
                )
                self.assertIn(
                    "- Whether a source image was pushed is unknown: the build push "
                    f"step recorded no digest (outcome: {rendered}).",
                    text,
                )
                self.assertIn("- First unsuccessful job: build=failure", text)

    def test_build_failure_before_the_push_step_proves_no_push(self):
        text = self.run_summary(
            _summary_needs(
                build={"result": "failure", "outputs": {"push_outcome": "skipped"}},
                verify_image={"result": "skipped", "outputs": {}},
                promote={"result": "skipped", "outputs": {}},
            )
        )
        self.assertIn("- source_image_published: false (the build push step did not run)", text)
        self.assertIn("- No source image was pushed: the build push step did not run.", text)

    def test_digest_recovery_reports_reuse_not_a_new_push(self):
        text = self.run_summary(
            _summary_needs(
                detect_release={
                    "result": "success",
                    "outputs": {
                        "source_mode": "resume_digest",
                        "recovery_source_digest": SUMMARY_RECOVERED,
                    },
                },
                build={"result": "success", "outputs": {"push_outcome": "skipped"}},
                verify_image={"result": "failure", "outputs": {}},
                promote={"result": "skipped", "outputs": {}},
            )
        )
        self.assertIn("- source_image_published: false (recovery reuses", text)
        self.assertIn("- source_image_reused: true", text)
        self.assertIn("- No new source image was pushed: recovery reuses", text)
        self.assertIn(f"- OCI digest: {SUMMARY_RECOVERED}", text)

    def test_failure_after_tags_reports_tag_phase(self):
        text = self.run_summary(
            _summary_needs(
                promote={
                    "result": "failure",
                    "outputs": {
                        "digest": SUMMARY_BUILT,
                        "image_published": "true",
                        "image_publication_disposition": "created",
                        "known_release_tags_created": "2",
                    },
                }
            )
        )
        self.assertIn("- Failed phase: tag finalization or later verification.", text)
        self.assertNotIn("No source image was pushed", text)
        self.assertIn(f"- promoted_digest: {SUMMARY_BUILT}", text)

    # HAMCP-324: verify-image's digest output is the source step's input
    # digest, set before verification. The summary names it verified only when
    # verify-image succeeded and reported the source image verified.
    def test_failed_verification_does_not_print_the_input_digest_as_verified(self):
        for result in ("failure", "cancelled", "skipped"):
            with self.subTest(result=result):
                text = self.run_summary(
                    _summary_needs(
                        verify_image={"result": result, "outputs": {"digest": SUMMARY_BUILT}},
                        promote={"result": "skipped", "outputs": {}},
                    )
                )
                self.assertIn(f"- verified_digest: not-verified (verify-image: {result})\n", text)
                self.assertNotIn(f"- verified_digest: {SUMMARY_BUILT}", text)
                self.assertIn("- source_image_verified: false", text)

    def test_unsuccessful_job_that_recorded_verified_is_not_verified(self):
        # A step can record source_image_verified=true before the job ends
        # failed or cancelled; the job result still decides.
        for result in ("failure", "cancelled"):
            with self.subTest(result=result):
                text = self.run_summary(
                    _summary_needs(
                        verify_image={
                            "result": result,
                            "outputs": {"digest": SUMMARY_BUILT, "source_image_verified": "true"},
                        },
                        promote={"result": "skipped", "outputs": {}},
                    )
                )
                self.assertIn(f"- verified_digest: not-verified (verify-image: {result})\n", text)
                self.assertNotIn(f"- verified_digest: {SUMMARY_BUILT}", text)

    def test_success_without_a_verified_source_image_is_not_verified(self):
        for flag in ("", "false", "unknown"):
            with self.subTest(source_image_verified=flag or "missing"):
                text = self.run_summary(
                    _summary_needs(
                        verify_image={
                            "result": "success",
                            "outputs": {"digest": SUMMARY_BUILT, "source_image_verified": flag},
                        },
                        promote={"result": "skipped", "outputs": {}},
                    )
                )
                self.assertIn("- verified_digest: not-verified (verify-image: success)\n", text)
                self.assertNotIn(f"- verified_digest: {SUMMARY_BUILT}", text)

    def test_success_and_verified_without_a_digest_is_not_verified(self):
        text = self.run_summary(
            _summary_needs(
                verify_image={"result": "success", "outputs": {"source_image_verified": "true"}},
                promote={"result": "skipped", "outputs": {}},
            )
        )
        self.assertIn("- verified_digest: not-verified (verify-image: success)\n", text)

    def test_missing_verify_image_result_is_reported_unknown(self):
        text = self.run_summary(
            _summary_needs(verify_image={"outputs": {"digest": SUMMARY_BUILT}})
        )
        self.assertIn("- verified_digest: not-verified (verify-image: unknown)\n", text)

    def test_verified_source_image_prints_the_verified_digest(self):
        text = self.run_summary(_summary_needs())
        self.assertIn(f"- verified_digest: {SUMMARY_BUILT}\n", text)

    def test_digest_outputs_and_promote_binding_are_unchanged(self):
        # HAMCP-324 is summary-only: verify-image's outputs and promote's
        # APPROVED_DIGEST keep their reviewed sources.
        workflow = load_workflow(PUBLISH_PATH)
        outputs = workflow["jobs"]["verify-image"]["outputs"]
        self.assertEqual(outputs["digest"], "${{ steps.source.outputs.digest }}")
        self.assertEqual(
            outputs["source_image_verified"],
            "${{ steps.verify_source.outputs.source_image_verified }}",
        )
        approved = [
            step["env"]["APPROVED_DIGEST"]
            for step in workflow["jobs"]["promote"]["steps"]
            if "APPROVED_DIGEST" in step.get("env", {})
        ]
        self.assertEqual(approved, ["${{ needs.verify-image.outputs.digest }}"])

    def test_complete_release_reports_promotion(self):
        text = self.run_summary(
            _summary_needs(
                promote={
                    "result": "success",
                    "outputs": {"digest": SUMMARY_BUILT, "release_complete": "true"},
                }
            )
        )
        self.assertIn("### Engineering release promoted", text)
        self.assertIn("- First unsuccessful job: none", text)
        self.assertNotIn("Failed phase", text)


RELEASE_SCRIPT_PATH = ROOT / "scripts" / "publication_github_release.py"


class GitHubReleaseScriptTests(unittest.TestCase):
    """HAMCP-204 M1: the reviewed release script replaces inline Python."""

    TAG = "v2.2.0-rc.1"
    TITLE = "Engineering 2.2.0-rc.1"
    URL = "https://github.invalid/release/v2.2.0-rc.1"

    def run_script(self, *arguments):
        return subprocess.run(
            [sys.executable, "-I", str(RELEASE_SCRIPT_PATH), *arguments],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def write_notes(self, directory):
        notes = Path(directory) / "notes.md"
        notes.write_text("# Notes\n\nCanonical text.\n\n\n", encoding="utf-8")
        body = Path(directory) / "body.md"
        result = self.run_script(
            "notes", str(notes), str(body), "2.2.0-rc.1", "1" * 40, SUMMARY_RELEASE,
            "2026-10-18T00:00:00Z", SUMMARY_BUILT, "linux/amd64,linux/arm64",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return body

    def payload(self, body_path, **changes):
        value = {
            "tag_name": self.TAG,
            "name": self.TITLE,
            "html_url": self.URL,
            "body": body_path.read_text(encoding="utf-8") + "\n",
            "draft": False,
            "prerelease": True,
            "id": 42,
            "published_at": "2026-10-18T00:00:01Z",
        }
        value.update(changes)
        return value

    def verify(self, directory, body, payload, prerelease="true"):
        release = Path(directory) / "release.json"
        release.write_text(json.dumps(payload), encoding="utf-8")
        return self.run_script(
            "verify", str(release), str(body), self.TAG, self.TITLE, self.URL, prerelease
        )

    def test_notes_append_the_exact_publication_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            body = self.write_notes(directory)
            self.assertEqual(
                body.read_bytes().decode("utf-8"),
                "# Notes\n\nCanonical text.\n\n"
                "## Immutable publication identity\n\n"
                f"- Source main commit: `{'1' * 40}`\n"
                f"- Release commit: `{SUMMARY_RELEASE}`\n"
                f"- Version image: `{IMAGE}:2.2.0-rc.1`\n"
                f"- Commit image: `{IMAGE}:sha-{SUMMARY_RELEASE}`\n"
                f"- OCI manifest digest: `{SUMMARY_BUILT}`\n"
                "- Build timestamp: `2026-10-18T00:00:00Z`\n"
                "- Architectures: `linux/amd64,linux/arm64`\n"
                "- SLSA provenance and SBOM attestations: verified\n",
            )

    def test_exact_release_verifies(self):
        with tempfile.TemporaryDirectory() as directory:
            body = self.write_notes(directory)
            result = self.verify(directory, body, self.payload(body))
            self.assertEqual(result.returncode, 0, result.stderr)
            stable = self.verify(
                directory, body, self.payload(body, prerelease=False), prerelease="false"
            )
            self.assertEqual(stable.returncode, 0, stable.stderr)

    def test_each_mismatch_fails_closed(self):
        cases = {
            "tag": {"tag_name": "v2.2.0-rc.2"},
            "title": {"name": "Engineering other"},
            "url": {"html_url": "https://github.invalid/other"},
            "body": {"body": "# Notes\n\nCanonical text.\n"},
            "draft": {"draft": True},
            "prerelease": {"prerelease": False},
            "publication_identity": {"id": "42"},
        }
        with tempfile.TemporaryDirectory() as directory:
            body = self.write_notes(directory)
            for failure, change in cases.items():
                with self.subTest(failure=failure):
                    result = self.verify(directory, body, self.payload(body, **change))
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(
                        result.stderr.strip(),
                        f"GitHub Release verification failed: {failure}",
                    )
            missing = self.payload(body)
            del missing["published_at"]
            result = self.verify(directory, body, missing)
            self.assertEqual(result.returncode, 1)
            self.assertIn("publication_identity", result.stderr)
            result = self.verify(directory, body, [self.payload(body)])
            self.assertEqual(result.returncode, 1)
            self.assertIn("tag, title, url, body, draft", result.stderr)

    def test_invalid_prerelease_argument_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            body = self.write_notes(directory)
            result = self.verify(directory, body, self.payload(body), prerelease="yes")
            self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
