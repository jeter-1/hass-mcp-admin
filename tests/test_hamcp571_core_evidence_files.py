"""Committed Core review evidence matches the signed journal (HAMCP-571).

upstream-trust/ha-core-release-registry.json is the committed copy of the
signed Core release journal. Each signed entry binds its review evidence by
``evidence_sha256``, and the evidence is committed as
upstream-trust/evidence/ha-core-<version>-<sha256>.json. Admission reads
neither file, so a changed byte would otherwise leave every test green.

The class check, both ways:
- every file in upstream-trust/evidence/ is named for its version and the
  SHA-256 of its bytes, and the journal references it, unless it is listed in
  UNREFERENCED;
- every ``evidence_sha256`` anywhere in the journal has a committed file: in
  upstream-trust/evidence/, at the path pinned in ELSEWHERE, or it is listed in
  ABSENT. Each list must stay exact, so a stale entry fails too.

Four files were copied byte for byte: three for 2026.11.0 (first referenced at
journal sequences 16, 17 and 18; the sequence-18 file stays current through 20)
and one for 2026.11.3 (sequence 19). They came from the published
``registry`` branch at 6c6c74aa9777145856e9a6617e53579b894977ca. ABSENT holds the one evidence hash
that no branch of the repository holds.

Offline: no Docker, network, Home Assistant, registry branch or key.
"""
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
JOURNAL = Path("upstream-trust/ha-core-release-registry.json")
EVIDENCE_DIR = Path("upstream-trust/evidence")
NAME = re.compile(r"ha-core-(\d{4}\.\d{1,2}\.\d{1,3})-([0-9a-f]{64})\.json")

# Committed evidence files the journal does not reference (superseded reviews).
UNREFERENCED = frozenset({
    "c22d1e95fd315165a87124413bdd2ced641d9e64b2a7e8c0e71d8f7b284a67c5",  # 2026.10.1
    "fb4828c5f3e6ec02f0a8fccc82941fde071cb6f3ee780a31cbb26e953dd8b975",  # 2026.9.2
    "50101fb54dd2a82dbacd851f28bfe0012da0a4de27f9d5bef669658fe5a56ac1",  # 2026.9.3
})

# Journal evidence committed outside upstream-trust/evidence/, by its pinned path.
ELSEWHERE = {
    "3adb28b6e69b959cee6b03b6827b1b3f0a80bbb68268b0d7da65d385bd22639f":
        "docs/evidence/hamcp182/inputs/evidence-extend-2026.10.0.json",
    "5271e4580ca7bd693a0cea63a53c58a892bab635c54cefac06cb216f38c59f40":
        "docs/evidence/hamcp182/inputs/evidence-extend-2026.10.1.json",
    "367a9303e10463029ceaaa1620769412e526a5a8cbf1cc803c074f87f1009cf4":
        "docs/evidence/hamcp222/inputs/evidence-extend-2026.10.1.json",
    "eb68cf9285c2f5e8db355eef21a2da822a091834f55030c169a3519154bcb1af":
        "docs/evidence/hamcp269/evidence-extend-2026.10.3.json",
}

# Journal evidence that no branch of the repository holds (2026.9.4, envelope 3).
ABSENT = frozenset({
    "ed5535b69e51142c7e0162c777e1270756f377504a877279afcfc26e6acfd2e6",
})


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def journal_references(value):
    """Every (evidence_sha256, version) pair anywhere in the journal."""

    found = set()
    if isinstance(value, dict):
        if "evidence_sha256" in value:
            found.add((value["evidence_sha256"], value.get("version")))
        for item in value.values():
            found |= journal_references(item)
    elif isinstance(value, list):
        for item in value:
            found |= journal_references(item)
    return found


