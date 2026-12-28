"""Write ``tests/fixtures/hamcp779_finder_baseline.json``: what older code
answered for the texts of ``tests/hamcp779_finder_corpus.py``.

    python tests/generate_hamcp779_finder_baseline.py

``beta25`` is the release beta.25; ``base`` is the revision of release/2.21.0
the finder was built on, kept only where its answer differs. The files are
taken from Git into a temporary directory and run there, so the data is made
by the old code itself. Every value is made up. The test module holds the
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
COMMITS = {
    "beta25": "a1ccce95",
    "base": "f721aee8f36701c20e24de187e8640fecd12d219",
}
PACKAGE = "hass_mcp_engineering_beta/ha_mcp_engineering"
FIXTURE = ROOT / "tests/fixtures/hamcp779_finder_baseline.json"
RUN = """
import json, sys
from ha_mcp_engineering import sanitization as S
known, texts = json.load(sys.stdin)
def answer(result):
    return [result.value, list(result.redaction_categories), result.redacted_field_count,
            result.truncated_field_count, result.marker_collision_count]
print(json.dumps([
    [answer(S.sanitize_untrusted_data(text, known_secrets=tuple(known))),
     answer(S.rescan_stored_plan(text, known_secrets=tuple(known)))]
    for text in texts
]))
"""


def answers(commit: str, texts: list[str], known: tuple[str, ...]) -> list:
    archive = subprocess.run(
        ["git", "archive", commit, PACKAGE], cwd=ROOT, capture_output=True, check=True
    ).stdout
    with tempfile.TemporaryDirectory() as directory:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(directory, filter="data")
        done = subprocess.run(
            [sys.executable, "-B", "-c", RUN], input=json.dumps([known, texts]), text=True,
            capture_output=True, check=True, cwd=directory,
            env={"PYTHONPATH": str(Path(directory) / "hass_mcp_engineering_beta")},
        )
    return json.loads(done.stdout)


def main() -> None:
    sys.path.insert(0, str(ROOT))
    from tests.hamcp779_finder_corpus import KNOWN, cases, fixture_text

    texts = [text for _name, text, _secrets in cases()]
    commits = {
        name: subprocess.run(
            ["git", "rev-parse", f"{commit}^{{commit}}"], cwd=ROOT, capture_output=True,
            check=True, text=True,
        ).stdout.strip()
        for name, commit in COMMITS.items()
    }
    beta25, base = (answers(commits[name], texts, KNOWN) for name in ("beta25", "base"))
    data = {
        "commits": commits,
        "generator": "tests/generate_hamcp779_finder_baseline.py",
        "answer": ["text", "categories", "redacted fields", "truncated fields", "collisions"],
        "cases": [
            {"text": text, "beta25": old, **({} if old == new else {"base": new})}
            for text, old, new in zip(texts, beta25, base, strict=True)
        ],
    }
    text = json.dumps(data, sort_keys=True, separators=(",", ":")).replace('{"beta25"', '\n{"beta25"') + "\n"
    text = fixture_text(text)
    FIXTURE.write_text(text, encoding="utf-8", newline="\n")
    print(len(texts), sum("base" in case for case in data["cases"]), hashlib.sha256(text.encode()).hexdigest())


if __name__ == "__main__":
    main()
