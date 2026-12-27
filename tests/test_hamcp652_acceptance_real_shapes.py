"""HAMCP-652, HAMCP-897: the exact-image acceptance on the real reviewed 9.2.0 shapes.

The lane asks a running Engineering image for every read ha-mcp once served and
expects each one refused. These tests derive that list with the script's own
function from the real policy, the real static tool names and the real optional
names; nothing is a fake. The last tests run the script in a fresh isolated
interpreter to prove that a failing check prints its name, bounded observed and
expected values, and no secret.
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


class FormerDelegatedNames(unittest.TestCase):
    """HAMCP-897: the lane must ask for every former name, under the name that was on the wire."""

    def test_the_real_9_2_0_list(self):
        names = acceptance.former_delegated_names(POLICY, OPTIONAL_ON_WIRE, BASE)
        reads = {entry.exposed_name for entry in POLICY.tools if entry.is_read_route}
        # 27 policy reads plus the five optional filesystem tools of the fs-on peer.
        self.assertEqual(len(reads), 27)
        self.assertEqual(OPTIONAL_ON_WIRE, SIBLINGS | {YAML_READER})
        self.assertEqual(len(names), 32)
        self.assertEqual(list(names), sorted(set(names)))
        native_owned = {"ha_config_get_yaml", "ha_get_app", "ha_get_skill_guide", "ha_search"}
        self.assertEqual((reads | OPTIONAL_ON_WIRE) & BASE, native_owned)
        self.assertEqual(
            set(names),
            ((reads | OPTIONAL_ON_WIRE) - native_owned)
            | {f"{acceptance.ALIAS_PREFIX}{name}" for name in native_owned},
        )

    def test_no_name_of_an_engineering_tool_is_ever_asked_for(self):
        for optional in (OPTIONAL_ON_WIRE, frozenset()):
            with self.subTest(optional=sorted(optional)):
                names = acceptance.former_delegated_names(POLICY, optional, BASE)
                self.assertEqual(set(names) & BASE, set())

    def test_the_fs_off_peer_leaves_out_only_the_optional_names(self):
        names = set(acceptance.former_delegated_names(POLICY, OPTIONAL_ON_WIRE, BASE))
        without = set(acceptance.former_delegated_names(POLICY, frozenset(), BASE))
        self.assertEqual(
            names - without, SIBLINGS | {f"{acceptance.ALIAS_PREFIX}{YAML_READER}"}
        )
        self.assertEqual(without - names, set())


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
