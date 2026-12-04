"""Bounded retries of one digest-pinned container image pull in CI (HAMCP-586).

Standard library only, so it runs as ``python3 -I -S``.  It accepts exactly one
``ghcr.io`` reference pinned by ``@sha256:<64 lowercase hex>`` (an optional tag
is allowed but the digest decides what is pulled) and runs ``docker pull`` on
it, with no shell and no standard input.  A pull of a pinned digest is
idempotent, so a failed or timed-out attempt is retried, at most
``MAX_ATTEMPTS`` times within ``MAX_TOTAL_SECONDS``, after fixed delays.  Every
attempt is logged with its exit code only; a missing ``docker`` fails at once.
"""

import argparse
import re
import subprocess
import sys
import time


MAX_ATTEMPTS = 4
ATTEMPT_TIMEOUT_SECONDS = 300.0
MAX_TOTAL_SECONDS = 900.0
MIN_ATTEMPT_SECONDS = 30.0
DELAYS_SECONDS = (15.0, 30.0, 60.0)
COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
REFERENCE = re.compile(
    rf"ghcr\.io(?:/{COMPONENT})+(?::[A-Za-z0-9_][A-Za-z0-9_.-]{{0,127}})?@sha256:[0-9a-f]{{64}}")


class PullFailed(Exception):
    def __init__(self, attempts, last):
        super().__init__(f"image pull failed: {attempts} attempt(s), last {last}")
        self.attempts = attempts
        self.last = last


def pull(reference, run=subprocess.run, clock=time.monotonic, sleep=time.sleep, stderr=None):
    """Pull ``reference``; return the number of attempts it took."""
    stderr = stderr or sys.stderr
    if not isinstance(reference, str) or not REFERENCE.fullmatch(reference):
        raise ValueError("image_reference_not_pinned")
    start = clock()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        timeout = min(ATTEMPT_TIMEOUT_SECONDS, MAX_TOTAL_SECONDS - (clock() - start))
        try:
            code = run(["docker", "pull", reference], stdin=subprocess.DEVNULL,
                       timeout=timeout, check=False).returncode
            last = f"exit {code}"
        except subprocess.TimeoutExpired:
            code, last = None, "timeout"
        except FileNotFoundError:
            raise PullFailed(attempt, "docker_unavailable") from None
        if code == 0:
            print(f"image pull: attempt {attempt}/{MAX_ATTEMPTS} succeeded", file=stderr)
            return attempt
        print(f"image pull: attempt {attempt}/{MAX_ATTEMPTS} failed ({last})", file=stderr)
        if attempt == MAX_ATTEMPTS:
            break
        delay = DELAYS_SECONDS[attempt - 1]
        # No attempt starts unless it can have MIN_ATTEMPT_SECONDS in the bound.
        if clock() - start + delay + MIN_ATTEMPT_SECONDS > MAX_TOTAL_SECONDS:
            break
        sleep(delay)
    raise PullFailed(attempt, last)


def main(argv=None, stderr=None):
    stderr = stderr or sys.stderr
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("reference", help="ghcr.io/<name>[:<tag>]@sha256:<digest>")
    args = parser.parse_args(argv)
    try:
        pull(args.reference, stderr=stderr)
    except ValueError as exc:
        print(f"image pull refused: {exc}", file=stderr)
        return 1
    except PullFailed as exc:
        print(str(exc), file=stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
