"""HAMCP-586: the Core evidence source reads retry 429 and 5xx. Offline.

``scripts/core_evidence_sources.py`` fetches the Core archive with curl and
reads ghcr.io with ``_get``. #611's CI failed on one codeload HTTP 429 in
``prepare``. The class is both public reads of that script:

* curl retries 408, 429 and 5xx itself (``--retry``); Python's timeout must
  outlive every attempt and every delay, or it kills curl mid-retry.
* ``_get`` retries only a transient network failure (a timeout, a reset or
  refused connection, a temporary DNS failure), HTTP 429 and 5xx, with fixed
  delays. Any other 4xx, a TLS or certificate failure, any other network
  failure and an out-of-bound body fail at once. The per-attempt timeout and
  the 2 MiB bound are unchanged.

No network: curl and urlopen are replaced. Synthetic values only.
"""

from __future__ import annotations

import io
from pathlib import Path
import socket
import ssl
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import core_evidence_sources as source  # noqa: E402

COMMIT = "a" * 40
TREE = "b" * 40
BOUND = 2 * 1024 * 1024
URL = "https://ghcr.io/v2/home-assistant/home-assistant/manifests/2026.10.3"


class Stop(Exception):
    pass


def _github(endpoint, *, optional=False):
    if "/git/ref/tags/" in endpoint:
        return {"object": {"type": "commit", "sha": COMMIT}}
    return {"sha": COMMIT, "tree": {"sha": TREE}, "verification": {"verified": True}}


class CurlRetryTests(unittest.TestCase):
    def curl_call(self):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            raise Stop

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(source, "github", _github), \
                patch.object(source.subprocess, "run", run):
            with self.assertRaises(Stop):
                source.source("2026.10.3", directory)
        self.assertEqual(len(calls), 1)
        return calls[0]

    @staticmethod
    def option(argv, name):
        return int(argv[argv.index(name) + 1])

    def test_curl_retries_with_fixed_bounded_options(self):
        argv, kwargs = self.curl_call()
        self.assertEqual(argv[0], "curl")
        self.assertIn("--fail", argv)
        self.assertEqual(self.option(argv, "--max-time"), 180)
        self.assertEqual(self.option(argv, "--retry"), 3)
        self.assertEqual(self.option(argv, "--retry-delay"), 15)
        self.assertEqual(self.option(argv, "--retry-max-time"), 170)
        self.assertEqual(self.option(argv, "--max-filesize"), 134217728)
        # Only the documented 408/429/5xx retry: never every error, and no
        # retry on a refused connection.
        self.assertNotIn("--retry-all-errors", argv)
        self.assertNotIn("--retry-connrefused", argv)
        self.assertIn(f"https://codeload.github.com/home-assistant/core/tar.gz/{COMMIT}", argv)
        self.assertIs(kwargs["check"], True)

    def test_the_python_timeout_outlives_every_curl_attempt_and_delay(self):
        argv, kwargs = self.curl_call()
        retries = self.option(argv, "--retry")
        attempts = retries + 1
        floor = attempts * self.option(argv, "--max-time") + retries * self.option(argv, "--retry-delay")
        self.assertGreater(kwargs["timeout"], floor)
        # Still bounded: a stalled curl cannot hold the job open without limit.
        self.assertLessEqual(kwargs["timeout"], floor + 60)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class GetRetryTests(unittest.TestCase):
    def run_get(self, outcomes):
        """Each outcome is bytes (a response) or an exception to raise."""
        attempts, sleeps, reads = [], [], []
        outcomes = list(outcomes)

        def urlopen(request, timeout):
            attempts.append((request.full_url, timeout))
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            response = FakeResponse(outcome)
            read = response.read

            def bounded_read(size=-1):
                reads.append(size)
                return read(size)

            response.read = bounded_read
            return response

        with patch.object(source.urllib.request, "urlopen", urlopen):
            try:
                result = source._get(URL, {"Accept": "synthetic"}, sleep=sleeps.append)
            except Exception as error:  # noqa: BLE001 - the test inspects it
                result = error
        return result, attempts, sleeps, reads

    @staticmethod
    def status(code):
        return urllib.error.HTTPError(URL, code, "synthetic", {}, None)

    def test_a_429_then_success_is_retried_once(self):
        result, attempts, sleeps, _ = self.run_get([self.status(429), b"{}"])
        self.assertEqual(result, b"{}")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(sleeps, [5])

    def test_every_5xx_and_a_transient_network_failure_are_retried(self):
        url_error = urllib.error.URLError
        for failure in (self.status(500), self.status(502), self.status(503), self.status(599),
                        url_error(TimeoutError("synthetic")),
                        url_error(ConnectionResetError("synthetic")),
                        url_error(ConnectionRefusedError("synthetic")),
                        url_error(socket.gaierror(socket.EAI_AGAIN, "synthetic")),
                        # Raised while reading the body, outside urlopen's wrapper.
                        TimeoutError("synthetic read"),
                        ConnectionResetError("synthetic read")):
            with self.subTest(failure=failure):
                result, attempts, sleeps, _ = self.run_get([failure, b"{}"])
                self.assertEqual(result, b"{}")
                self.assertEqual(len(attempts), 2)
                self.assertEqual(sleeps, [5])

    def test_the_attempt_count_and_delays_are_bounded(self):
        result, attempts, sleeps, _ = self.run_get([self.status(503)] * 10)
        self.assertIsInstance(result, urllib.error.HTTPError)
        self.assertEqual(result.code, 503)
        self.assertEqual(len(attempts), 4)
        self.assertEqual(sleeps, [5, 15, 30])

    def test_any_other_4xx_fails_at_once(self):
        for code in (400, 401, 403, 404, 408, 410, 499):
            with self.subTest(code=code):
                result, attempts, sleeps, _ = self.run_get([self.status(code), b"{}"])
                self.assertIsInstance(result, urllib.error.HTTPError)
                self.assertEqual(result.code, code)
                self.assertEqual(len(attempts), 1)
                self.assertEqual(sleeps, [])

    def test_a_tls_or_other_network_failure_fails_at_once(self):
        url_error = urllib.error.URLError
        for failure in (url_error(ssl.SSLError("synthetic")),
                        url_error(ssl.SSLCertVerificationError("synthetic")),
                        url_error(ssl.SSLEOFError("synthetic")),
                        ssl.SSLError("synthetic read"),
                        url_error(socket.gaierror(socket.EAI_NONAME, "synthetic")),
                        url_error(OSError("synthetic")),
                        url_error("synthetic text reason")):
            with self.subTest(failure=failure):
                result, attempts, sleeps, _ = self.run_get([failure, b"{}"])
                self.assertIs(result, failure)
                self.assertEqual(len(attempts), 1)
                self.assertEqual(sleeps, [])

    def test_an_out_of_bound_body_fails_at_once(self):
        for body in (b"", b"x" * (BOUND + 1)):
            with self.subTest(size=len(body)):
                result, attempts, sleeps, _ = self.run_get([body, b"{}"])
                self.assertIsInstance(result, ValueError)
                self.assertEqual(len(attempts), 1)
                self.assertEqual(sleeps, [])

    def test_each_attempt_keeps_the_timeout_and_the_bound(self):
        body = b"y" * BOUND
        result, attempts, _, reads = self.run_get([self.status(503), body])
        self.assertEqual(result, body)
        self.assertEqual([timeout for _url, timeout in attempts], [60, 60])
        self.assertEqual([url for url, _timeout in attempts], [URL, URL])
        self.assertEqual(reads, [BOUND + 1])


if __name__ == "__main__":
    unittest.main()
