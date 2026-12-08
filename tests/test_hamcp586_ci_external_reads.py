"""HAMCP-586: CI's external reads are cached by exact digest and retried, offline.

Two classes, each checked over every instance in ``ci.yml`` and
``core-release-evidence.yml`` (Josh, decision sheet A5/B11: "586 cache +
retries"):

* every codeload.github.com archive read goes through the bounded helper
  ``scripts/github_retry.py download`` with an exact ``--sha256`` and the
  job's exact-key ``actions/cache`` directory, authenticated with the job's
  read-only token on the fetching step only; a cache entry is used only after
  its digest matches, never through a symlink, and a bad entry is replaced;
* every container image pull goes through ``scripts/ci_image_pull.py``, which
  accepts only a digest-pinned ghcr.io reference and retries a bounded number
  of times.

No permission, secret or trigger changes. Docker, gh, the network and the clock
are synthetic here; the token is an unmistakable synthetic string.
"""

import hashlib
import importlib.util
import io
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from tests.test_github_retry import (
    BODY, BODY_SHA, CORE_URL, SYNTHETIC_TOKEN, Clock, FakeOpener, FakeResponse, http_error,
)
from tests.test_signing_workflow_supply_chain import (
    _isolated_run, _sibling_imports, _stdlib_violations,
)


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = {
    "ci.yml": ROOT / ".github/workflows/ci.yml",
    "core-release-evidence.yml": ROOT / ".github/workflows/core-release-evidence.yml",
}


def _load_module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


retry = _load_module("github_retry")
pull = _load_module("ci_image_pull")

# actions/cache v6.1.0, resolved from the release tag (a commit, not an annotated tag).
CACHE_ACTION = "actions/cache@55cc8345863c7cc4c66a329aec7e433d2d1c52a9"
CACHE_PATH = "${{ runner.temp }}/codeload-cache"
CACHE_DIR_ARGUMENT = "$RUNNER_TEMP/codeload-cache"
KEY_PREFIX = "hamcp586-codeload-v1-"
DIGEST = re.compile(r"[0-9a-f]{64}")
PINNED_IMAGE = "ghcr.io/home-assistant/home-assistant:2026.7.2@sha256:" + "1" * 64


def _workflow(name):
    return yaml.safe_load(WORKFLOWS[name].read_text(encoding="utf-8"))


def _commands(run):
    """Shell commands with backslash continuations joined."""
    return re.sub(r"\\\n\s*", " ", run).splitlines()


def _downloads(run):
    """The parsed arguments of every github_retry download in one step."""
    found = []
    for line in _commands(run):
        marker = "python3 -I -S scripts/github_retry.py download"
        if marker not in line:
            continue
        tail = line.split(marker, 1)[1]
        # Only this command; a following `&& ...` is not its argument.
        tail = re.split(r"\s(?:&&|\|\||;)\s", tail)[0]
        words = shlex.split(tail)
        arguments = dict(zip(words[::2], words[1::2]))
        found.append(arguments)
    return found


def _resolve(value, step, job):
    """A "$NAME" digest resolved through the step, then the job, environment."""
    match = re.fullmatch(r"\$\{?([A-Z0-9_]+)\}?", value)
    if match is None:
        return value
    for env in (step.get("env") or {}, job.get("env") or {}):
        if match.group(1) in env:
            return env[match.group(1)]
    return None


def _fetching_steps():
    for name in WORKFLOWS:
        for job_name, job in _workflow(name)["jobs"].items():
            for index, step in enumerate(job.get("steps", [])):
                run = str(step.get("run", ""))
                if "codeload.github.com" in run:
                    yield name, job_name, job, index, step, run