def problems(root, *, unreferenced=UNREFERENCED, elsewhere=ELSEWHERE, absent=ABSENT):
    """The class check over a repository tree; an empty list is a pass."""

    root = Path(root)
    out = []
    references = journal_references(json.loads((root / JOURNAL).read_bytes()))
    versions = {}
    for digest, version in references:
        versions.setdefault(digest, set()).add(version)
    for digest, seen in sorted(versions.items()):
        if len(seen) != 1:
            out.append(f"journal names {digest} with versions {sorted(map(str, seen))}")
    files = {}
    for path in sorted((root / EVIDENCE_DIR).iterdir()):
        match = NAME.fullmatch(path.name)
        if not path.is_file() or not match:
            out.append(f"unexpected entry {path.name}")
            continue
        version, digest = match.groups()
        files[digest] = version
        if sha256(path.read_bytes()) != digest:
            out.append(f"{path.name}: bytes do not match the name")
        if digest in versions:
            if versions[digest] != {version}:
                out.append(f"{path.name}: journal version {sorted(map(str, versions[digest]))}")
        elif digest not in unreferenced:
            out.append(f"{path.name}: not referenced by the journal and not listed")
    for digest in sorted(unreferenced):
        if digest not in files:
            out.append(f"UNREFERENCED lists {digest}, which has no file")
        elif digest in versions:
            out.append(f"UNREFERENCED lists {digest}, which the journal references")
    for digest, relative in sorted(elsewhere.items()):
        path = root / relative
        if digest not in versions:
            out.append(f"ELSEWHERE lists {digest}, which the journal does not reference")
        elif digest in files:
            out.append(f"ELSEWHERE lists {digest}, which is in {EVIDENCE_DIR}")
        if not path.is_file():
            out.append(f"ELSEWHERE path {relative} is missing")
        elif sha256(path.read_bytes()) != digest:
            out.append(f"ELSEWHERE path {relative}: bytes do not match {digest}")
    for digest in sorted(absent):
        if digest not in versions:
            out.append(f"ABSENT lists {digest}, which the journal does not reference")
        elif digest in files or digest in elsewhere:
            out.append(f"ABSENT lists {digest}, which is committed")
    for digest in sorted(versions):
        if digest not in files and digest not in elsewhere and digest not in absent:
            out.append(f"journal evidence {digest} has no committed file")
    return out


class CommittedCoreEvidenceTests(unittest.TestCase):
    def test_lists_are_well_formed_and_disjoint(self):
        for digest in [*UNREFERENCED, *ELSEWHERE, *ABSENT]:
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertFalse(UNREFERENCED & set(ELSEWHERE))
        self.assertFalse(UNREFERENCED & ABSENT)
        self.assertFalse(ABSENT & set(ELSEWHERE))
        for relative in ELSEWHERE.values():
            self.assertTrue(relative.startswith("docs/evidence/"))

    def test_committed_evidence_matches_the_journal(self):
        self.assertEqual(problems(ROOT), [])

    def test_journal_references_evidence(self):
        # Guard against a vacuous pass: the walk must find the signed entries.
        references = journal_references(json.loads((ROOT / JOURNAL).read_bytes()))
        self.assertGreaterEqual(len({digest for digest, _ in references}), 17)


