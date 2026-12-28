"""Write ``tests/fixtures/hamcp728_base_replies.json``: what ``_reason_text`` of
commit ee2cb6a2 replied to the messages of the HAMCP-728 control lines.

    python tests/generate_hamcp728_base_replies.py

Those lines compare with the revision before HAMCP-728. They asked the shared
sanitizer of the branch until HAMCP-779 changed its answers on purpose, so the
replies are now fixed data made by the old code itself: its files are taken
from Git into a temporary directory and run there. The pairs (message, secrets
in their order) are those the tests ask for. Every value is made up. The test
module holds the sha256 of the file.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMMIT = "ee2cb6a2b09f303860471b98f5ebc95772eb7eb4"
PACKAGE = "hass_mcp_engineering_beta/ha_mcp_engineering"
FIXTURE = ROOT / "tests/fixtures/hamcp728_base_replies.json"
MODULE = "tests.test_hamcp728_reason_secret_whitespace"
RUN = """
import json, sys
from ha_mcp_engineering.clients import rest
print(json.dumps([
    rest._reason_text(message, rest.PROVIDER_REASON_MAX_TEXT_CHARS, tuple(known))
    for message, known in json.load(sys.stdin)
]))
"""


def old_replies(directory: str, pairs: list) -> list[str]:
    done = subprocess.run(
        [sys.executable, "-B", "-c", RUN], input=json.dumps(pairs), text=True,
        capture_output=True, check=True, cwd=directory,
        env={"PYTHONPATH": str(Path(directory) / "hass_mcp_engineering_beta")},
    )
    return json.loads(done.stdout)


def main() -> None:
    sys.path.insert(0, str(ROOT))
    from tests import test_hamcp728_reason_secret_whitespace as module

    archive = subprocess.run(
        ["git", "archive", COMMIT, PACKAGE], cwd=ROOT, capture_output=True, check=True
    ).stdout
    # These tests ask for unknown pairs on purpose.
    del module.BaseReplyDataTests
    known_pairs: dict[tuple, str] = {}
    with tempfile.TemporaryDirectory() as directory:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(directory, filter="data")
        while True:
            # A test stops at its first unknown pair, so run until none is new.
            asked: dict[tuple, None] = {}

            def recorded(message, known):
                pair = (message, tuple(known))
                if pair not in known_pairs:
                    asked[pair] = None
                    raise AssertionError("not recorded yet")
                return known_pairs[pair]

            module.base_reply = recorded
            suite = unittest.defaultTestLoader.loadTestsFromModule(module)
            unittest.TextTestRunner(stream=io.StringIO()).run(suite)
            if not asked:
                break
            replies = old_replies(directory, [[message, list(known)] for message, known in asked])
            known_pairs.update(zip(asked, replies, strict=True))
    data = {
        "commit": COMMIT,
        "generator": "tests/generate_hamcp728_base_replies.py",
        "replies": [
            {"message": message, "known_secrets": list(known), "reply": reply}
            for (message, known), reply in sorted(known_pairs.items())
        ],
    }
    text = json.dumps(data, indent=1, sort_keys=True) + "\n"
    FIXTURE.write_text(text, encoding="utf-8", newline="\n")
    print(len(known_pairs), hashlib.sha256(text.encode()).hexdigest())


if __name__ == "__main__":
    main()