class CodeloadReadClassTests(unittest.TestCase):
    def test_the_class_is_not_empty(self):
        # ci.yml: ha-mcp source, Alarmo, Core, dashboard ha-mcp source.
        # core-release-evidence.yml: lane-group Core, ha-mcp source, Alarmo, Core.
        counted = {}
        for name, _job_name, _job, _index, _step, run in _fetching_steps():
            counted[name] = counted.get(name, 0) + len(_downloads(run))
        self.assertEqual(counted, {"ci.yml": 4, "core-release-evidence.yml": 4})

    def test_every_codeload_read_is_the_bounded_helper_with_a_pin_and_the_cache(self):
        for name, job_name, job, _index, step, run in _fetching_steps():
            with self.subTest(workflow=name, job=job_name, step=step.get("name")):
                self.assertNotRegex(run, r"\b(?:curl|wget)\b")
                downloads = _downloads(run)
                urls = re.findall(r"https://codeload\.github\.com/[^\s'\"]+", run)
                self.assertEqual(sorted(urls), sorted(d["--url"] for d in downloads))
                for arguments in downloads:
                    self.assertEqual(set(arguments), {"--url", "--output", "--sha256", "--cache-dir"})
                    self.assertEqual(arguments["--cache-dir"], CACHE_DIR_ARGUMENT)
                    pin = _resolve(arguments["--sha256"], step, job)
                    self.assertIsNotNone(pin, arguments["--sha256"])
                    self.assertTrue(DIGEST.fullmatch(pin) or re.fullmatch(
                        r"\$\{\{ matrix\.[a-z_]+_sha256 \}\}", pin), pin)

    def test_the_token_is_the_read_only_job_token_on_fetching_steps_only(self):
        for name in WORKFLOWS:
            workflow = _workflow(name)
            self.assertNotIn("GH_TOKEN", workflow.get("env") or {})
            for job_name, job in workflow["jobs"].items():
                # Pre-existing: only the core-release-evidence handoff job.
                expected_job = name == "core-release-evidence.yml" and job_name == "handoff"
                self.assertEqual("GH_TOKEN" in (job.get("env") or {}), expected_job, job_name)
                for step in job.get("steps", []):
                    env = step.get("env") or {}
                    fetching = bool(_downloads(str(step.get("run", ""))))
                    # Pre-existing: the prepare job's source comparison.
                    other = (name, job_name, step.get("name")) == (
                        "core-release-evidence.yml", "prepare", "Detect and compare exact sources")
                    with self.subTest(workflow=name, job=job_name, step=step.get("name")):
                        self.assertEqual("GH_TOKEN" in env, fetching or other)
                        if fetching:
                            self.assertEqual(env["GH_TOKEN"], "${{ github.token }}")

    def test_each_fetching_job_restores_one_exact_key_cache_before_its_first_read(self):
        fetching = {}
        for name, job_name, job, index, step, run in _fetching_steps():
            entry = fetching.setdefault((name, job_name), {"job": job, "first": index, "pins": set()})
            for arguments in _downloads(run):
                entry["pins"].add(_resolve(arguments["--sha256"], step, job))
        self.assertEqual(sorted(fetching), [
            ("ci.yml", "dashboard-disposable"), ("ci.yml", "real-ha-contract-tests"),
            ("core-release-evidence.yml", "lane-groups"), ("core-release-evidence.yml", "lanes")])
        for (name, job_name), entry in sorted(fetching.items()):
            steps = entry["job"]["steps"]
            caches = [index for index, step in enumerate(steps) if "actions/cache" in str(step.get("uses", ""))]
            with self.subTest(workflow=name, job=job_name):
                self.assertEqual(len(caches), 1)
                cache = steps[caches[0]]
                self.assertEqual(cache["uses"], CACHE_ACTION)
                self.assertLess(caches[0], entry["first"])
                self.assertEqual(set(cache), {"name", "uses", "with"})
                # One exact key; no restore-keys prefix fallback, no other path.
                self.assertEqual(set(cache["with"]), {"path", "key"})
                self.assertEqual(cache["with"]["path"], CACHE_PATH)
                key = cache["with"]["key"]
                self.assertTrue(key.startswith(KEY_PREFIX), key)
                # A new pin changes the key, so the new archive is saved.
                for pin in entry["pins"]:
                    self.assertIn(pin, key)

    def test_no_other_job_uses_the_cache_action(self):
        for name in WORKFLOWS:
            for job_name, job in _workflow(name)["jobs"].items():
                uses = [str(step.get("uses", "")) for step in job.get("steps", [])]
                if job_name not in {"dashboard-disposable", "real-ha-contract-tests", "lane-groups", "lanes"}:
                    with self.subTest(workflow=name, job=job_name):
                        self.assertFalse(any("actions/cache" in value for value in uses))

    def test_permissions_and_triggers_are_unchanged(self):
        ci = _workflow("ci.yml")
        evidence = _workflow("core-release-evidence.yml")
        self.assertEqual(sorted(ci[True]), ["pull_request", "schedule", "workflow_call", "workflow_dispatch"])
        self.assertEqual(sorted(evidence[True]), ["pull_request", "schedule", "workflow_dispatch"])
        self.assertEqual(ci["permissions"], {"contents": "read"})
        self.assertEqual(evidence["permissions"], {"contents": "read"})
        self.assertEqual({name: job.get("permissions") for name, job in ci["jobs"].items()
                          if "permissions" in job}, {})
        self.assertEqual({name: job.get("permissions") for name, job in evidence["jobs"].items()}, {
            "prepare": {"contents": "read", "actions": "read"}, "attempt": {},
            "refusal": {"contents": "read"}, "lane-groups": {"contents": "read"},
            # HAMCP-656 (D18): the handoff dispatches nothing, so it drops actions: write.
            "lanes": {"contents": "read"}, "handoff": {"contents": "write"}})

    def test_every_action_reference_in_both_workflows_is_a_full_commit(self):
        for name in WORKFLOWS:
            for job_name, job in _workflow(name)["jobs"].items():
                for step in job.get("steps", []):
                    if "uses" in step:
                        with self.subTest(workflow=name, job=job_name, uses=step["uses"]):
                            self.assertRegex(step["uses"], r"^[a-z-]+/[a-z-]+@[0-9a-f]{40}$")


