"""HAMCP-652: the exact-image acceptance checks, driven on the real reviewed 9.2.0 shapes.

The strict-full lane failed (acceptance_result_not_pass) with no assertion text.
Reading the script against the real 9.2.0 catalog found the cause: with the
optional ``ha_config_get_yaml`` reader retired, ``optional_exposed`` became empty,
so ``prohibited_optional`` (every optional name not exposed) contained the
reader's own name, which is also the Engineering-native tool the lane advertises,
and "a prohibited optional file sibling became callable" fired.

These tests run the real check functions on the real policy, the real static
tool names and the real accounted optional names; nothing is a fake. The last
tests run the script in a fresh isolated interpreter to prove that a failing check
prints its name, bounded observed and expected values, and no secret.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

SPEC = importlib.util.spec_from_file_location(
    "hamcp652_acceptance_real_shapes_module",
    ROOT / "scripts" / "exact_image_read_gateway_acceptance.py",
)
acceptance = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(acceptance)

from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    INTERNAL_ONLY_DELEGATED_READS,
    RETIRED_DELEGATED_READS,
)
from ha_mcp_engineering.tools import ENGINEERING_STATIC_TOOL_NAMES  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    load_reviewed_upstream_release_registry,
)

VERSION = "9.2.0"
POLICY = load_reviewed_upstream_release_registry().by_version[VERSION].policy
BASE = frozenset(ENGINEERING_STATIC_TOOL_NAMES)
YAML_READER = acceptance.upstream_yaml_reader.TOOL_NAME
SIBLINGS = frozenset({"ha_delete_file", "ha_list_files", "ha_read_file", "ha_write_file"})
# What the strict-full peer advertises beyond the stock policy names.
OPTIONAL_ON_WIRE = frozenset(
    name
    for name in acceptance.upstream_yaml_reader.optional_names(VERSION)
    if name not in POLICY.by_name
)


class Surface:
    """The lane's derived expectation for 9.2.0, exactly as inspect_engineering derives it."""

    def __init__(self):
        expectation = acceptance.engineering_expectation(
            acceptance.SERVER_VERSION, current_static_names=BASE
        )
        self.expectation = expectation
        automatic = {entry.exposed_name for entry in POLICY.tools if entry.is_read_route}
        self.retired = acceptance.retired_exposed_names(POLICY, expectation.retired_upstream)
        automatic -= self.retired
        automatic -= acceptance.internal_only_exposed_names(
            POLICY, expectation.internal_only_upstream
        )
        self.automatic = automatic
        self.wire = acceptance.automatic_wire_names(automatic, set(BASE))
        self.exposed, self.prohibited = acceptance.optional_reader_split(
            VERSION, OPTIONAL_ON_WIRE
        )
        self.optional_wire = acceptance.optional_wire_names(self.exposed, set(BASE))

    def names(self):
        return set(BASE) | set(self.wire.values()) | set(self.optional_wire)

    def check(self, names, prohibited=None):
        acceptance.check_advertised_names(
            names,
            base_names=set(BASE),
            automatic_wire=frozenset(self.wire.values()),
            optional_wire=self.optional_wire,
            prohibited_optional=self.prohibited if prohibited is None else prohibited,
            retired=self.retired,
            retired_upstream=self.expectation.retired_upstream,
        )


