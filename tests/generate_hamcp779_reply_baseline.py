"""Write ``tests/fixtures/hamcp779_reply_baseline.json``: the replies of
release beta.25 for the texts of ``tests/hamcp779_finder_corpus.py`` and for
the mappings of ``MAPPINGS``.

    python tests/generate_hamcp779_reply_baseline.py

Each reply is made by ``dump_json`` of that release itself, taken from Git
into a temporary directory. Every value is made up. The test module holds the
sha256 of the file.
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.hamcp779_finder_corpus import (  # noqa: E402
    ACCESS, GITHUB, KNOWN, PHRASE, SK, SK_PROJECT, cases, fixture_text,
)

COMMIT = "a1ccce95"
PACKAGE = "hass_mcp_engineering_beta/ha_mcp_engineering"
FIXTURE = ROOT / "tests/fixtures/hamcp779_reply_baseline.json"
WRAPPED = "Zq9-made-up-\n    access-secret"
OVERLAP = ("abcdXabcd", "Mn7made-x")
# name -> (known secrets, the keys of one mapping)
MAPPINGS = {
    "alike before": (KNOWN, (ACCESS, PHRASE)),
    "alike before, not now": (OVERLAP, ("abcdXabcdXabcd", "Mn7made-xXabcd")),
    "alike only now": (KNOWN, (GITHUB, SK)),
    "wrapped and as written": (KNOWN, (WRAPPED, ACCESS)),
    "alike in both": (KNOWN, (ACCESS + " " + GITHUB, PHRASE + " " + GITHUB)),
    "three": (KNOWN, (GITHUB, "plain", SK, SK_PROJECT)),
    "one": (KNOWN, (GITHUB, "plain")),
    "a marker beside it": (KNOWN, ("[REDACTED:token]", GITHUB)),
    "none": (KNOWN, ("plain", "other")),
}
RUN = """
import json, sys
from ha_mcp_engineering import secret_set
from ha_mcp_engineering.models.responses import dump_json
out = []
for known, value in json.load(sys.stdin):
    secret_set.configure(tuple(known))
    out.append(json.loads(dump_json(value)))
print(json.dumps(out))
"""


def value_of(text: str) -> dict:
    """One text as a value, in a list and as a mapping key."""

    return {"value": text, "list": [text, 7], "keyed": {text: "x"}}


def mapping_of(keys: tuple[str, ...]) -> dict:
    """The same mapping nested, with a sibling that must stay."""

    return {"made": {"deep": [dict.fromkeys(keys, 1)]}, "beside": {"kept": 1}}


def main() -> None:
    commit = subprocess.run(
        ["git", "rev-parse", f"{COMMIT}^{{commit}}"], cwd=ROOT, capture_output=True,
        check=True, text=True,
    ).stdout.strip()
    texts = [text for _name, text, _secrets in cases()]
    asked = [(KNOWN, value_of(text)) for text in texts]
    asked += [(known, mapping_of(keys)) for known, keys in MAPPINGS.values()]
    archive = subprocess.run(
        ["git", "archive", commit, PACKAGE], cwd=ROOT, capture_output=True, check=True
    ).stdout
    with tempfile.TemporaryDirectory() as directory:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(directory, filter="data")
        done = subprocess.run(
            [sys.executable, "-B", "-c", RUN], input=json.dumps(asked), text=True,
            capture_output=True, check=True, cwd=directory,
            env={"PYTHONPATH": str(Path(directory) / "hass_mcp_engineering_beta")},
        )
    replies = json.loads(done.stdout)
    data = {
        "commit": commit,
        "generator": "tests/generate_hamcp779_reply_baseline.py",
        "texts": [
            {"text": text, "reply": reply} for text, reply in zip(texts, replies)
        ],
        "mappings": dict(zip(MAPPINGS, replies[len(texts):], strict=True)),
    }
    text = json.dumps(data, sort_keys=True, separators=(",", ":")).replace('{"reply"', '\n{"reply"') + "\n"
    text = fixture_text(text)
    FIXTURE.write_text(text, encoding="utf-8", newline="\n")
    print(len(texts), len(MAPPINGS), hashlib.sha256(text.encode()).hexdigest())


if __name__ == "__main__":
    main()