class ImagePullClassTests(unittest.TestCase):
    def test_every_image_pull_is_the_bounded_helper(self):
        helper = re.compile(r'^\s*python3 -I -S scripts/ci_image_pull\.py "\$([A-Z_]+)"$')
        counted = {}
        for name in WORKFLOWS:
            for job_name, job in _workflow(name)["jobs"].items():
                for step in job.get("steps", []):
                    for line in _commands(str(step.get("run", ""))):
                        with self.subTest(workflow=name, job=job_name, line=line):
                            self.assertNotRegex(line, r"\bdocker\s+(?:image\s+)?pull\b")
                        match = helper.match(line)
                        if match:
                            counted[name] = counted.get(name, 0) + 1
                            image = _resolve("$" + match.group(1), step, job)
                            self.assertTrue(
                                image.startswith("${{ matrix.") or pull.REFERENCE.fullmatch(image), image)
        self.assertEqual(counted, {"ci.yml": 3, "core-release-evidence.yml": 3})


class CachedDownloadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cache = self.root / "codeload-cache"
        self.output = self.root / "work" / "core.tar.gz"
        self.output.parent.mkdir()
        self.entry = self.cache / f"{BODY_SHA}-{hashlib.sha256(CORE_URL.encode()).hexdigest()[:16]}.tar.gz"
        self.clock = Clock()

    def fetch(self, opener, sha256=BODY_SHA, url=CORE_URL, token=SYNTHETIC_TOKEN):
        return retry.cached_download(url, self.output, token, sha256, self.cache, opener,
                                     **self.clock.bounds())

    def test_a_miss_downloads_verifies_and_stores_the_exact_bytes(self):
        opener = FakeOpener(http_error(503), FakeResponse())
        result = self.fetch(opener)
        self.assertEqual(result, {"bytes": len(BODY), "sha256": BODY_SHA, "cache": "stored"})
        self.assertEqual(self.output.read_bytes(), BODY)
        self.assertEqual(self.entry.read_bytes(), BODY)
        self.assertEqual(sorted(p.name for p in self.cache.iterdir()), [self.entry.name])
        self.assertEqual(len(opener.requests), 2)

    def test_a_verified_hit_makes_no_request(self):
        self.cache.mkdir()
        self.entry.write_bytes(BODY)
        opener = FakeOpener()
        self.assertEqual(self.fetch(opener), {"bytes": len(BODY), "sha256": BODY_SHA, "cache": "hit"})
        self.assertEqual(self.output.read_bytes(), BODY)
        self.assertEqual(opener.requests, [])
        self.assertEqual(sorted(p.name for p in self.output.parent.iterdir()), ["core.tar.gz"])

    def test_a_tampered_entry_is_never_used_and_is_replaced(self):
        self.cache.mkdir()
        self.entry.write_bytes(b"tampered cache bytes")
        opener = FakeOpener(FakeResponse())
        self.assertEqual(self.fetch(opener)["cache"], "stored")
        self.assertEqual(self.output.read_bytes(), BODY)
        self.assertEqual(self.entry.read_bytes(), BODY)
        self.assertEqual(len(opener.requests), 1)
        # The rejected copy leaves no partial file beside the output.
        self.assertEqual(sorted(p.name for p in self.output.parent.iterdir()), ["core.tar.gz"])

    def test_an_entry_stored_through_one_url_form_is_not_a_hit_for_another(self):
        # #611 r1 F1: the Core probe tries legacy.tar.gz, then tar.gz, with one
        # pin. A tar.gz store must not answer the legacy URL from the cache.
        self.assertEqual(self.fetch(FakeOpener(FakeResponse()))["cache"], "stored")
        legacy = CORE_URL.replace("/tar.gz/", "/legacy.tar.gz/")
        self.assertNotEqual(legacy, CORE_URL)
        opener = FakeOpener(FakeResponse(b"synthetic legacy-form bytes"))
        with self.assertRaises(retry.GitHubReadError):
            self.fetch(opener, url=legacy)
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(opener.requests[0][0].full_url, legacy)
        # The form that produced the bytes is still a hit.
        hit = FakeOpener()
        self.assertEqual(self.fetch(hit)["cache"], "hit")
        self.assertEqual(hit.requests, [])
        self.assertEqual(sorted(p.name for p in self.cache.iterdir()), [self.entry.name])

    def test_a_digest_only_entry_from_an_earlier_format_is_never_a_hit(self):
        # A file named only by the digest is not this URL's entry: it is never
        # read, and the archive is downloaded and checked against the pin.
        self.cache.mkdir()
        old_format = self.cache / f"{BODY_SHA}.tar.gz"
        old_format.write_bytes(BODY)
        opener = FakeOpener(FakeResponse())
        self.assertEqual(self.fetch(opener)["cache"], "stored")
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(self.output.read_bytes(), BODY)
        self.assertEqual(self.entry.read_bytes(), BODY)

    def test_every_hit_checks_the_digest(self):
        self.cache.mkdir()
        self.entry.write_bytes(BODY)
        checked = []
        restore = retry.restore_cached

        def recording(entry, output, sha256):
            checked.append((entry, sha256))
            return restore(entry, output, sha256)

        with patch.object(retry, "restore_cached", recording):
            self.assertEqual(self.fetch(FakeOpener())["cache"], "hit")
        self.assertEqual(checked, [(self.entry, BODY_SHA)])

    def test_a_directory_entry_is_a_miss(self):
        self.entry.mkdir(parents=True)
        opener = FakeOpener(FakeResponse())
        # Not a regular file: never read, and it cannot be replaced either.
        self.assertEqual(self.fetch(opener)["cache"], "store_failed")
        self.assertEqual(self.output.read_bytes(), BODY)
        self.assertEqual(len(opener.requests), 1)
        self.assertTrue(self.entry.is_dir())

    def test_an_oversized_entry_is_refused_before_any_copy(self):
        self.cache.mkdir()
        self.entry.write_bytes(BODY)

        def no_copy(*_args, **_kwargs):
            raise AssertionError("an oversized entry was copied")

        with patch.object(retry, "DOWNLOAD_BOUND", len(BODY) - 1), \
                patch.object(retry.tempfile, "mkstemp", no_copy):
            self.assertIsNone(retry.restore_cached(self.entry, self.output, BODY_SHA))
        self.assertFalse(self.entry.exists())
        self.assertFalse(self.output.exists())

    def test_an_entry_that_grows_after_its_check_is_a_miss(self):
        self.cache.mkdir()
        self.entry.write_bytes(BODY)
        real_fstat = os.fstat

        def stale_fstat(descriptor):
            # The size seen at the check, before the file grew.
            info = list(real_fstat(descriptor))
            info[6] = 0
            return os.stat_result(info)

        with patch.object(retry, "DOWNLOAD_BOUND", len(BODY) - 1), \
                patch.object(retry.os, "fstat", stale_fstat):
            self.assertIsNone(retry.restore_cached(self.entry, self.output, BODY_SHA))
        self.assertFalse(self.entry.exists())
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_a_symlinked_entry_is_not_followed(self):
        self.cache.mkdir()
        target = self.root / "outside.tar.gz"
        target.write_bytes(BODY)
        self.entry.symlink_to(target)
        opener = FakeOpener(FakeResponse())
        self.assertEqual(self.fetch(opener)["cache"], "stored")
        self.assertEqual(len(opener.requests), 1)
        self.assertFalse(self.entry.is_symlink())
        self.assertEqual(target.read_bytes(), BODY)

    def test_an_oversized_entry_is_a_miss(self):
        self.cache.mkdir()
        self.entry.write_bytes(BODY)
        opener = FakeOpener(FakeResponse())
        with patch.object(retry, "DOWNLOAD_BOUND", len(BODY) - 1):
            with self.assertRaises(retry.GitHubReadError) as caught:
                self.fetch(opener)
        # The download is bounded the same way and fails closed.
        self.assertEqual(caught.exception.status, "response_too_large")
        self.assertEqual(len(opener.requests), 1)
        self.assertFalse(self.output.exists())

    def test_a_cache_needs_an_exact_pin_and_an_allowed_url(self):
        opener = FakeOpener(FakeResponse())
        for sha256, url, reason in ((None, CORE_URL, "cache_pin_missing"),
                                    ("A" * 64, CORE_URL, "cache_pin_missing"),
                                    (BODY_SHA, CORE_URL.replace("codeload", "evil"), "download_url_not_allowed")):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(ValueError, reason):
                    self.fetch(opener, sha256=sha256, url=url)
        self.assertEqual(opener.requests, [])
        self.assertFalse(self.cache.exists())

    def test_the_plain_download_still_checks_the_url(self):
        opener = FakeOpener(FakeResponse())
        with self.assertRaisesRegex(ValueError, "download_url_not_allowed"):
            retry.download(CORE_URL.replace("codeload", "evil"), self.output, SYNTHETIC_TOKEN,
                           BODY_SHA, opener, **self.clock.bounds())
        self.assertEqual(opener.requests, [])
        self.assertFalse(self.output.exists())

    def test_a_hit_still_checks_the_url(self):
        self.cache.mkdir()
        self.entry.write_bytes(BODY)
        with self.assertRaisesRegex(ValueError, "download_url_not_allowed"):
            self.fetch(FakeOpener(), url=CORE_URL.replace("https:", "http:"))
        self.assertFalse(self.output.exists())

    def test_a_failed_download_stores_nothing_and_leaves_no_output(self):
        self.output.write_bytes(b"stale")
        opener = FakeOpener(FakeResponse(b"wrong bytes"))
        with self.assertRaises(retry.GitHubReadError) as caught:
            self.fetch(opener)
        self.assertEqual(caught.exception.status, "sha256_mismatch")
        self.assertFalse(self.output.exists())
        self.assertFalse(self.cache.exists() and any(self.cache.iterdir()))

    def test_a_store_failure_keeps_the_verified_output(self):
        real_replace = os.replace

        def replace(source, destination):
            if Path(destination).parent == self.cache:
                raise PermissionError("synthetic")
            return real_replace(source, destination)

        opener = FakeOpener(FakeResponse())
        with patch.object(retry.os, "replace", replace):
            result = self.fetch(opener)
        self.assertEqual(result, {"bytes": len(BODY), "sha256": BODY_SHA, "cache": "store_failed"})
        self.assertEqual(self.output.read_bytes(), BODY)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_main_reports_the_cache_outcome_and_never_the_token(self):
        self.cache.mkdir()
        self.entry.write_bytes(BODY)
        stdout, stderr = io.BytesIO(), io.StringIO()
        code = retry.main(["download", "--url", CORE_URL, "--output", str(self.output),
                           "--sha256", BODY_SHA, "--cache-dir", str(self.cache)],
                          {"GH_TOKEN": SYNTHETIC_TOKEN}, stdout, stderr)
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(stdout.getvalue(),
                         b'{"bytes": %d, "cache": "hit", "sha256": "%s"}\n' % (len(BODY), BODY_SHA.encode()))
        self.assertNotIn(SYNTHETIC_TOKEN, stderr.getvalue())
        stdout, stderr = io.BytesIO(), io.StringIO()
        code = retry.main(["download", "--url", CORE_URL, "--output", str(self.output),
                           "--cache-dir", str(self.cache)], {"GH_TOKEN": SYNTHETIC_TOKEN}, stdout, stderr)
        self.assertEqual((code, stderr.getvalue()), (1, "GitHub read refused: cache_pin_missing\n"))

    def test_without_a_cache_directory_the_download_result_is_unchanged(self):
        stdout, stderr = io.BytesIO(), io.StringIO()
        with patch.object(retry, "default_opener", lambda: FakeOpener(FakeResponse())):
            code = retry.main(["download", "--url", CORE_URL, "--output", str(self.output),
                               "--sha256", BODY_SHA], {"GH_TOKEN": SYNTHETIC_TOKEN}, stdout, stderr)
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(stdout.getvalue(),
                         b'{"bytes": %d, "sha256": "%s"}\n' % (len(BODY), BODY_SHA.encode()))