class CoreEvidenceMutantTests(unittest.TestCase):
    """Each guard goes red on a copy of the committed tree."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / JOURNAL.parent).mkdir(parents=True)
        shutil.copyfile(ROOT / JOURNAL, self.root / JOURNAL)
        shutil.copytree(ROOT / EVIDENCE_DIR, self.root / EVIDENCE_DIR)
        for relative in ELSEWHERE.values():
            (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, self.root / relative)
        self.assertEqual(problems(self.root), [])

    def referenced_file(self):
        references = {d for d, _ in journal_references(json.loads((self.root / JOURNAL).read_bytes()))}
        for path in sorted((self.root / EVIDENCE_DIR).iterdir()):
            if NAME.fullmatch(path.name).group(2) in references:
                return path
        self.fail("no referenced evidence file")

    def assertRed(self, needle):
        found = problems(self.root)
        self.assertTrue(any(needle in item for item in found), found)

    def test_byte_appended_to_evidence(self):
        path = self.referenced_file()
        path.write_bytes(path.read_bytes() + b"\n")
        self.assertRed("bytes do not match the name")

    def test_byte_appended_to_unreferenced_evidence(self):
        digest = sorted(UNREFERENCED)[0]
        path = next((self.root / EVIDENCE_DIR).glob(f"*-{digest}.json"))
        path.write_bytes(path.read_bytes() + b" ")
        self.assertRed("bytes do not match the name")

    def test_referenced_file_removed(self):
        path = self.referenced_file()
        path.unlink()
        self.assertRed("has no committed file")

    def test_unlisted_extra_file(self):
        raw = b'{"synthetic_review":"extra"}'
        (self.root / EVIDENCE_DIR / f"ha-core-2099.1.0-{sha256(raw)}.json").write_bytes(raw)
        self.assertRed("not referenced by the journal and not listed")

    def test_misnamed_file(self):
        (self.root / EVIDENCE_DIR / "notes.json").write_bytes(b"{}")
        self.assertRed("unexpected entry notes.json")

    def test_version_in_name_differs_from_the_journal(self):
        path = self.referenced_file()
        version, digest = NAME.fullmatch(path.name).groups()
        path.rename(path.with_name(f"ha-core-2099.1.0-{digest}.json"))
        self.assertRed("journal version")

    def test_new_journal_hash_without_file(self):
        journal = json.loads((self.root / JOURNAL).read_bytes())
        journal["envelopes"][-1]["entries"].append(
            {"version": "2099.1.0", "evidence_sha256": sha256(b"synthetic missing evidence")})
        (self.root / JOURNAL).write_text(json.dumps(journal))
        self.assertRed("has no committed file")

    def test_elsewhere_file_changed(self):
        path = self.root / sorted(ELSEWHERE.values())[0]
        path.write_bytes(path.read_bytes() + b"\n")
        self.assertRed("bytes do not match")

    def test_elsewhere_file_removed(self):
        relative = sorted(ELSEWHERE.values())[0]
        (self.root / relative).unlink()
        self.assertRed(f"ELSEWHERE path {relative} is missing")

    def test_journal_names_one_hash_with_two_versions(self):
        journal = json.loads((self.root / JOURNAL).read_bytes())
        digest = NAME.fullmatch(self.referenced_file().name).group(2)
        journal["envelopes"][-1]["entries"].append({"version": "2099.1.0", "evidence_sha256": digest})
        (self.root / JOURNAL).write_text(json.dumps(journal))
        self.assertRed(f"journal names {digest} with versions")

    def test_stale_lists_fail(self):
        extra = sha256(b"synthetic stale entry")
        self.assertTrue(any("UNREFERENCED lists" in item for item in problems(
            self.root, unreferenced=UNREFERENCED | {extra})))
        self.assertTrue(any("ABSENT lists" in item for item in problems(
            self.root, absent=ABSENT | {extra})))
        self.assertTrue(any("ELSEWHERE lists" in item for item in problems(
            self.root, elsewhere={**ELSEWHERE, extra: sorted(ELSEWHERE.values())[0]})))

    def test_absent_evidence_committed_later_must_leave_the_list(self):
        digest = sorted(ABSENT)[0]
        raw = b"stand-in"
        (self.root / EVIDENCE_DIR / f"ha-core-2026.9.4-{digest}.json").write_bytes(raw)
        found = problems(self.root)
        self.assertTrue(any("ABSENT lists" in item for item in found), found)

    def test_unreferenced_entry_the_journal_starts_referencing(self):
        journal = json.loads((self.root / JOURNAL).read_bytes())
        digest = sorted(UNREFERENCED)[0]
        version = NAME.fullmatch(next((self.root / EVIDENCE_DIR).glob(f"*-{digest}.json")).name).group(1)
        journal["envelopes"][-1]["entries"].append({"version": version, "evidence_sha256": digest})
        (self.root / JOURNAL).write_text(json.dumps(journal))
        self.assertRed("which the journal references")


if __name__ == "__main__":
    unittest.main()