class RealNinetwoShapes(unittest.TestCase):
    def setUp(self):
        self.surface = Surface()

    def test_the_real_9_2_0_numbers(self):
        # HAMCP-730 (2.17): 9 retired reads matched in 2.16 plus 14 in 2.17 (the 11 gap-row
        # reads, ha_eval_template, ha_get_overview and ha_get_integration); HAMCP-809 (2.19):
        # plus ha_get_app (A2); 2 stay delegated.
        self.assertEqual(len(self.surface.retired), 24)
        self.assertEqual(len(self.surface.automatic), 2)
        self.assertEqual(
            self.surface.retired & set(BASE) | (set(RETIRED_DELEGATED_READS) & set(BASE)),
            {"ha_get_skill_guide", "ha_config_get_yaml", "ha_get_app"},
        )
        self.assertEqual(self.surface.wire, {name: name for name in self.surface.automatic})
        self.assertEqual(OPTIONAL_ON_WIRE, SIBLINGS | {YAML_READER})

    def test_the_optional_split_exposes_nothing_and_prohibits_only_the_file_siblings(self):
        self.assertEqual(self.surface.exposed, frozenset())
        self.assertEqual(self.surface.prohibited, SIBLINGS)
        self.assertNotIn(YAML_READER, self.surface.prohibited)

    def test_the_real_advertised_catalog_passes_every_advertised_name_check(self):
        names = self.surface.names()
        self.assertIn(YAML_READER, names)  # the native tool
        self.assertIn("ha_get_skill_guide", names)  # the native tool
        self.surface.check(names)

    def test_the_defect_regression_the_unfixed_prohibited_set_fails_on_the_native_reader(self):
        # What 350fd157..2f7b388d computed: every optional name not exposed.
        unfixed = frozenset(OPTIONAL_ON_WIRE - self.surface.exposed)
        with self.assertRaises(acceptance.AcceptanceFailure) as raised:
            self.surface.check(self.surface.names(), prohibited=unfixed)
        self.assertEqual(str(raised.exception), "a prohibited optional file sibling became callable")
        self.assertEqual(raised.exception.observed, [YAML_READER])

    def test_every_retired_name_and_alias_and_sibling_is_refused_when_advertised(self):
        names = self.surface.names()
        extras = (
            {name for name in RETIRED_DELEGATED_READS if name not in BASE}
            | {f"{acceptance.ALIAS_PREFIX}{name}" for name in RETIRED_DELEGATED_READS}
            | set(SIBLINGS)
        )
        for extra in sorted(extras):
            with self.subTest(extra=extra):
                with self.assertRaises(acceptance.AcceptanceFailure) as raised:
                    self.surface.check(names | {extra})
                observed = raised.exception.observed
                found = observed["unexpected"] if isinstance(observed, dict) else observed
                self.assertIn(extra, found)

    def test_a_missing_or_unexpected_tool_names_both_sides(self):
        names = self.surface.names()
        with self.assertRaises(acceptance.AcceptanceFailure) as raised:
            self.surface.check(names | {"ha_unreviewed_tool"})
        self.assertEqual(str(raised.exception), "unexpected tool exposed")
        self.assertEqual(raised.exception.observed, {"unexpected": ["ha_unreviewed_tool"]})
        self.assertEqual(raised.exception.expected, {"missing": []})
        with self.assertRaises(acceptance.AcceptanceFailure) as raised:
            self.surface.check(names - {"ha_get_blueprint"})
        self.assertEqual(raised.exception.expected, {"missing": ["ha_get_blueprint"]})

    def test_the_6_read_calls_cover_exactly_the_exposed_set(self):
        calls = {
            name
            for name in {
                **acceptance.DELEGATED_READ_CALLS,
                **acceptance.DELEGATED_READ_CALL_OVERRIDES_BY_VERSION.get(VERSION, {}),
            }
            if name in self.surface.automatic
        }
        errors = {
            expected["tool"]
            for expected in acceptance.UPSTREAM_ERROR_CALLS.values()
            if expected["tool"] in self.surface.automatic
            and (
                expected.get("reviewed_versions") is None
                or VERSION in expected["reviewed_versions"]
            )
        }
        acceptance.require_equal(
            calls | errors, self.surface.automatic, "the harness does not exercise every read"
        )
        self.assertEqual(self.surface.automatic & set(INTERNAL_ONLY_DELEGATED_READS), set())


class RunUsesTheSplit(unittest.TestCase):
    def test_run_passes_the_split_prohibited_set_to_the_engineering_inspection(self):
        source = (ROOT / "scripts" / "exact_image_read_gateway_acceptance.py").read_text(encoding="utf-8")
        self.assertIn("optional_exposed, prohibited_optional = optional_reader_split(", source)
        self.assertIn("prohibited_optional=prohibited_optional,", source)
        self.assertNotIn("prohibited_optional=optional_on_wire - optional_exposed", source)