class Runner:
    """Stands in for ``subprocess.run`` of ``docker pull``."""

    def __init__(self, clock, *outcomes):
        self.clock = clock
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append((args, kwargs))
        outcome = self.outcomes.pop(0)
        if outcome == "timeout":
            self.clock.now += kwargs["timeout"]
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if isinstance(outcome, BaseException):
            raise outcome
        self.clock.now += 5
        return subprocess.CompletedProcess(args, outcome)


class ImagePullTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.stderr = io.StringIO()

    def pull(self, runner, reference=PINNED_IMAGE):
        return pull.pull(reference, run=runner, clock=self.clock, sleep=self.clock.sleep, stderr=self.stderr)

    def test_a_first_success_pulls_once(self):
        runner = Runner(self.clock, 0)
        self.assertEqual(self.pull(runner), 1)
        args, kwargs = runner.calls[0]
        self.assertEqual(args, ["docker", "pull", PINNED_IMAGE])
        self.assertEqual(kwargs["timeout"], pull.ATTEMPT_TIMEOUT_SECONDS)
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(self.clock.sleeps, [])

    def test_a_transient_failure_is_retried_with_backoff(self):
        runner = Runner(self.clock, 1, "timeout", 0)
        self.assertEqual(self.pull(runner), 3)
        self.assertEqual(self.clock.sleeps, list(pull.DELAYS_SECONDS[:2]))
        self.assertIn("attempt 1/4 failed (exit 1)", self.stderr.getvalue())
        self.assertIn("attempt 2/4 failed (timeout)", self.stderr.getvalue())

    def test_the_attempts_are_bounded(self):
        runner = Runner(self.clock, 1, 1, 1, 1, 0)
        with self.assertRaises(pull.PullFailed) as caught:
            self.pull(runner)
        self.assertEqual((caught.exception.attempts, caught.exception.last), (4, "exit 1"))
        self.assertEqual(len(runner.calls), pull.MAX_ATTEMPTS)

    def test_the_total_time_is_bounded(self):
        runner = Runner(self.clock, *["timeout"] * 4)
        with self.assertRaises(pull.PullFailed):
            self.pull(runner)
        self.assertLessEqual(self.clock.now, pull.MAX_TOTAL_SECONDS)
        for _args, kwargs in runner.calls:
            self.assertGreaterEqual(kwargs["timeout"], pull.MIN_ATTEMPT_SECONDS)

    def test_a_missing_docker_is_not_retried(self):
        runner = Runner(self.clock, FileNotFoundError("docker"))
        with self.assertRaises(pull.PullFailed) as caught:
            self.pull(runner)
        self.assertEqual((caught.exception.attempts, caught.exception.last), (1, "docker_unavailable"))

    def test_only_a_digest_pinned_ghcr_reference_is_pulled(self):
        digest = "@sha256:" + "a" * 64
        refused = [
            "ghcr.io/home-assistant/home-assistant:2026.7.2",
            "ghcr.io/home-assistant/home-assistant@sha256:" + "a" * 63,
            "ghcr.io/home-assistant/home-assistant@sha256:" + "A" * 64,
            "docker.io/library/python" + digest,
            "home-assistant" + digest,
            "--help",
            "-q ghcr.io/x/y" + digest,
            "ghcr.io/x/y" + digest + " --all-tags",
            "ghcr.io/x/y" + digest + "\n",
            "ghcr.io/../y" + digest,
        ]
        for reference in refused:
            with self.subTest(reference=reference):
                runner = Runner(self.clock)
                with self.assertRaisesRegex(ValueError, "image_reference_not_pinned"):
                    self.pull(runner, reference)
                self.assertEqual(runner.calls, [])
        for reference in ("ghcr.io/x/y" + digest, "ghcr.io/home-assistant/aarch64-hassio:1.2.3" + digest):
            with self.subTest(reference=reference):
                self.assertEqual(self.pull(Runner(self.clock, 0), reference), 1)

    def test_a_reference_that_is_not_text_is_refused(self):
        for reference in (None, PINNED_IMAGE.encode(), ["ghcr.io/x/y"]):
            with self.subTest(reference=reference):
                runner = Runner(self.clock)
                with self.assertRaisesRegex(ValueError, "image_reference_not_pinned"):
                    self.pull(runner, reference)
                self.assertEqual(runner.calls, [])

    def test_main_reports_without_a_traceback(self):
        stderr = io.StringIO()
        self.assertEqual(pull.main(["ghcr.io/x/y:latest"], stderr=stderr), 1)
        self.assertEqual(stderr.getvalue(), "image pull refused: image_reference_not_pinned\n")


class IsolatedHelperTests(unittest.TestCase):
    def test_the_pull_helper_is_stdlib_only_and_runs_isolated(self):
        helper = ROOT / "scripts" / "ci_image_pull.py"
        self.assertEqual(_stdlib_violations(helper), [])
        self.assertEqual(_sibling_imports(helper), set())
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / helper.name
            script.write_bytes(helper.read_bytes())
            result = _isolated_run(script, "--help")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("usage:", result.stdout)

    def test_the_retry_helper_still_passes_its_backstop(self):
        helper = ROOT / "scripts" / "github_retry.py"
        self.assertEqual(_stdlib_violations(helper), [])
        self.assertEqual(_sibling_imports(helper), set())


if __name__ == "__main__":
    unittest.main()
