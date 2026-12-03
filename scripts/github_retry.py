"""Bounded, authenticated GitHub reads for CI (HAMCP-221).

Self-contained and standard-library only, so it runs as ``python3 -I -S``.
One retry policy serves two read-only transports:

* ``download`` fetches one exact-commit codeload.github.com archive over
  HTTPS (TLS 1.2 or newer, no redirects) with the job's ``GITHUB_TOKEN``
  (exported as ``GH_TOKEN``), streams it to a temporary file, checks an
  optional exact SHA-256 and only then moves it into place.  Off GitHub
  Actions only (``GITHUB_ACTIONS`` not ``true``), with no ``GH_TOKEN`` and an
  explicit ``CORE_EVIDENCE_HOST_MODE=local``, the same public archive is
  fetched tokenless, and then only against a required pinned SHA-256
  (HAMCP-309).  The mode is logged; with a token present nothing changes.
  With ``--cache-dir`` (HAMCP-586) the exact pin is required: an entry named
  by that digest and the URL is used only when it is a regular file (never
  through a symlink) whose bytes match, and then no request is made; anything
  else is discarded and downloaded as before, and the verified archive is
  stored.
* ``api-get`` runs one repository-relative ``gh api`` GET (gh authenticates
  with ``GH_TOKEN``); ``--include`` exposes the HTTP status and Retry-After.

Only HTTP 429, HTTP 5xx and transient network failures are retried, at most
``MAX_ATTEMPTS`` times within ``MAX_TOTAL_SECONDS``, honoring Retry-After and
otherwise backing off exponentially with jitter; no wait, jitter included,
exceeds ``RETRY_AFTER_CAP_SECONDS``. Each attempt gets only the time left, and
an archive download holds one absolute deadline across resolution,
connection, handshake, headers and body. Every other status (401, 403, 404,
any redirect or other 4xx), every TLS failure, an unrecognized gh transport
failure, a malformed or oversized response and a digest mismatch fail
immediately.
Failure messages name only the host and the last status; the token is never
printed, logged or written.
"""

import argparse
import email.utils
import hashlib
import http.client
import json
import os
from pathlib import Path
import random
import re
import shutil
import socket
import stat
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


MAX_ATTEMPTS = 5
MAX_TOTAL_SECONDS = 180.0
BASE_DELAY_SECONDS = 2.0
MAX_DELAY_SECONDS = 30.0
RETRY_AFTER_CAP_SECONDS = 60.0
GH_ATTEMPT_TIMEOUT_SECONDS = 30.0
MIN_ATTEMPT_SECONDS = 1.0
HEADER_BOUND = 65536
GH_DIAGNOSTIC_BOUND = 4096
GH_TLS_FAILURE = re.compile(rb"tls|ssl|x509|certificate", re.IGNORECASE)
GH_TRANSIENT_FAILURE = re.compile(
    rb"dial tcp|i/o timeout|context deadline exceeded|timeout awaiting response headers"
    rb"|client\.timeout exceeded|connection refused", re.IGNORECASE)
UNAVAILABLE_STATUSES = frozenset({"network", "timeout", "gh_unavailable"})


class GitHubReadError(Exception):
    """A read that failed closed; ``str()`` names only the host and status."""

    def __init__(self, host, status, attempts, exhausted):
        self.host = host
        self.status = status
        self.attempts = attempts
        self.exhausted = exhausted
        self.category = ("github_read_unavailable" if status in UNAVAILABLE_STATUSES
                         else "github_read_failed")
        reason = "retry bound reached" if exhausted else "not retried"
        super().__init__(f"GitHub read failed: host {host}, last status {status}, "
                         f"{attempts} attempt(s), {reason}")


class RetryableRead(Exception):
    def __init__(self, status, retry_after=None):
        super().__init__(status)
        self.status = status
        self.retry_after = retry_after


class FinalRead(Exception):
    def __init__(self, status):
        super().__init__(status)
        self.status = status


def retryable_status(status):
    return type(status) is int and (status == 429 or 500 <= status <= 599)


