"""HAMCP-587: a drained rate-limit bucket stays empty under a slow host."""

from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering import routing  # noqa: E402
from ha_mcp_engineering.routing import TokenBucket  # noqa: E402
from tests.support.rate_limit import drain  # noqa: E402

# An assignment that zeroes a bucket's tokens without moving ``last``.
BARE_ZERO = re.compile(r"^\s*[\w.\[\]\"'()]+\.tokens\s*=\s*0(?:\.0*)?\s*(?:#.*)?$")
# Only the drain helper and this sweep's own example lines may zero a bucket.
EXEMPT = frozenset({"support/rate_limit.py", Path(__file__).name})


def bare_zero_offenders(tests_dir):
    """Every bare ``tokens = 0`` line under ``tests_dir``, outside EXEMPT."""

    offenders = []
    for path in sorted(tests_dir.rglob("*.py")):
        if path.relative_to(tests_dir).as_posix() in EXEMPT:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if BARE_ZERO.match(line):
                offenders.append(f"{path.relative_to(tests_dir.parent).as_posix()}:{number}")
    return offenders


class FakeClock:
    def __init__(self):
        self.now = time.monotonic()

    def monotonic(self):
        return self.now


class DrainTests(unittest.TestCase):
    def advance_and_allow(self, prepare, seconds):
        clock = FakeClock()
        with patch.object(routing.time, "monotonic", clock.monotonic):
            bucket = TokenBucket(per_minute=120, burst=20)
            prepare(bucket)
            clock.now += seconds
            return bucket.allow()

    def test_drained_bucket_refuses_after_a_slow_host_delay(self):
        for seconds in (0.0, 0.5, 5.0, 60.0):
            with self.subTest(seconds=seconds):
                self.assertFalse(self.advance_and_allow(drain, seconds))

    def test_bare_zero_refills_after_the_same_delay(self):
        # The defect drain fixes: tokens = 0 alone refills at 2/s.
        def bare(bucket):
            bucket.tokens = 0

        self.assertTrue(self.advance_and_allow(bare, 0.5))

    def test_drain_keeps_refusing_on_repeated_requests(self):
        bucket = drain(TokenBucket(per_minute=120, burst=20))
        self.assertEqual([bucket.allow() for _ in range(5)], [False] * 5)

    def test_no_test_zeroes_a_bucket_without_drain(self):
        self.assertEqual(bare_zero_offenders(ROOT / "tests"), [])

    def test_sweep_exempts_only_the_drain_helper(self):
        # R1-587-01: another module beside the helper, or below it, is swept.
        with tempfile.TemporaryDirectory() as tmp:
            tests_dir = Path(tmp) / "tests"
            files = {
                "support/rate_limit.py": "    bucket.tokens = 0\n",
                Path(__file__).name: "bucket.tokens = 0\n",
                "support/probe.py": "bucket.tokens = 0\n",
                "support/nested/probe.py": "x = 1\nbucket.tokens = 0.0\n",
                "test_probe.py": "gateway.global_bucket.tokens = 0\n",
                "other/rate_limit.py": "bucket.tokens = 0\n",
            }
            for relative, text in files.items():
                (tests_dir / relative).parent.mkdir(parents=True, exist_ok=True)
                (tests_dir / relative).write_text(text, encoding="utf-8")
            self.assertEqual(bare_zero_offenders(tests_dir), [
                "tests/other/rate_limit.py:1", "tests/support/nested/probe.py:2",
                "tests/support/probe.py:1", "tests/test_probe.py:1"])

    def test_sweep_pattern_matches_the_bare_forms(self):
        for line in ("gateway.global_bucket.tokens = 0",
                     "    self.gateway.global_bucket.tokens = 0",
                     "gateway.clients['127.0.0.1'].tokens = 0.0",
                     "bucket.tokens=0  # comment"):
            with self.subTest(line=line):
                self.assertTrue(BARE_ZERO.match(line))
        for line in ("preserved.tokens = 3.5", "self.tokens = []",
                     "bucket.tokens = 0.5", "drain(gateway.global_bucket)"):
            with self.subTest(line=line):
                self.assertFalse(BARE_ZERO.match(line))


if __name__ == "__main__":
    unittest.main()