class BoundedFailureReport(unittest.TestCase):
    def test_require_equal_and_absent_carry_bounded_sorted_values(self):
        with self.assertRaises(acceptance.AcceptanceFailure) as raised:
            acceptance.require_equal({f"tool_{n}" for n in range(200)}, {"a"}, "boundary")
        self.assertEqual(len(raised.exception.observed), acceptance.MAX_OBSERVED_ITEMS)
        self.assertEqual(raised.exception.observed, sorted(raised.exception.observed))
        self.assertEqual(raised.exception.expected, ["a"])
        acceptance.require_equal(3, 3, "equal")
        acceptance.require_absent(set(), "empty")
        with self.assertRaises(acceptance.AcceptanceFailure):
            acceptance.require_absent({"x"}, "present")

    def test_the_failure_line_names_the_check_the_values_and_hides_every_secret(self):
        secret_path = "synthetic-access-secret-value"
        endpoint = f"http://127.0.0.1:18100/{secret_path}/mcp"
        try:
            acceptance.require_equal(
                {"a", endpoint, "x" * 500}, {"b"}, f"dynamic exposure count mismatch {secret_path}"
            )
        except acceptance.AcceptanceFailure as error:
            line = acceptance.failure_line(
                error,
                secrets=(*acceptance.endpoint_secrets(endpoint), "synthetic-token-value"),
            )
        self.assertIn("exact_image_read_gateway_acceptance.py:", line)
        self.assertIn("dynamic exposure count mismatch", line)
        self.assertIn("observed=", line)
        self.assertIn("expected=", line)
        self.assertNotIn(secret_path, line)
        self.assertNotIn("/mcp", line.split("observed=")[0].split("mismatch")[1])
        self.assertLessEqual(len(line), 1800)

    def test_a_secret_longer_than_the_value_cut_is_replaced_whole_before_the_cut(self):
        token = "T" + "".join(chr(97 + n % 26) for n in range(179))  # 180 characters
        segment = "S" * 120
        endpoint = f"http://127.0.0.1:18100/{segment}/mcp"
        secrets = (*acceptance.endpoint_secrets(endpoint), token)
        cases = {
            "token in observed": dict(observed={"token": token}, expected=["x"], message="mismatch"),
            "endpoint segment in observed": dict(observed=[endpoint], expected=["x"], message="mismatch"),
            "token in expected": dict(observed=["x"], expected={"seen": token}, message="mismatch"),
            "token in the message": dict(observed=["x"], expected=["y"], message=f"before {token} after"),
        }
        for name, kwargs in cases.items():
            with self.subTest(case=name):
                try:
                    acceptance.require_equal(
                        kwargs["observed"], kwargs["expected"], kwargs["message"]
                    )
                except acceptance.AcceptanceFailure as error:
                    line = acceptance.failure_line(error, secrets=secrets)
                    artifact = json.dumps(
                        acceptance._bounded_failure_result(error, secrets=secrets)
                    )
                for text in (line, artifact):
                    for secret in (token, segment):
                        for size in (8, 32, 64, 96, len(secret)):
                            self.assertNotIn(secret[:size], text)
                self.assertIn("[redacted]", line)
                self.assertIn("[redacted]", artifact)

    def test_the_result_file_copy_is_redacted_like_the_stderr_line(self):
        secret = "synthetic-access-secret-value"
        try:
            acceptance.require_equal({"url": f"http://h/{secret}/mcp"}, {"url": "x"}, f"m {secret}")
        except acceptance.AcceptanceFailure as error:
            failure = acceptance._bounded_failure_result(error, secrets=(secret,))["failure"]
        self.assertNotIn(secret, json.dumps(failure))
        self.assertIn("[redacted]", failure["observed"]["url"])
        self.assertEqual(failure["message"], "m [redacted]")

    def test_an_execution_failure_prints_only_exception_types(self):
        try:
            raise ConnectionError("http://h/synthetic-access-secret-value/mcp refused")
        except ConnectionError as error:
            line = acceptance.failure_line(error)
        self.assertIn("ConnectionError", line)
        self.assertNotIn("synthetic-access-secret-value", line)

    def test_the_script_prints_the_failing_check_on_a_clean_path_and_writes_the_artifact(self):
        secret_path = "synthetic-access-secret-value"
        with tempfile.TemporaryDirectory(dir=ROOT / ".artifacts" if (ROOT / ".artifacts").is_dir() else None) as tmp:
            output = Path(tmp) / "result.json"
            # An unreachable upstream: the first step fails, which must still print one line.
            dead = f"http://127.0.0.1:9/{secret_path}/mcp"
            completed = subprocess.run(
                [
                    sys.executable, "-I", str(ROOT / "scripts" / "exact_image_read_gateway_acceptance.py"),
                    "--upstream-endpoint", dead,
                    "--configured-upstream-endpoint", dead,
                    "--expected-upstream-version", VERSION,
                    "--engineering-endpoint", dead,
                    "--fixture-stats-url", "http://127.0.0.1:9/stats",
                    "--ha-url", "http://127.0.0.1:9",
                    "--ha-token", "synthetic-token-value",
                    "--output", str(output),
                ],
                cwd=ROOT / "docs", capture_output=True, text=True, timeout=120, check=False,
            )
            self.assertNotEqual(completed.returncode, 0)
            combined = completed.stdout + completed.stderr
            self.assertIn("acceptance check failed at", combined)
            self.assertNotIn(secret_path, combined)
            self.assertNotIn("synthetic-token-value", combined)
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(result["result"], "FAIL")
            self.assertNotIn(secret_path, json.dumps(result))


if __name__ == "__main__":
    unittest.main()