def http_outcome(status, retry_after):
    # Callers return the body for HTTP 200; every other status raises here.
    if retryable_status(status):
        raise RetryableRead(status, retry_after)
    raise FinalRead(status)


def retry_after_seconds(value, now):
    """Parse Retry-After as delta-seconds or an HTTP-date; None if unusable."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,10}", value):
        return float(int(value))
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when is None or when.tzinfo is None:
        return None
    return max(0.0, when.timestamp() - now)


def backoff_delay(attempt, retry_after, jitter):
    """Seconds to wait before the next attempt; ``jitter`` is in [0, 1)."""
    if retry_after is not None:
        # Honor the server's request; the final, jittered wait never exceeds the cap.
        return min(RETRY_AFTER_CAP_SECONDS, retry_after + jitter)
    exponential = min(MAX_DELAY_SECONDS, BASE_DELAY_SECONDS * 2 ** (attempt - 1))
    return exponential * (0.5 + jitter / 2)


def bounded_retry(attempt_read, host, clock=None, sleep=None, jitter=None, wall=None):
    """Return ``attempt_read(remaining_seconds)`` under the shared bound."""
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    jitter, wall = jitter or random.random, wall or time.time
    start = clock()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        remaining = MAX_TOTAL_SECONDS - (clock() - start)
        try:
            return attempt_read(remaining)
        except FinalRead as exc:
            raise GitHubReadError(host, exc.status, attempt, False) from None
        except RetryableRead as exc:
            delay = backoff_delay(attempt, retry_after_seconds(exc.retry_after, wall()), jitter())
            # No attempt starts unless it can have MIN_ATTEMPT_SECONDS before the
            # total bound; each attempt is limited to the time that remains.
            if (attempt == MAX_ATTEMPTS
                    or clock() - start + delay + MIN_ATTEMPT_SECONDS > MAX_TOTAL_SECONDS):
                raise GitHubReadError(host, exc.status, attempt, True) from None
            sleep(delay)
    raise AssertionError("unreachable")


def parse_included(raw):
    """Split ``gh api --include`` output into status, lowercase headers, body."""
    end = raw.find(b"\n")
    if end < 0 or end > HEADER_BOUND:
        raise FinalRead("malformed_response")
    match = re.fullmatch(rb"HTTP/[0-9.]{1,3} ([0-9]{3})(?: [^\r\n]*)?\r?", raw[:end])
    if match is None:
        raise FinalRead("malformed_response")
    headers = {}
    position = end + 1
    while True:
        end = raw.find(b"\n", position)
        if end < 0 or end > HEADER_BOUND:
            raise FinalRead("malformed_response")
        line = raw[position:end].rstrip(b"\r")
        position = end + 1
        if not line:
            return int(match.group(1)), headers, raw[position:]
        name, separator, value = line.partition(b":")
        if not separator:
            raise FinalRead("malformed_response")
        headers[name.strip().lower().decode("latin-1")] = value.strip().decode("latin-1")


def gh_transport_failure(diagnostic):
    # gh names a failure that produced no response only on standard error,
    # which is classified here and never exported. Every TLS failure is final;
    # only a recognized connection or timeout failure is retried; anything else
    # (an EOF or reset, which could be mid-handshake) fails closed.
    if GH_TLS_FAILURE.search(diagnostic):
        return FinalRead("tls_failed")
    if GH_TRANSIENT_FAILURE.search(diagnostic):
        return RetryableRead("network")
    return FinalRead("transport_failed")


def gh_read_attempt(route, max_bytes, timeout, run=None):
    # The route is repository-relative and GET-only; gh authenticates with
    # GH_TOKEN. Neither gh diagnostics nor response text is exported.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as diagnostics:
        try:
            result = (run or subprocess.run)(
                ["gh", "api", route, "--include", "--hostname", "github.com",
                 "--method", "GET", "-H", "Accept: application/vnd.github+json"],
                stdout=output, stderr=diagnostics,
                timeout=min(GH_ATTEMPT_TIMEOUT_SECONDS, timeout), check=False,
            )
        except subprocess.TimeoutExpired:
            raise RetryableRead("timeout") from None
        except OSError:
            raise FinalRead("gh_unavailable") from None
        output.seek(0)
        raw = output.read(HEADER_BOUND + max_bytes + 1)
        diagnostics.seek(0)
        diagnostic = diagnostics.read(GH_DIAGNOSTIC_BOUND)
    if not raw:
        # gh prints no response when none arrived; exit 4 means no credentials.
        if result.returncode == 4:
            raise FinalRead("authentication_required")
        raise gh_transport_failure(diagnostic)
    status, headers, body = parse_included(raw)
    if status == 200 and result.returncode == 0:
        return body[:max_bytes + 1]
    http_outcome(status, headers.get("retry-after"))


def bounded_gh_read(route, max_bytes, run=None, **bounds):
    """One GitHub API GET under the shared bound.  At most ``max_bytes`` + 1
    body bytes are kept, so callers keep their own size refusal."""
    return bounded_retry(lambda timeout: gh_read_attempt(route, max_bytes, timeout, run),
                         "api.github.com", **bounds)


# ---------------------------------------------------------------------------
# Archive downloads (this script only; not copied into other scripts).

DOWNLOAD_HOST = "codeload.github.com"
DOWNLOAD_PATH = re.compile(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:legacy\.)?tar\.gz/[0-9a-f]{40}")
DOWNLOAD_BOUND = 512 * 1024 * 1024
DOWNLOAD_IDLE_TIMEOUT_SECONDS = 30.0
CHUNK_BYTES = 1 << 20
API_BOUND = 4_000_000
API_ROUTE = re.compile(r"repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+(?:\?[A-Za-z0-9_.=&-]+)?")
MAX_PAGES = 50
PAGE_SIZE = 100
MAX_ITEMS = MAX_PAGES * PAGE_SIZE


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect surfaces as its 3xx HTTPError and fails closed: the token is
    # never offered to another URL.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class TLSFailure(ssl.SSLError):
    """A failure while establishing TLS; final, like every TLS error."""


class DeadlineIO:
    """Socket mixin: every send and receive waits at most the time left before
    ``deadline``, so no buffered read built from many receives can overrun it."""

    deadline = None
    clock = staticmethod(time.monotonic)

    def budget(self):
        if self.deadline is not None:
            left = self.deadline - self.clock()
            if left <= 0:
                raise TimeoutError("attempt_deadline")
            self.settimeout(min(DOWNLOAD_IDLE_TIMEOUT_SECONDS, left))

    def recv_into(self, *args, **kwargs):
        self.budget()
        return super().recv_into(*args, **kwargs)

    def send(self, *args, **kwargs):
        self.budget()
        return super().send(*args, **kwargs)

    def sendall(self, *args, **kwargs):
        self.budget()
        return super().sendall(*args, **kwargs)


class DeadlineSocket(DeadlineIO, socket.socket):
    def gettimeout(self):
        # A TLS socket wrapping this one inherits this as its handshake bound
        # (after any proxy exchange): never more than the time left.
        timeout = super().gettimeout()
        if self.deadline is None:
            return timeout
        left = max(self.deadline - self.clock(), 0.001)
        return left if timeout is None else min(timeout, left)


class DeadlineSSLSocket(DeadlineIO, ssl.SSLSocket):
    def do_handshake(self, *args, **kwargs):
        # The handshake waits at most the TCP socket's time left in total. Any
        # failure while establishing TLS (a reset, EOF or timeout included) is a
        # TLS failure and final.
        try:
            return super().do_handshake(*args, **kwargs)
        except ssl.SSLError:
            raise
        except OSError:
            raise TLSFailure("tls_handshake_failed") from None


def open_tcp(address, deadline, clock=time.monotonic, resolve=socket.getaddrinfo):
    """Resolve and connect within the time left; any failure is a network failure."""
    host, port = address
    found = []

    def lookup():
        try:
            found.append(resolve(host, port, type=socket.SOCK_STREAM))
        except Exception:  # reported below as a network failure, without detail
            found.append([])

    # A resolver that hangs is abandoned at the deadline (a daemon thread).
    worker = threading.Thread(target=lookup, daemon=True)
    worker.start()
    worker.join(max(0.0, deadline - clock()))
    if not found:
        raise TimeoutError("resolution_deadline")
    for family, kind, proto, _name, target in found[0]:
        left = deadline - clock()
        if left <= 0:
            raise TimeoutError("connect_deadline")
        sock = DeadlineSocket(family, kind, proto)
        try:
            sock.settimeout(left)
            sock.connect(target)
        except OSError:
            sock.close()
            continue
        left = deadline - clock()
        if left <= 0:
            sock.close()
            raise TimeoutError("connect_deadline")
        # A proxy exchange and the TLS handshake then wait at most the time left.
        sock.settimeout(left)
        sock.deadline, sock.clock = deadline, clock
        return sock
    raise OSError("connect_failed")


class DeadlineHTTPSConnection(http.client.HTTPSConnection):
    """An HTTPS connection whose ``timeout`` is the attempt's whole budget:
    resolution, connection, handshake, request and every receive share one
    absolute deadline."""

    def __init__(self, host, **kwargs):
        super().__init__(host, **kwargs)
        budget = self.timeout if isinstance(self.timeout, (int, float)) else MAX_TOTAL_SECONDS
        self.deadline = time.monotonic() + min(budget, MAX_TOTAL_SECONDS)
        self._create_connection = lambda address, *_ignored: open_tcp(address, self.deadline)

    def connect(self):
        super().connect()
        self.sock.deadline = self.deadline


class DeadlineHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, context):
        super().__init__(context=context)
        self.tls = context

    def https_open(self, req):
        return self.do_open(DeadlineHTTPSConnection, req, context=self.tls)


def tls_context():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.sslsocket_class = DeadlineSSLSocket
    return context


def default_opener():
    return urllib.request.build_opener(DeadlineHTTPSHandler(tls_context()), NoRedirect)


def tls_failure(exc):
    """The final status if ``exc`` is, wraps or was caused by a TLS error."""
    pending, seen = [exc], set()
    while pending and len(seen) < 16:
        error = pending.pop()
        if not isinstance(error, BaseException) or id(error) in seen:
            continue
        seen.add(id(error))
        if isinstance(error, ssl.SSLCertVerificationError):
            return "tls_verification_failed"
        if isinstance(error, ssl.SSLError):
            return "tls_failed"
        if isinstance(error, urllib.error.URLError):
            pending.append(error.reason)
        pending += [error.__cause__, error.__context__]
    return None


def network_failure(exc):
    if isinstance(exc, urllib.error.HTTPError):
        retry_after = exc.headers.get("Retry-After") if exc.headers is not None else None
        exc.close()
        if exc.status == 200:
            return FinalRead("malformed_response")
        try:
            http_outcome(exc.status, retry_after)
        except (RetryableRead, FinalRead) as outcome:
            return outcome
    status = tls_failure(exc)
    if status is not None:
        return FinalRead(status)
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return RetryableRead("timeout" if isinstance(reason, TimeoutError) else "network")


def download_attempt(request, output, sha256, timeout, opener, clock):
    # One absolute deadline covers connecting, the headers and the body: it is
    # checked before every body read, and the default opener's sockets wait at
    # most the time left on every send and receive, so no buffered read overruns.
    deadline = clock() + timeout
    descriptor, partial = tempfile.mkstemp(dir=output.parent, prefix=".partial-")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            try:
                response = opener.open(request, timeout=timeout)
            except (OSError, http.client.HTTPException) as exc:
                raise network_failure(exc) from None
            with response:
                if response.status != 200:
                    http_outcome(response.status, response.headers.get("Retry-After"))
                digest = hashlib.sha256()
                size = 0
                while True:
                    if clock() >= deadline:
                        raise RetryableRead("timeout")
                    try:
                        chunk = response.read1(CHUNK_BYTES)
                    except (OSError, http.client.HTTPException) as exc:
                        raise network_failure(exc) from None
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > DOWNLOAD_BOUND:
                        raise FinalRead("response_too_large")
                    digest.update(chunk)
                    handle.write(chunk)
        # A digest mismatch is an integrity failure and is never retried.
        if sha256 is not None and digest.hexdigest() != sha256:
            raise FinalRead("sha256_mismatch")
        os.replace(partial, output)
        return {"bytes": size, "sha256": digest.hexdigest()}
    finally:
        if os.path.exists(partial):
            os.unlink(partial)


def check_download_url(url):
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme != "https" or parts.hostname != DOWNLOAD_HOST or parts.port is not None
            or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or not DOWNLOAD_PATH.fullmatch(parts.path)):
        raise ValueError("download_url_not_allowed")


def download(url, output, token, sha256=None, opener=None, tokenless=False, **bounds):
    check_download_url(url)
    if sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("invalid_sha256")
    if tokenless:
        # A public archive without a token is accepted only by its exact pin.
        if token != "":
            raise ValueError("tokenless_token_present")
        if sha256 is None:
            raise ValueError("tokenless_pin_missing")
    elif not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]{1,4096}", token):
        raise GitHubReadError(DOWNLOAD_HOST, "token_missing", 0, False)
    output = Path(output)
    output.unlink(missing_ok=True)
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": "hass-mcp-admin-ci"})
    if not tokenless:
        # Unredirected: even a followed redirect could never carry the token.
        request.add_unredirected_header("Authorization", "Bearer " + token)
    opener = opener or default_opener()
    clock = bounds.get("clock") or time.monotonic
    return bounded_retry(
        lambda timeout: download_attempt(request, output, sha256, timeout, opener, clock),
        DOWNLOAD_HOST, **bounds)


def discard(entry):
    try:
        entry.unlink()
    except OSError:
        pass


def restore_cached(entry, output, sha256):
    """Copy a cache entry to ``output`` only if it is a bounded regular file
    with exactly the pinned digest; return its size, or None for a miss."""
    try:
        # No symlink is followed, and a FIFO cannot block the open.
        descriptor = os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        discard(entry)
        return None
    partial = None
    try:
        # Checked before the descriptor is wrapped: fdopen refuses a directory.
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > DOWNLOAD_BOUND:
            os.close(descriptor)
            discard(entry)
            return None
        with os.fdopen(descriptor, "rb") as source:
            handle_descriptor, partial = tempfile.mkstemp(dir=output.parent, prefix=".partial-")
            digest = hashlib.sha256()
            size = 0
            with os.fdopen(handle_descriptor, "wb") as handle:
                while chunk := source.read(CHUNK_BYTES):
                    size += len(chunk)
                    if size > DOWNLOAD_BOUND:
                        break
                    digest.update(chunk)
                    handle.write(chunk)
        if size > DOWNLOAD_BOUND or digest.hexdigest() != sha256:
            discard(entry)
            return None
        os.replace(partial, output)
        return size
    finally:
        if partial is not None and os.path.exists(partial):
            os.unlink(partial)


def store_cached(output, entry):
    """Best effort: a failure to store never fails the verified read."""
    partial = None
    try:
        entry.parent.mkdir(parents=True, exist_ok=True)
        descriptor, partial = tempfile.mkstemp(dir=entry.parent, prefix=".partial-")
        with os.fdopen(descriptor, "wb") as handle, open(output, "rb") as source:
            shutil.copyfileobj(source, handle, CHUNK_BYTES)
        os.replace(partial, entry)
        return "stored"
    except OSError:
        return "store_failed"
    finally:
        if partial is not None and os.path.exists(partial):
            os.unlink(partial)


def cached_download(url, output, token, sha256, cache_dir, opener=None, tokenless=False, **bounds):
    """``download`` through an exact-digest cache directory (HAMCP-586)."""
    check_download_url(url)
    if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("cache_pin_missing")
    output = Path(output)
    # Bound to the URL too: one pin probed through two URL forms must not let
    # a hit stand for the form that did not produce those bytes (#611 r1 F1).
    entry = Path(cache_dir) / f"{sha256}-{hashlib.sha256(url.encode()).hexdigest()[:16]}.tar.gz"
    size = restore_cached(entry, output, sha256)
    if size is not None:
        return {"bytes": size, "sha256": sha256, "cache": "hit"}
    result = download(url, output, token, sha256, opener, tokenless, **bounds)
    return {**result, "cache": store_cached(output, entry)}


def api_get(route, pages=None, run=None, **bounds):
    """Return one route's body, or with ``pages`` the concatenated JSON list
    of numbered pages (never a URL taken from a response)."""
    if not API_ROUTE.fullmatch(route) or ".." in route or "//" in route:
        raise ValueError("api_route_not_allowed")
    if pages is None:
        body = bounded_gh_read(route, API_BOUND, run, **bounds)
        if len(body) > API_BOUND:
            raise ValueError("github_response_too_large")
        return body
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(route).query)
    if query.get("per_page") != [str(PAGE_SIZE)] or "page" in query or not 1 <= pages <= MAX_PAGES:
        raise ValueError("pagination_not_allowed")
    items = []
    for page in range(1, pages + 1):
        body = bounded_gh_read(f"{route}&page={page}", API_BOUND, run, **bounds)
        if len(body) > API_BOUND:
            raise ValueError("github_response_too_large")
        value = json.loads(body)
        if not isinstance(value, list):
            raise ValueError("github_response_malformed")
        # The bounds hold locally: per_page is a request the server may ignore.
        if len(value) > PAGE_SIZE:
            raise ValueError("github_page_oversized")
        if len(items) + len(value) > MAX_ITEMS:
            raise ValueError("pagination_bound")
        items.extend(value)
        if len(value) < PAGE_SIZE:
            return json.dumps(items).encode()
    raise ValueError("pagination_bound")


def redact(message, token):
    return message.replace(token, "***") if token else message


def local_tokenless(environ, token):
    """The tokenless mode is explicit and never reachable on Actions."""
    return (token == "" and environ.get("GITHUB_ACTIONS") != "true"
            and environ.get("CORE_EVIDENCE_HOST_MODE") == "local")


def main(argv=None, environ=os.environ, stdout=None, stderr=None):
    stdout = stdout or sys.stdout.buffer
    stderr = stderr or sys.stderr
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("download")
    fetch.add_argument("--url", required=True)
    fetch.add_argument("--output", required=True, type=Path)
    fetch.add_argument("--sha256")
    fetch.add_argument("--cache-dir", type=Path)
    read = commands.add_parser("api-get")
    read.add_argument("--route", required=True)
    read.add_argument("--pages", type=int)
    args = parser.parse_args(argv)
    token = environ.get("GH_TOKEN", "")
    try:
        if args.command == "download":
            tokenless = local_tokenless(environ, token)
            if tokenless:
                print("github_retry download mode: local tokenless public archive; "
                      "pinned sha256 required", file=stderr)
            if args.cache_dir is None:
                result = download(args.url, args.output, token, args.sha256, tokenless=tokenless)
            else:
                result = cached_download(args.url, args.output, token, args.sha256, args.cache_dir,
                                         tokenless=tokenless)
            stdout.write((json.dumps(result, sort_keys=True) + "\n").encode())
        else:
            stdout.write(api_get(args.route, args.pages))
    except GitHubReadError as exc:
        print(redact(str(exc), token), file=stderr)
        return 1
    except (ValueError, OSError) as exc:
        # Only the fixed category or exception class; never response text.
        detail = str(exc) if isinstance(exc, ValueError) and re.fullmatch(r"[a-z0-9_]+", str(exc)) \
            else type(exc).__name__
        print(redact(f"GitHub read refused: {detail}", token), file=stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
